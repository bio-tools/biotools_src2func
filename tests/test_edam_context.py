"""Small ontology fixtures for the enriched index and candidate retrieval."""
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))

from rdflib import Graph, Namespace, Literal, BNode
from rdflib.namespace import OWL, RDF, RDFS
from edam_index import freeze, verify
from edam_search import batch, details, search


class EdamContext(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.snapshot=self.root/'snapshot'
        e=Namespace('http://edamontology.org/')
        g=Graph()
        for key,label in [('data_1000','Image'),('data_1001','Protein'),
                          ('data_1002','Protein sequence'),('data_1003','Protein report'),
                          ('format_1001','Image encoding'),('format_1002','Raster'),
                          ('operation_1001','Visualise')]:
            g.add((e[key],RDF.type,OWL.Class))
            g.add((e[key],RDFS.label,Literal(label)))
        g.add((e.format_1002,RDFS.subClassOf,e.format_1001))
        g.add((e.format_1002,e.file_extension,Literal('ras.gz')))
        g.add((e.data_1003,e.notRecommendedForAnnotation,Literal(True)))
        for src,prop in [(e.format_1001,e.is_format_of),(e.operation_1001,e.has_output)]:
            link=BNode()
            g.add((src,RDFS.subClassOf,link))
            g.add((link,RDF.type,OWL.Restriction))
            g.add((link,OWL.onProperty,prop))
            g.add((link,OWL.someValuesFrom,e.data_1000))
        g.serialize(self.root/'test.owl',format='xml')
        (self.root/'schema.json').write_text('{"type":"array"}')
        freeze(self.root/'test.owl',self.root/'schema.json',self.snapshot,'fixture','fixture')
        self.idx,_=verify(self.snapshot,raw=True)

    def test_graph_navigation_and_extensions(self):
        self.assertEqual(search(self.idx,'format','sample.ras.gz',1)[0]['id'],'format_1002')
        self.assertEqual(details(self.idx,'format_1002')['inherited_is_format_of'],
                         ['data_1000 via format_1001'])
        self.assertEqual(details(self.idx,'data_1000')['incoming']['has_output'],
                         ['operation_1001 Visualise'])
        self.assertIn('annotation_guidance',details(self.idx,'data_1003'))
        self.assertEqual(details(self.idx,'format_1001')['children'],['format_1002 Raster'])

    def test_format_context_stays_with_its_data_item(self):
        claims=self.root/'claims.tsv'
        claims.write_text('id\tfunction\tio\trole\tdescription\tevidence\n'
                          'C01\tF01\tA\toutput.data\tProtein analysis\tE01\n'
                          'C02\tF01\tA\toutput.format\t.ras.gz\tE01\n'
                          'C03\tF01\tB\toutput.data\tProtein analysis\tE01\n'
                          'C04\tF01\tA\tinput.data\tProtein analysis\tE01\n')
        rows=batch(self.snapshot,claims,limit=3,cache=self.root/'cache.json')
        hints={cid:[x['id'] for x in group['candidates'] if x.get('context')]
               for group in rows for cid in group['claims']}
        self.assertEqual(hints,{'C01':['data_1000'],'C02':[],'C03':[],'C04':[]})

    def test_same_format_family_distinct_data_contexts(self):
        claims=self.root/'claims.tsv'
        claims.write_text('id\tfunction\tio\trole\tdescription\tevidence\n'
                          'C01\tF01\tA\toutput.data\tDistance matrix\tE01\n'
                          'C02\tF01\tA\toutput.format\tPHYLIP\tE01\n'
                          'C03\tF01\tB\toutput.data\tSequence alignment\tE01\n'
                          'C04\tF01\tB\toutput.format\tPHYLIP\tE01\n')
        rows=batch(self.snapshot,claims,cache=self.root/'cache.json')
        self.assertEqual({tuple(r['claims']):r['associated_data'] for r in rows if r['branch']=='format'},
                         {('C02',):'Distance matrix',('C04',):'Sequence alignment'})

    def test_exact_identifier_survives_object_ranking(self):
        idx=self.idx['terms']
        idx['data_1010']=dict(idx['data_1001'],labels=['Protein identifier'],synonyms=['Accession'],
                              ancestors=['http://edamontology.org/data_0842'],uri='http://edamontology.org/data_1010')
        for q in ['data_1010','Protein identifier','Accession']:
            self.assertEqual(search(self.idx,'data',q,1)[0]['id'],'data_1010')
        self.assertEqual(search(self.idx,'data','Protein sequence with associated metadata',1)[0]['id'],'data_1002')

    def test_scientific_head_and_long_description_share_candidate_budget(self):
        claims=self.root/'claims.tsv'
        claims.write_text('id\tfunction\tio\trole\tdescription\tevidence\n'
                          'C01\tF01\tA\toutput.data\tImage — visualization of a protein sequence report\tE01\n')
        rows=batch(self.snapshot,claims,limit=3,cache=self.root/'cache.json')
        hits=[r['id'] for r in rows[0]['candidates']]
        self.assertEqual(hits[0],'data_1000')
        self.assertEqual(len(set(hits)),3)
        self.assertIn('protein sequence',rows[0]['query'])
