"""Offline regression tests with synthetic ontology/schema fixtures, not real EDAM."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from rdflib import Graph, URIRef, Literal
from rdflib.namespace import OWL, RDF, RDFS, XSD

SCRIPT = Path(__file__).with_name('curate.py')
BASE='http://edamontology.org/'

class Tests(unittest.TestCase):
    def test_pipeline(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            def save(name,obj): (p/name).write_text(json.dumps(obj))
            g=Graph()
            for id,label,deprecated in [('operation_0492','Multiple sequence alignment',False),('data_2976','Protein sequences',False),('format_1929','FASTA',False),('operation_9999','Old operation',True),('operation_0004','Operation',False)]:
                n=URIRef(BASE+id); g.add((n,RDF.type,OWL.Class)); g.add((n,RDFS.label,Literal(label)))
                if deprecated:g.add((n,OWL.deprecated,Literal(True,datatype=XSD.boolean)))
            g.serialize(destination=p/'edam.owl',format='xml')
            entry={'name':'Example','description':'Example synthetic tool','homepage':'https://example.org','biotoolsID':'example'}
            save('entry.json',entry)
            save('schema.json',{'$schema':'http://json-schema.org/draft-04/schema#','type':'array','items':{'type':'object','required':['name','description','homepage','function'],'properties':{'function':{'type':'array','minItems':1}}}})
            f=[{'operation':[{'uri':BASE+'operation_0492','term':'Multiple sequence alignment'}],'input':[{'data':{'uri':BASE+'data_2976','term':'Protein sequences'},'format':[{'uri':BASE+'format_1929','term':'FASTA'}]}],'note':'Supports gap-penalty and substitution-matrix options.','parameters':['P1']}]
            prov=json.loads((SCRIPT.parent.parent/'references/provenance-template.json').read_text())
            rev='a'*40
            prov.update({'run':{'id':'test','started_at':'2026-01-01T00:00:00Z','model':'fixture','skill_version':'1.0.0'},'tool':{'biotoolsID':'example','entry_url':'https://example.org','retrieved_at':'2026-01-01T00:00:00Z'},'source':{'url':'https://example.org/repo','revision':rev,'revision_type':'git_commit','identity_rationale':'synthetic fixture','version_alignment':'matched'},'resources':{'edam_url':'fixture','schema_url':'fixture'},'inspection':{'scope':'synthetic','limitations':[]},'existing_annotation_comparison':{'summary':'none'},'semantic_review':{'performed':True,'notes':'synthetic','human_review':'pending'},'status':'complete','generic_functions':[{'id':'F1','mode':'align','operations':['align'],'inputs':[],'outputs':[],'evidence_ids':['E1']}],'evidence':[{'id':'E1','kind':'code','url':'https://example.org/'+rev+'/a','path':'a','line_start':1,'line_end':2,'summary':'synthetic source'}],'parameters':[{'id':'P1','generic_function_ids':['F1'],'name':'--gap-open','description':'Gap open penalty','value_type':'float','default_value':10.0,'default_source':'code_default','value_evidence_ids':['E1'],'allowed_values':[]}]})
            for ptr,concept in [('/function/0/operation/0',f[0]['operation'][0]),('/function/0/input/0/data',f[0]['input'][0]['data']),('/function/0/input/0/format/0',f[0]['input'][0]['format'][0])]:
                prov['annotations'].append({'pointer':ptr,**concept,'generic_function_id':'F1','description':'test','rationale':'test','confidence':'high','evidence_ids':['E1'],'alternatives':[]})
            cmd=[sys.executable,str(SCRIPT),'validate','--entry',str(p/'entry.json'),'--functions',str(p/'functions.json'),'--provenance',str(p/'prov.json'),'--owl',str(p/'edam.owl'),'--schema',str(p/'schema.json'),'--out',str(p/'out')]
            def run(fs,pr):
                save('functions.json',fs);save('prov.json',pr)
                result=subprocess.run(cmd,capture_output=True,text=True)
                return result,json.loads((p/'out/provenance.json').read_text())
            result,report=run(f,prov)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertEqual(report['validation']['status'],'pass');self.assertTrue((p/'out/biotools.json').exists())
            for uri,term,error in [(BASE+'operation_0492','Incorrect label','preferred label mismatch'),(BASE+'operation_9999','Old operation','deprecated'),(BASE+'data_2976','Protein sequences','incorrect ontology branch'),(BASE+'operation_0004','Operation','organizational root'),(BASE+'operation_9998','Unknown','URI not found')]:
                with self.subTest(error=error):
                    bad=copy.deepcopy(f);bad[0]['operation'][0]={'uri':uri,'term':term}
                    result,report=run(bad,prov)
                    self.assertNotEqual(result.returncode,0);self.assertIn(error,' '.join(report['validation']['errors']));self.assertFalse((p/'out/biotools.json').exists())
            bad=copy.deepcopy(prov);bad['annotations'].pop();result,report=run(f,bad)
            self.assertNotEqual(result.returncode,0);self.assertIn('missing annotation provenance',' '.join(report['validation']['errors']))
            for mutate,error in [
                (lambda pr: pr.update({'parameters':[dict(pr['parameters'][0],value_type='enum',allowed_values=[])]}),'enum parameters need a non-empty allowed_values array'),
                 (lambda pr: pr.update({'parameters':[dict(pr['parameters'][0],default_source=None)]}),'default_value requires default_source'),
                 (lambda pr: pr.update({'parameters':[dict(pr['parameters'][0],generic_function_ids=['F99'])]}),'must reference at least one known generic function ID'),
                 (lambda pr: pr.update({'parameters':[dict(pr['parameters'][0],value_evidence_ids=[])]}),'code/example defaults need value_evidence_ids'),
                 (lambda pr: pr.update({'parameters':[dict(pr['parameters'][0],id='P1'),dict(pr['parameters'][0],id='P1')]}),'duplicate parameter ID'),
                 (lambda pr: pr.update({'parameters':'many'}),'provenance parameters must be an array')]:
                with self.subTest(error=error):
                    bad=copy.deepcopy(prov);mutate(bad);result,report=run(f,bad)
                    self.assertNotEqual(result.returncode,0);self.assertIn(error,' '.join(report['validation']['errors']));self.assertFalse((p/'out/biotools.json').exists())
            # A whitelisted function-level note passes; an unknown function field does not.
            noted=copy.deepcopy(f);noted[0]['note']='Optional parameters: see provenance.';result,report=run(noted,prov)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            badf=copy.deepcopy(f);badf[0]['params']=[];result,report=run(badf,prov)
            self.assertNotEqual(result.returncode,0);self.assertIn('unexpected field',' '.join(report['validation']['errors']))
            # Function-level parameter assignment cross-checks against provenance links.
            for params_val,error in [(['P9'],'unknown parameter ID'), ([],'linked to F1 in provenance but not assigned'), ('P1','must be an array of parameter ID strings')]:
                with self.subTest(error=error):
                    badf=copy.deepcopy(f);badf[0]['parameters']=params_val;result,report=run(badf,prov)
                    self.assertNotEqual(result.returncode,0);self.assertIn(error,' '.join(report['validation']['errors']));self.assertFalse((p/'out/biotools.json').exists())
            # Assignment survives into the emitted payload only as note/cmd/operation/input/output.
            result,report=run(f,prov)
            emitted=json.loads((p/'out/biotools.json').read_text())[0]['function'][0]
            self.assertNotIn('parameters',emitted);self.assertIn('note',emitted)
            s=subprocess.run([sys.executable,str(SCRIPT),'search','--owl',str(p/'edam.owl'),'--branch','format','--query','FASTA'],capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(s.stdout)['matches'][0]['uri'],BASE+'format_1929')

    def test_index_and_compact_search(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            g=Graph()
            for id,label in [('operation_0004','Operation'),('operation_0244','Sequence alignment'),('operation_0492','Multiple sequence alignment'),('data_2976','Protein sequences'),('format_1929','FASTA')]:
                n=URIRef(BASE+id); g.add((n,RDF.type,OWL.Class)); g.add((n,RDFS.label,Literal(label)))
                if id=='operation_0492':
                    g.add((n,RDFS.subClassOf,URIRef(BASE+'operation_0244')))
            g.serialize(destination=p/'edam.owl',format='xml')
            idx=str(p/'index.json')
            s=subprocess.run([sys.executable,str(SCRIPT),'index','--owl',str(p/'edam.owl'),'--out',idx],capture_output=True,text=True)
            self.assertEqual(s.returncode,0,s.stdout+s.stderr)
            summary=json.loads(s.stdout); self.assertEqual(summary['terms'],5)
            compact=subprocess.run([sys.executable,str(SCRIPT),'search','--index',idx,'--branch','operation','--query','multiple sequence alignment','--limit','1'],capture_output=True,text=True,check=True)
            compact=json.loads(compact.stdout)
            self.assertEqual(compact['matches'][0]['uri'],BASE+'operation_0492')
            self.assertIn('definition',compact['matches'][0]); self.assertIn('parents',compact['matches'][0])
            self.assertNotIn('synonyms',compact['matches'][0])
            full=subprocess.run([sys.executable,str(SCRIPT),'search','--index',idx,'--branch','operation','--query','multiple sequence alignment','--limit','1','--full'],capture_output=True,text=True,check=True)
            self.assertIn('synonyms',json.loads(full.stdout)['matches'][0])
            # Compact output stays small even without a fixpoint.
            self.assertLess(len(compact['matches'][0]['definition']),400)
            # term / children inspection.
            t=subprocess.run([sys.executable,str(SCRIPT),'term','--index',idx,'--uri',BASE+'operation_0244'],capture_output=True,text=True,check=True)
            t=json.loads(t.stdout); self.assertEqual(t['term'],'Sequence alignment')
            self.assertEqual([c['uri'] for c in t['children']],[BASE+'operation_0492'])
            c=subprocess.run([sys.executable,str(SCRIPT),'children','--index',idx,'--uri',BASE+'operation_0244'],capture_output=True,text=True,check=True)
            self.assertEqual([x['uri'] for x in json.loads(c.stdout)['children']],[BASE+'operation_0492'])
            # map: batched queries, deduplicated.
            (p/'queries.json').write_text(json.dumps({'op':{'branch':'operation','query':'multiple sequence alignment'},'dup':{'branch':'operation','query':'MULTIPLE SEQUENCE ALIGNMENT'},'fmt':{'branch':'format','query':'FASTA'}}))
            m=subprocess.run([sys.executable,str(SCRIPT),'map','--index',idx,'--queries',str(p/'queries.json'),'--limit','3'],capture_output=True,text=True,check=True)
            m=json.loads(m.stdout)['results']
            self.assertEqual(m['op'],m['dup'])
            self.assertEqual(m['op'][0]['uri'],BASE+'operation_0492')
            # The index cache round-trips through the validator with identical hashes.
            entry={'name':'Example','description':'Example synthetic tool','homepage':'https://example.org','biotoolsID':'example'}
            (p/'entry.json').write_text(json.dumps(entry))
            (p/'schema.json').write_text(json.dumps({'type':'array','items':{'type':'object','required':['name','description','homepage','function'],'properties':{'function':{'type':'array','minItems':1}}}}))
            f=[{'operation':[{'uri':BASE+'operation_0492','term':'Multiple sequence alignment'}],'input':[{'data':{'uri':BASE+'data_2976','term':'Protein sequences'},'format':[]}],'parameters':['P1']}]
            prov=json.loads((SCRIPT.parent.parent/'references/provenance-template.json').read_text())
            rev='b'*40
            prov.update({'run':{'id':'t2','started_at':'2026-01-01T00:00:00Z','model':'fixture','skill_version':'1.0.0'},'tool':{'biotoolsID':'example','entry_url':'https://example.org','retrieved_at':'2026-01-01T00:00:00Z'},'source':{'url':'https://example.org/repo','revision':rev,'revision_type':'git_commit','identity_rationale':'fixture','version_alignment':'matched'},'resources':{'edam_url':'fixture','schema_url':'fixture'},'inspection':{'scope':'synthetic','limitations':[]},'existing_annotation_comparison':{'summary':'none'},'semantic_review':{'performed':True,'notes':'synthetic','human_review':'pending'},'status':'complete','generic_functions':[{'id':'F1','mode':'align','operations':['align'],'inputs':[],'outputs':[],'evidence_ids':['E1']}],'evidence':[{'id':'E1','kind':'code','url':'https://example.org/'+rev+'/a','path':'a','line_start':1,'line_end':2,'summary':'synthetic source'}],'parameters':[{'id':'P1','generic_function_ids':['F1'],'name':'--gap-open','description':'Gap open penalty','value_type':'float','default_value':10.0,'default_source':'code_default','value_evidence_ids':['E1'],'allowed_values':[]}]})
            for ptr,concept in [('/function/0/operation/0',f[0]['operation'][0]),('/function/0/input/0/data',f[0]['input'][0]['data'])]:
                prov['annotations'].append({'pointer':ptr,**concept,'generic_function_id':'F1','description':'test','rationale':'test','confidence':'high','evidence_ids':['E1'],'alternatives':[]})
            (p/'functions.json').write_text(json.dumps(f)); (p/'prov.json').write_text(json.dumps(prov))
            common=['--entry',str(p/'entry.json'),'--functions',str(p/'functions.json'),'--provenance',str(p/'prov.json'),'--schema',str(p/'schema.json'),'--out',str(p/'out2')]
            r1=subprocess.run([sys.executable,str(SCRIPT),'validate',*common,'--owl',str(p/'edam.owl')],capture_output=True,text=True)
            r2=subprocess.run([sys.executable,str(SCRIPT),'validate',*common,'--index',idx],capture_output=True,text=True)
            self.assertEqual(r1.returncode,0,r1.stdout+r1.stderr)
            self.assertEqual(r2.returncode,0,r2.stdout+r2.stderr)
            def resources(out):
                return json.loads((Path(out)/'provenance.json').read_text())['validation']['resources']
            self.assertEqual(resources(p/'out2')['owl_sha256'],digest_owl := __import__('hashlib').sha256((p/'edam.owl').read_bytes()).hexdigest())
            self.assertTrue((p/'out2'/'biotools.json').exists())
            self.assertEqual(r1.stdout,r2.stdout)
            r3=subprocess.run([sys.executable,str(SCRIPT),'validate',*common,'--index',str(p/'out2'/'biotools.json')],capture_output=True,text=True)
            self.assertNotEqual(r3.returncode,0)

if __name__=='__main__':unittest.main()
