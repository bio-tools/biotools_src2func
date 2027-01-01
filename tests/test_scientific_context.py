import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import scientific_context as context
from compare_report import scientific_inventory
from common import write


class ScientificContextTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        write(self.path/'source-index.json',[])
        self.goal=dict(goal='Expression profile clustering',inputs='cell expression matrix',
                       outputs='clusters',queries=['leiden'],sources=['P1'])

    def test_primary_first_and_bounded_embedded_abstracts(self):
        pubs=[dict(pmid=str(i),metadata={'abstract':'a'*6000}) for i in range(1,7)]
        pubs[0]['type']=['Benchmarking study']
        pubs[-1]['type']=['Primary']
        with patch.object(context,'lookup') as lookup:
            docs,_=context.collect(self.path,dict(publication=pubs),{})
        lookup.assert_not_called()
        self.assertEqual([x['identifiers']['pmid'] for x in docs],['6','2','3'])
        self.assertLessEqual(sum(len(x['text']) for x in docs),7600)

    def test_remote_fallback_and_local_mode(self):
        entry=dict(publication=[dict(pmcid='PMC123')])
        with patch.object(context,'env',return_value='auto'),patch.object(context,'lookup',side_effect=TimeoutError):
            docs,notes=context.collect(self.path,entry,{})
            self.assertFalse(docs)
            self.assertTrue(notes)
        with patch.object(context,'env',return_value='local'),patch.object(context,'lookup') as lookup:
            context.collect(self.path,entry,{})
            lookup.assert_not_called()

    def test_lookup_rejects_mismatched_results(self):
        from io import BytesIO
        data=dict(resultList=dict(result=[dict(pmid='123',abstractText='wrong'),
                                          dict(pmid='456',abstractText='right')]))
        with patch.object(context,'urlopen',return_value=BytesIO(json.dumps(data).encode())):
            self.assertEqual(context.lookup({'pmid':'456'})[0],'right')

    def test_readme_and_escaping(self):
        write(self.path/'source-index.json',[dict(path='docs/README.md'),dict(path='README.md')])
        with patch.object(context,'lines',return_value=['x'*12000]):
            docs,_=context.collect(self.path,{},dict(repo_path='unused',revision='rev'))
        self.assertEqual(docs[0]['path'],'README.md')
        self.assertEqual(len(docs[0]['text']),9500)
        write(self.path/'scientific-context.json',dict(goals=[dict(self.goal,goal='<tag>')],sources=docs,notes=[]))
        self.assertIn('&lt;tag&gt;',scientific_inventory(self.path))
        self.assertFalse((self.path/'inspection-extract.json').exists())

    def test_matching_and_document_validation(self):
        self.assertEqual(context.matched_goal([self.goal],'clustering','expression'),self.goal)
        self.assertIsNone(context.matched_goal([self.goal],'Read data','FASTA'))
        with self.assertRaises(ValueError):
            context.validate_goals([self.goal],[dict(id='R')])
