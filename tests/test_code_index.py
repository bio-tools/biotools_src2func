import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import code_index
from common import write, read
from source_inspect import Inspector, MAX_RESPONSE
from run import Runner, SOURCE_TOOL


class CodeIndex(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.audit=self.root/'audit'
        self.sources={'cli.py':['def main():','    return align(1)'],
                      'lib.py':['def align(x):','    return score(x)'],
                      'other.py':['def align(x):','    return fallback(x)']}
        self.metadata={'repo_path':'fixture','revision':'pinned','scope':'.'}
        write(self.audit/'source.json',self.metadata)
        self.files=[dict(path=p,category='other',bytes=80) for p in self.sources]
        write(self.audit/'source-index.json',self.files)
        loader=patch('source_inspect.lines',side_effect=lambda repo,f:self.sources[f['path']])
        self.loader=loader.start()
        self.addCleanup(loader.stop)

    def test_supported_grammars(self):
        for lang,text in [('c','int main() { align(seq); }'),
                          ('cpp','int IO::main() { lib::align(seq); }'),
                          ('java','class App { void main() { obj.align(seq); } }'),
                          ('r','main <- function() pkg::align(seq)'),
                          ('python','def main(): return obj.align(seq)')]:
            with self.subTest(lang=lang):
                defs=code_index.parse_file(code_index.parser_for(lang),lang,[text])
                self.assertIn(('main',{'align':1}),[(d['name'],d['calls']) for d in defs])

    def test_navigation_does_not_establish_evidence(self):
        i=Inspector(self.root)
        def ask(action,**args):
            return Runner.call_tool(None,'source',dict(action=action,**args),'extract',i)
        schema=SOURCE_TOOL['function']['parameters']['properties']
        self.assertTrue(set(code_index.ACTIONS)<=set(schema['action']['enum']))
        self.assertEqual(ask('entrypoints')['hits'][0]['name'],'main')
        self.assertEqual(ask('definitions',query='alig')['total'],2)
        self.assertEqual(ask('callers',query='align')['hits'][0]['line'],2)
        self.assertEqual(ask('callees',query='align',path='lib.py')['hits'][0]['name'],'score')
        self.assertEqual(ask('read_function',query='align')['total'],2)
        self.assertEqual(i.state['ranges'],{})
        hit=ask('read_function',query='align',path='lib.py')
        self.assertEqual(hit['lines'][1],[2,'    return score(x)'])
        self.assertEqual(i.state['ranges'],{'lib.py':[[1,2]]})
        self.assertEqual(self.loader.call_count,3)
        self.assertGreater(i.state['bytes'],0)
        review=Inspector(self.root,'review')
        self.assertEqual(review.navigate('callers','align')['total'],1)
        self.assertEqual(self.loader.call_count,3)
        self.assertEqual(review.state['ranges'],{})
        self.assertTrue((self.audit/'code-index.json').is_file())

    def test_long_function_pages_are_bounded(self):
        self.sources['lib.py']=['def align(x):']+['    x = "'+'x'*500+'"']*90
        i=Inspector(self.root)
        first=i.navigate('read_function','align','lib.py')
        self.assertLess(i.state['bytes'],MAX_RESPONSE)
        self.assertLess(first['next_offset'],60)
        self.assertEqual(i.state['ranges']['lib.py'],[[1,first['next_offset']]])
        second=i.navigate('read_function','align','lib.py',offset=first['next_offset'])
        self.assertEqual(second['lines'][0][0],first['next_offset']+1)
        with self.assertRaises(ValueError):
            i.navigate('read_function','align','lib.py',offset=91)

    def test_cache_invalidation_and_fallback(self):
        i=Inspector(self.root)
        i.code()
        write(self.audit/'source.json',dict(self.metadata,revision='new'))
        self.sources['lib.py']=['def changed(): pass']
        self.assertEqual(Inspector(self.root).navigate('definitions','changed')['total'],1)
        write(self.audit/'source-index.json',self.files[:1])
        with patch('code_index.parser_for',side_effect=ImportError):
            other=Inspector(self.root)
            self.assertEqual(other.navigate('entrypoints')['unavailable'],['python'])
            self.assertTrue(other.symbols('main')['hits'])
            self.assertTrue(other.search('align')['hits'])

    def test_repeated_searches_share_source_reads(self):
        i=Inspector(self.root)
        from io_search import scan_handlers
        with patch('io_search.scan_handlers',wraps=scan_handlers) as scan:
            for action in ('readers','writers','formats'):
                i.find_io(action)
            self.assertEqual(scan.call_count,3)
        i.search('align')
        i.locate(['main'])
        i.navigate('definitions','main')
        self.assertEqual(self.loader.call_count,3)
        self.assertEqual(i.state['ranges'],{})

    def test_partial_index_accepts_exact_path(self):
        with patch('code_index.MAX_FILES',1):
            i=Inspector(self.root)
            self.assertTrue(i.navigate('definitions','align')['partial_index'])
            hit=i.navigate('read_function','align',path='other.py')
            self.assertEqual(hit['path'],'other.py')
            self.assertEqual(i.state['ranges'],{'other.py':[[1,2]]})

    def test_nested_function_calls_are_separate(self):
        self.sources['lib.py']=['def outer():','    def inner():','        return nested()','    return inner()']
        i=Inspector(self.root)
        self.assertEqual(i.navigate('callers','nested')['hits'][0]['name'],'inner')
        self.assertEqual([x['name'] for x in i.navigate('callees','outer')['hits']],['inner'])
