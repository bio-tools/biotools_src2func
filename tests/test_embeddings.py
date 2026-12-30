"""Hybrid search can be tested without downloading the optional CPU model."""
from importlib.util import find_spec
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from common import read
from edam_embeddings import document,configured,build_index,SemanticIndex
from edam_search import batch,search
from run import Runner


def term(key,label,**other):
    item=dict(branch=key.split('_')[0],labels=[label],synonyms=[],definitions=[],
              uri='http://edamontology.org/'+key,parents=[],deprecated=False,organizational=False)
    item.update(other)
    return item


class FakeIndex:
    fingerprint='test-index'
    def nearest(self,branch,query,limit):
        if branch!='operation':
            raise AssertionError('unexpected embedding lookup')
        return ('operation_2','operation_3','operation_4','data_5','operation_6')


class Hybrid(unittest.TestCase):
    def setUp(self):
        self.idx={'terms':{
            'operation_1':term('operation_1','Sequence alignment',synonyms=['align sequences']),
            'operation_2':term('operation_2','Read mapping',definitions=['Place a read on a genome.'],
                               parents=['http://edamontology.org/operation_1']),
            'operation_3':term('operation_3','Hidden',organizational=True),
            'operation_4':term('operation_4','Obsolete',deprecated=True),
            'data_5':term('data_5','Genomic data'),
            'operation_6':term('operation_6','Assembly'),
            'format_1':term('format_1','FASTA')}}
        self.semantic=FakeIndex()

    def test_exact_synonyms_win_and_formats_stay_lexical(self):
        self.assertEqual(search(self.idx,'operation','align sequences',1,self.semantic)[0]['id'],'operation_1')
        self.assertEqual(search(self.idx,'format','FASTA',1,self.semantic)[0]['id'],'format_1')
        self.assertIsNone(configured('missing',{},'off'))

    @unittest.skipUnless(find_spec('numpy'), 'LSA requires numpy')
    def test_local_lsa_round_trip_and_integrity(self):
        manifest={'index_sha256':'test'}
        with tempfile.TemporaryDirectory() as tmp, patch('edam_embeddings.verify',return_value=(self.idx,manifest)):
            path=Path(tmp)/'embeddings'/'edam-lsa'
            build_index(tmp,path,backend='lsa')
            index=configured(tmp,manifest)
            self.assertEqual(index.nearest('operation','genome',1),('operation_2',))
            self.assertEqual(index.nearest('data','genomic',5),('data_5',))
            self.assertEqual(index.nearest('operation','zzzzzz',5),())
            self.assertEqual(set(read(path/'index.json')['ids']),{'operation_1','operation_2','operation_6','data_5'})
            with self.assertRaisesRegex(ValueError,'snapshot'):
                SemanticIndex(path,'different')
            (path/'projection.npz').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'checksum'):
                SemanticIndex(path,'test')

    def test_fusion_respects_branch_and_eligibility(self):
        hits=search(self.idx,'operation','where does this read belong',5,self.semantic)
        self.assertEqual({t['id'] for t in hits},{'operation_1','operation_2','operation_6'})
        mapping=next(t for t in hits if t['id']=='operation_2')
        self.assertEqual(mapping['parent_labels'],['Sequence alignment'])
        text=document(self.idx['terms']['operation_2'],self.idx['terms'])
        self.assertIn('Place a read on a genome.',text)
        self.assertIn('Sequence alignment',text)

    def test_hybrid_cache_isolated_from_lexical_and_new_index(self):
        with tempfile.TemporaryDirectory() as tmp, patch('edam_search.verify',return_value=(self.idx,{'index_sha256':'test'})):
            path=Path(tmp)/'claims.tsv'
            path.write_text('id\tfunction\tio\trole\tdescription\tevidence\nC01\tF01\t\toperation\tgenome\tE01\n')
            cache=path.with_name('cache.json')
            batch(tmp,path,cache=cache)
            batch(tmp,path,cache=cache,embeddings=self.semantic)
            self.semantic.fingerprint='changed'
            batch(tmp,path,cache=cache,embeddings=self.semantic)
            self.assertEqual(len(read(cache)['queries']),3)

    def test_mapping_model_isolated_from_other_stages(self):
        with tempfile.TemporaryDirectory() as tmp, patch('run.ensure',return_value=(self.idx,{})):
            runner=Runner(tmp,tmp,'unused','','extractor','reviewer','core',mapping_model='mapper',embeddings='off')
            response={'choices':[{'message':{'content':'{"mappings":[]}'},'finish_reason':'stop'}]}
            with patch('run.api_request',return_value=response) as call:
                runner.stage('map',{'claims':[]})
            self.assertEqual(call.call_args.args[2]['model'],'mapper')
            self.assertEqual((runner.model,runner.review_model),('extractor','reviewer'))


if __name__=='__main__':unittest.main()
