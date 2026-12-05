import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from common import write,read,digest
from run_files import artifact
from prepare import new_run,pin
from edam_index import ensure,freeze,verify
from edam_search import batch,search
from source_inspect import Inspector
from build import build,FUNCTIONS,CLAIMS,EVIDENCE,MAPPINGS,PARAMETERS
from run import Runner,table
from review_gate import publish
from rdflib import Graph,URIRef,Literal
from rdflib.namespace import OWL,RDF,RDFS


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.repo=self.root/'repo';self.repo.mkdir()
        subprocess.run(['git','init','-q',str(self.repo)],check=True)
        (self.repo/'cli.py').write_text('def parse_fasta(path):\n    return read_sequences(path)\ndef align(seqs):\n    return multiple_alignment(seqs)\ndef output(aln):\n    write_alignment(aln)\n')
        subprocess.run(['git','-C',str(self.repo),'add','cli.py'],check=True)
        subprocess.run(['git','-C',str(self.repo),'-c','user.name=Test','-c','user.email=test@example.org','commit','-qm','fixture'],check=True)
        entry=self.root/'entry.json';write(entry,{'biotoolsID':'fixture','name':'Fixture','homepage':'https://github.com/example/fixture','description':'Synthetic example','version':['1'],'function':[]})
        self.run=new_run('fixture',entry,self.root);pin(self.run,'https://github.com/example/fixture','HEAD','synthetic fixture','matched',local=self.repo)
        g=Graph();base='http://edamontology.org/'
        ont=URIRef(base);g.add((ont,RDF.type,OWL.Ontology));g.add((ont,OWL.versionInfo,Literal('synthetic-test')))
        for ident,label in [('operation_1111','Multiple sequence alignment'),('data_2222','Protein sequences'),('format_3333','FASTA'),('operation_4444','Obsolete operation'),('operation_0004','Operation'),('data_5555','Alignment'),('operation_6666','Alignment refinement')]:
            n=URIRef(base+ident);g.add((n,RDF.type,OWL.Class));g.add((n,RDFS.label,Literal(label)))
            if ident=='operation_4444':g.add((n,OWL.deprecated,Literal(True)))
        owl=self.root/'fixture.owl';g.serialize(owl,format='xml')
        schema=self.root/'schema.json';write(schema,{'type':'array','items':{'type':'object','required':['name','description','homepage','biotoolsID','function'],'properties':{'function':{'type':'array','minItems':1}}}})
        self.snap=self.root/'snapshot';freeze(owl,schema,self.snap,'https://example.org/fixture.owl','https://example.org/schema.json')
        self.functions=[{'id':'F01','mode':'Align sequences'}]
        self.claims=[{'id':'C01','function':'F01','io':'','role':'operation','description':'Multiple sequence alignment','evidence':'E01'},{'id':'C02','function':'F01','io':'I01','role':'input.data','description':'Protein sequences','evidence':'E02'},{'id':'C03','function':'F01','io':'I01','role':'input.format','description':'FASTA','evidence':'E02'}]
        self.evidence=[{'id':'E01','kind':'code','path':'cli.py','start':3,'end':4,'summary':'Calls alignment.'},{'id':'E02','kind':'code','path':'cli.py','start':1,'end':2,'summary':'Calls input parser.'}]
        self.mappings=[{'claim':c['id'],'edam_id':ident,'confidence':'high','rationale':'Synthetic fixture match','alternatives':''} for c,ident in zip(self.claims,['operation_1111','data_2222','format_3333'])]
    def drafts(self):
        Inspector(self.run).read('cli.py',1,6)
        for name,rows,fields in [('functions',self.functions,FUNCTIONS),('claims',self.claims,CLAIMS),('evidence',self.evidence,EVIDENCE),('mappings',self.mappings,MAPPINGS)]:table(artifact(self.run,name+'.tsv'),rows,fields)
        write(artifact(self.run,'extraction.json'),{'profile':'core','scope':'CLI','limitations':[]})
    def review(self,decision='approve',findings=None):
        Inspector(self.run,'review').read('cli.py',1,6)
        write(artifact(self.run,'review.json'),{'candidate_sha256':digest(artifact(self.run,'candidate.json')),'provenance_sha256':digest(artifact(self.run,'provenance.candidate.json')),'reviewer':'fixture-reviewer','decision':decision,'comparison':'No previous functions','findings':findings or [],'limitations':[]})
    def test_success_and_review(self):
        self.drafts();r=build(self.run,self.snap);self.assertEqual(r['annotations'],3);self.assertFalse(artifact(self.run,'biotools.json').exists())
        self.review();self.assertTrue(publish(self.run));p=read(artifact(self.run,'provenance.json'));self.assertEqual(p['status'],'complete');self.assertEqual(len(p['annotations']),3);self.assertEqual(read(artifact(self.run,'biotools.json'))[0]['function'][0]['input'][0]['format'][0]['term'],'FASTA')
    def test_bad_id_branch_deprecated_root(self):
        self.drafts()
        for ident in ['operation_9999','data_2222','operation_4444','operation_0004']:
            with self.subTest(ident=ident):
                self.mappings[0]['edam_id']=ident;table(artifact(self.run,'mappings.tsv'),self.mappings,MAPPINGS)
                with self.assertRaises(ValueError):build(self.run,self.snap)
                self.assertFalse(artifact(self.run,'candidate.json').exists())
    def test_unresolved_data_drops_format(self):
        self.drafts();self.mappings[1].update(edam_id='',confidence='unresolved');table(artifact(self.run,'mappings.tsv'),self.mappings,MAPPINGS);build(self.run,self.snap);p=read(artifact(self.run,'provenance.candidate.json'));self.assertEqual(p['status'],'partial');self.assertEqual(len(p['unresolved']),2)
    def test_reject(self):
        self.drafts();build(self.run,self.snap);self.review('reject');self.assertFalse(publish(self.run));self.assertFalse(artifact(self.run,'biotools.json').exists())
        self.assertIn('status: <b>review_failed</b>',(self.run/'comparison.html').read_text())
    def test_major_finding_rejects_even_approve(self):
        self.drafts();build(self.run,self.snap);self.review('approve',[{'severity':'major','pointer':'scope','comment':'Incorrect function'}]);self.assertFalse(publish(self.run))
    def test_review_without_evidence_rejected(self):
        self.drafts();build(self.run,self.snap);self.review();artifact(self.run,'inspection-review.json').unlink()
        with self.assertRaises(ValueError):publish(self.run)
    def test_changed_draft(self):
        self.drafts();build(self.run,self.snap);self.review();artifact(self.run,'mappings.tsv').write_text('modified')
        with self.assertRaises(ValueError):publish(self.run)
    def test_ontology_index_tamper(self):
        idx=read(self.snap/'edam-index.json');idx['terms']['operation_1111']['labels']=['Wrong'];write(self.snap/'edam-index.json',idx)
        with self.assertRaises(ValueError):verify(self.snap)
        m=read(self.snap/'manifest.json');m['index_sha256']=digest(self.snap/'edam-index.json');write(self.snap/'manifest.json',m)
        with self.assertRaises(ValueError):verify(self.snap,raw=True)
    def test_inspection_dedup_and_budget(self):
        i=Inspector(self.run);self.assertEqual(len(i.read('cli.py',1,4)['lines']),4);self.assertEqual(i.read('cli.py',2,5)['lines'],[[5,'def output(aln):']]);i.state['budget']=i.state['bytes']
        with self.assertRaises(ValueError):i.overview()
        self.assertTrue(read(i.ledger)['budget_exhausted'])
    def test_unread_evidence_rejected(self):
        self.drafts();self.evidence[0]['end']=100;table(artifact(self.run,'evidence.tsv'),self.evidence,EVIDENCE)
        with self.assertRaises(ValueError):build(self.run,self.snap)
    def test_parameter_link(self):
        self.drafts()
        row={'id':'P01','functions':'F01','name':'threshold','description':'Example threshold',
             'type':'float','default_json':'0.5','default_source':'code','evidence':'E01'}
        table(artifact(self.run,'parameters.tsv'),[row],PARAMETERS)
        build(self.run,self.snap)
        self.review()
        self.assertTrue(publish(self.run))
        p=read(self.run/'provenance.json')
        self.assertEqual(p['parameters'][0]['default'],0.5)
        self.assertEqual(p['generic_functions'][0]['parameters'],['P01'])
        self.assertTrue((self.run/'drafts'/'parameters.tsv').is_file())
        self.assertTrue((self.run/'audit'/'review.json').is_file())
        html=(self.run/'comparison.html').read_text()
        self.assertIn('Parameters (1)',html)
        self.assertIn('threshold',html)
        self.assertEqual({file.name for file in self.run.iterdir()},
                         {'audit','drafts','biotools.json','provenance.json','comparison.html'})
    def test_symbol_index(self):
        hits=Inspector(self.run).symbols()['hits'];self.assertTrue(any('def align' in h['symbol'] for h in hits))
    def git_head(self, repo):
        out = subprocess.run(['git','-C',str(repo),'rev-parse','HEAD'],capture_output=True,text=True,check=True)
        return out.stdout.strip()

    def test_oversized_evidence_range_kept(self):
        # Write a 200-line file into the pinned worktree equivalent and cite a
        # 160-line span; the reader cannot produce it, so patch the ledger.
        import json as _json
        big=self.repo/'big.py';big.write_text('\n'.join(f'x{i}=0' for i in range(200))+'\n')
        subprocess.run(['git','-C',str(self.repo),'add','big.py'],check=True)
        subprocess.run(['git','-C',str(self.repo),'-c','user.name=Test','-c','user.email=test@example.org','commit','-qm','big'],check=True)
        run=self.run
        src=read(artifact(run,'source.json'));src['revision']=self.git_head(self.repo)
        write(artifact(run,'source.json'),src)
        from source_index import index as _index
        write(artifact(run,'source-index.json'),_index(self.repo,src['revision'],''))
        self.evidence.append({'id':'E10','kind':'code','path':'big.py','start':'5','end':'164','summary':'Long routine summarized.'})
        self.claims[1]['evidence']='E02;E10'
        self.drafts()
        ledger=read(artifact(run,'inspection-extract.json'));ledger['ranges']['big.py']=[[1,200]];write(artifact(run,'inspection-extract.json'),ledger)
        table(artifact(run,'evidence.tsv'),self.evidence,EVIDENCE)
        build(run,self.snap)
        p=read(artifact(run,'provenance.candidate.json'))
        self.assertTrue(any('exceeds the 150-line contract' in l for l in p['limitations']))
        self.assertTrue(any(e['id']=='E10' for e in p['evidence']))

    def extra_claim(self, evidence_id='E01'):
        self.claims.append({'id':'C10','function':'F01','io':'','role':'operation','description':'Second valid operation','evidence':evidence_id})
        self.mappings.append({'claim':'C10','edam_id':'operation_1111','confidence':'high','rationale':'valid alternative','alternatives':''})

    def test_wrong_edam_selection_rejected_not_fatal(self):
        self.extra_claim();self.drafts();self.mappings[0]['edam_id']='data_2222'  # data term for an operation role
        table(artifact(self.run,'mappings.tsv'),self.mappings,MAPPINGS);build(self.run,self.snap)
        p=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual(len(p['rejected']),1)
        self.assertIn('branch mismatch',p['rejected'][0]['reason'])
        self.assertEqual(p['rejected'][0]['claim_id'],'C01')
        self.assertEqual(p['status'],'partial')
        # the remaining valid claims still built a candidate
        self.assertTrue(artifact(self.run,'candidate.json').exists())

    def test_unknown_function_rejected_not_fatal(self):
        self.extra_claim();self.claims[0]['function']='F99';self.drafts()
        table(artifact(self.run,'claims.tsv'),self.claims,CLAIMS);build(self.run,self.snap)
        p=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual(p['rejected'][0]['claim_id'],'C01')
        self.assertIn('invalid claim structure',p['rejected'][0]['reason'])

    def test_ensure_builds_missing_manifest(self):
        import shutil as sh
        legacy=self.root/'legacy';legacy.mkdir()
        sh.copyfile(self.root/'fixture.owl',legacy/'EDAM.owl')
        sh.copyfile(self.root/'schema.json',legacy/'biotoolsj.json')
        idx,m=ensure(legacy)
        self.assertEqual(len(idx['terms']),7)
        self.assertIn('generated in place',m['note'])
        # Idempotent: second call verifies instead of rebuilding.
        idx2,m2=ensure(legacy)
        self.assertEqual(m2['index_sha256'],m['index_sha256'])
        # A directory with nothing to build from still fails clearly.
        empty=self.root/'empty';empty.mkdir()
        with self.assertRaises(ValueError):ensure(empty)

    def test_duplicate_operations_merged(self):
        # Two operation claims mapping to the same EDAM concept merge, not fail.
        self.claims.append({'id':'C20','function':'F01','io':'','role':'operation','description':'Second step, same concept','evidence':'E01'})
        self.mappings.append({'claim':'C20','edam_id':'operation_1111','confidence':'high','rationale':'same concept','alternatives':''})
        self.drafts();build(self.run,self.snap)
        p=read(artifact(self.run,'provenance.candidate.json'))
        ops=[a for a in p['annotations'] if '/operation/' in a['pointer']]
        self.assertEqual({a['claim_id'] for a in ops},{'C01','C20'})
        self.assertEqual(len({a['pointer'] for a in ops}),1)
        self.assertEqual(len(read(artifact(self.run,'candidate.json'))[0]['function'][0]['operation']),1)

    def test_registry_evidence_check(self):
        # The original entry's URIs get an evidence status in the provenance.
        entry=read(artifact(self.run,'entry.json'));entry['function']=[{'operation':[{'uri':'http://edamontology.org/operation_1111','term':'Multiple sequence alignment'},{'uri':'http://edamontology.org/operation_9999','term':'Unrelated'}],'input':[],'output':[]}]
        write(artifact(self.run,'entry.json'),entry)
        self.drafts();build(self.run,self.snap)
        p=read(artifact(self.run,'provenance.candidate.json'))
        re_=p['existing_annotation_comparison']['registry_evidence']
        by_uri={x['uri']:x['status'] for x in re_}
        self.assertIn('kept',by_uri['http://edamontology.org/operation_1111'])
        self.assertEqual(by_uri['http://edamontology.org/operation_9999'],'pending')
        self.review()
        with self.assertRaisesRegex(ValueError,'missing registry checks'):
            publish(self.run)
        review=read(artifact(self.run,'review.json'))
        review['registry_checks']=[{
            'uri':'http://edamontology.org/operation_9999','status':'not_found',
            'reason':'The inspected entry point calls alignment.',
            'ranges':[{'path':'cli.py','start':3,'end':10}],
        }]
        with self.assertRaisesRegex(ValueError,'unread or invalid range'):
            publish(self.run,review)
        review['registry_checks'][0]['ranges'][0]['end']=4
        self.assertTrue(publish(self.run,review))
        checks=read(artifact(self.run,'provenance.json'))['existing_annotation_comparison']['registry_evidence']
        self.assertEqual(checks[1]['status'],'not_found')
        self.assertIn('#L3-L4',checks[1]['ranges'][0]['url'])

    def test_bare_operation_merges_into_unique_io_match(self):
        self.functions.append({'id':'F02','mode':'Align by alternative method'})
        self.extra_claim()
        self.claims[-1]['function']='F02'
        self.drafts();build(self.run,self.snap)
        functions=read(artifact(self.run,'candidate.json'))[0]['function']
        self.assertEqual(len(functions),1)
        self.assertEqual(len(functions[0]['operation']),1)
        self.assertEqual(functions[0]['input'][0]['format'][0]['term'],'FASTA')
        annotations=read(artifact(self.run,'provenance.candidate.json'))['annotations']
        operation_claims=[a for a in annotations if '/operation/' in a['pointer']]
        self.assertEqual({a['claim_id'] for a in operation_claims},{'C01','C10'})
        self.assertEqual(len({a['pointer'] for a in operation_claims}),1)

    def test_duplicate_functions_merged(self):
        # Two separate functions with identical emitted signature must merge to one.
        self.functions.append({'id':'F02','mode':'Second mode'})
        self.claims += [
            {'id':'C20','function':'F02','io':'','role':'operation','description':'Second identical operation','evidence':'E01'},
            {'id':'C21','function':'F02','io':'I02','role':'input.data','description':'Protein sequences again','evidence':'E02'},
            {'id':'C22','function':'F02','io':'I02','role':'input.format','description':'FASTA again','evidence':'E02'}]
        self.mappings += [
            {'claim':'C20','edam_id':'operation_1111','confidence':'high','rationale':'same','alternatives':''},
            {'claim':'C21','edam_id':'data_2222','confidence':'high','rationale':'same','alternatives':''},
            {'claim':'C22','edam_id':'format_3333','confidence':'high','rationale':'same','alternatives':''}]
        self.drafts();build(self.run,self.snap)
        p=read(artifact(self.run,'provenance.candidate.json'))
        # both operation claims annotate the single emitted function
        ops=[a for a in p['annotations'] if '/operation/' in a['pointer']]
        self.assertEqual(len({a['pointer'].split('/')[2] for a in ops}),1)
        self.assertEqual(p['generic_functions'][1]['merged_into'],'F01')
        self.assertEqual(p['unresolved'],[])

    def test_distinct_operations_with_identical_io_are_merged(self):
        self.functions.append({'id':'F02','mode':'Refine alignment'})
        self.claims.append({'id':'C04','function':'F01','io':'O01','role':'output.data',
                            'description':'Sequence alignment','evidence':'E01'})
        self.mappings.append({'claim':'C04','edam_id':'data_5555','confidence':'high',
                              'rationale':'Alignment output','alternatives':''})
        second_mode=[dict(row,id='C1'+row['id'][2],function='F02',io=row['io'].replace('01','02'))
                     for row in self.claims]
        self.claims.extend(reversed(second_mode))
        self.mappings.extend([dict(row,claim=claim['id'])
                              for row,claim in zip(self.mappings,second_mode)])
        self.mappings[4]['edam_id']='operation_6666'
        self.drafts();build(self.run,self.snap)
        functions=read(artifact(self.run,'candidate.json'))[0]['function']
        self.assertEqual(len(functions),1)
        self.assertEqual([op['term'] for op in functions[0]['operation']],
                         ['Multiple sequence alignment','Alignment refinement'])
        self.assertEqual(len(functions[0]['input']),1)
        self.assertEqual(len(functions[0]['output']),1)
        provenance=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual(provenance['validation']['ontology_terms_checked'],5)
        self.assertEqual(provenance['unresolved'],[])
        self.assertEqual(len(provenance['annotations']),8)

        # A missing output mapping does not establish that the outputs match.
        self.mappings[-1].update(edam_id='',confidence='unresolved')
        self.mappings[3].update(edam_id='',confidence='unresolved')
        table(artifact(self.run,'mappings.tsv'),self.mappings,MAPPINGS)
        build(self.run,self.snap)
        self.assertEqual(len(read(artifact(self.run,'candidate.json'))[0]['function']),2)

    def test_distinct_functions_with_shared_inputs_are_preserved(self):
        self.functions.append({'id':'F02','mode':'Align and return a result file'})
        second_mode=[dict(row,id='C1'+row['id'][2],function='F02') for row in self.claims]
        self.claims.extend(second_mode)
        self.claims.append({'id':'C14','function':'F02','io':'O01','role':'output.data',
                            'description':'Sequence alignment','evidence':'E01'})
        self.mappings.extend([dict(row,claim=claim['id']) for row,claim in zip(self.mappings,second_mode)])
        self.mappings.append({'claim':'C14','edam_id':'data_5555','confidence':'high',
                              'rationale':'Alignment output','alternatives':''})
        self.drafts();build(self.run,self.snap)
        functions=read(artifact(self.run,'candidate.json'))[0]['function']
        self.assertEqual(len(functions),2)
        self.assertEqual(functions[0]['input'],functions[1]['input'])
        self.assertEqual(functions[1]['output'][0]['data']['term'],'Alignment')

    def test_review_only_resume(self):
        uri='http://edamontology.org/operation_6666'
        entry=read(artifact(self.run,'entry.json'))
        entry['function']=[{'operation':[{'uri':uri,'term':'Alignment refinement'}]}]
        write(artifact(self.run,'entry.json'),entry)
        self.drafts();build(self.run,self.snap)
        write(artifact(self.run,'failure.json'),{'error':'interrupted review'})
        r=Runner(self.run,self.snap,'https://example.org/v1','','m','review-m','core')
        Inspector(self.run,'review').read('cli.py',1,4)
        def fake(base,key,payload):
            if not any(message['role']=='tool' for message in payload['messages']):
                call={'id':'read1','type':'function','function':{'name':'source',
                      'arguments':json.dumps({'action':'read','path':'cli.py','start':3,'end':4})}}
                return {'choices':[{'message':{'tool_calls':[call]},'finish_reason':'tool_calls'}]}
            result={'decision':'approve','comparison':'ok','findings':[],'limitations':[],
                    'registry_checks':[{'uri':uri,'status':'supported','reason':'Cites an earlier attempt.',
                                        'ranges':[{'path':'cli.py','start':1,'end':4}]}]}
            return {'choices':[{'message':{'content':json.dumps(result)},'finish_reason':'stop'}]}
        with patch('run.api_request',side_effect=fake):
            ok=r.review_only()
        self.assertTrue(ok);self.assertTrue(artifact(self.run,'biotools.json').exists())
        self.assertFalse(artifact(self.run,'failure.json').exists())
        p=read(artifact(self.run,'provenance.json'));self.assertEqual(p['semantic_review']['reviewer'],'review-m')
        self.assertEqual(p['status'],'partial')
        self.assertEqual(p['semantic_review']['registry_checks'][0]['status'],'not_checked')
        self.assertEqual(p['semantic_review']['registry_checks'][0]['ranges'],[])
        self.assertFalse(artifact(self.run,'registry-refinement').exists())
        archive=artifact(self.run,'inspection-review-attempts')/'attempt-001.json'
        self.assertEqual(read(archive)['ranges']['cli.py'],[[1,4]])
        self.assertEqual(read(artifact(self.run,'inspection-review.json'))['ranges']['cli.py'],[[3,4]])
        # second resume attempt must refuse (already published)
        with self.assertRaises(ValueError):Runner(self.run,self.snap,'x','','m','m','core').review_only()

    def test_incomplete_automated_review_is_resumable(self):
        self.drafts();build(self.run,self.snap)
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        answer={'decision':'approve','comparison':'No previous functions','findings':[],'limitations':[]}
        response={'choices':[{'message':{'content':json.dumps(answer)},'finish_reason':'stop'}]}
        with patch('run.api_request',return_value=response) as request:
            with self.assertRaisesRegex(ValueError,'review must inspect'):
                runner.review_only()
        self.assertEqual(request.call_args.args[2]['model'],'m')
        self.assertFalse(artifact(self.run,'review.json').exists())
        self.assertFalse(artifact(self.run,'biotools.json').exists())

    def test_runner_integrates_verified_registry_term(self):
        uri='http://edamontology.org/operation_6666'
        entry=read(artifact(self.run,'entry.json'))
        entry['function']=[{'operation':[{'uri':uri,'term':'Alignment refinement'}]}]
        write(artifact(self.run,'entry.json'),entry)
        self.drafts();build(self.run,self.snap)
        review_calls=[]
        def fake(base,key,payload):
            messages=payload['messages']
            if '# Integrate verified registry terms' in messages[0]['content']:
                data=json.loads(messages[1]['content'])
                self.assertEqual([x['uri'] for x in data['supported']],[uri])
                result={'functions':[],'edits':[{'uri':uri,'claim':'C01','rationale':'More precise operation',
                                                'rationone':''}]}
            elif not any(message['role']=='tool' for message in messages):
                tool_call={'id':'read1','type':'function','function':{'name':'source',
                           'arguments':json.dumps({'action':'read','path':'cli.py','start':3,'end':4})}}
                return {'choices':[{'message':{'tool_calls':[tool_call]},'finish_reason':'tool_calls'}]}
            else:
                data=json.loads(messages[1]['content'])
                review_calls.append(data)
                result={'decision':'approve','comparison':'Reviewed','findings':[],'limitations':[],
                        'registry_checks':[{'uri':uri,'status':'supported','reason':'This call refines the alignment.',
                                           'ranges':[{'path':'cli.py','start':3,'end':4}]}]
                        if data['registry_only'] else []}
            return {'choices':[{'message':{'content':json.dumps(result)},'finish_reason':'stop'}]}
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m','m','core')
        with patch('run.api_request',side_effect=fake):
            self.assertTrue(runner.review_only())
        self.assertEqual(len(review_calls),2)
        output=read(artifact(self.run,'biotools.json'))[0]['function'][0]['operation']
        self.assertEqual([op['uri'] for op in output],[uri])
        refined=read(artifact(self.run,'provenance.json'))
        self.assertEqual(refined['run']['registry_refinement']['claims'],{'C01':uri})
        self.assertEqual(read(artifact(self.run,'review.json'))['candidate_sha256'],digest(artifact(self.run,'candidate.json')))
        self.assertEqual(read(artifact(self.run,'registry-refinement')/'status.json')['status'],'applied')
        html=(self.run/'comparison.html').read_text()
        self.assertIn('compared from <span class="mono">biotools.json</span>',html)
        self.assertNotIn('>Multiple sequence alignment</div>',html)
        baseline=artifact(self.run,'registry-refinement')/'baseline'
        self.assertEqual(read(baseline/'biotools.json')[0]['function'][0]['operation'][0]['term'],
                         'Multiple sequence alignment')

    def test_rejected_registry_revision_keeps_reviewed_baseline(self):
        uri='http://edamontology.org/operation_6666'
        entry=read(artifact(self.run,'entry.json'))
        entry['function']=[{'operation':[{'uri':uri,'term':'Alignment refinement'}]}]
        write(artifact(self.run,'entry.json'),entry)
        self.drafts();build(self.run,self.snap)
        Inspector(self.run,'review').read('cli.py',3,4)
        initial_hash=digest(artifact(self.run,'candidate.json'))
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m','m','core')
        def fake(stage,data,run_dir=None):
            if stage=='refine':
                return {'functions':[],'edits':[{'uri':uri,'claim':'C01','rationale':'More precise operation'}]}
            initial=bool(data['registry_only'])
            return {'reviewer':'m','candidate_sha256':data['candidate_sha256'],
                    'provenance_sha256':data['provenance_sha256'],'comparison':'Reviewed',
                    'decision':'approve' if initial else 'reject','findings':[],'limitations':[],
                    'registry_checks':[{'uri':uri,'status':'supported','reason':'Refinement is available.',
                                       'ranges':[{'path':'cli.py','start':3,'end':4}]}] if initial else []}
        with patch.object(runner,'stage',side_effect=fake):
            self.assertTrue(runner.review_only())
        self.assertEqual(digest(artifact(self.run,'candidate.json')),initial_hash)
        self.assertEqual(read(artifact(self.run,'review.json'))['candidate_sha256'],initial_hash)
        self.assertEqual(read(artifact(self.run,'registry-refinement')/'status.json')['status'],'review_failed')

    def test_api_request_retries_5xx(self):
        import urllib.error
        calls=[]
        def handler(req,timeout=None):
            calls.append(1)
            if len(calls)<3:raise urllib.error.HTTPError(req.full_url,502,'bad gateway',{},None)
            class R:
                def read(self):return b'{"choices":[{"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}'
                def __enter__(self):return self
                def __exit__(self,*a):return False
            return R()
        with patch('urllib.request.urlopen',side_effect=handler),patch('time.sleep'):
            from run import api_request
            r=api_request('https://example.org/v1','','model-x' and {'model':'m','messages':[]})
        self.assertEqual(len(calls),3)

    def test_json_repair_retry(self):
        captured=[]
        broken='{"mappings": ['
        answers=[broken,'{}',json.dumps({'mappings':self.mappings})]
        def fake(base,key,payload):
            content=answers[len(captured)]
            captured.append(payload)
            return {'choices':[{'message':{'content':content},'finish_reason':'stop'}],
                    'usage':{'prompt_tokens':10,'completion_tokens':5}}
        r=Runner(self.run,self.snap,'https://example.org/v1','','m','m','core')
        with patch('run.api_request',side_effect=fake):
            out=r.stage('map',{'functions':self.functions,'claims':self.claims,'candidates':[]})
        self.assertEqual(out['mappings'],self.mappings)
        self.assertEqual(len(captured),3)
        self.assertTrue(all('tools' not in request for request in captured[1:]))
        self.assertTrue(all(msg['content']!=broken for request in captured[1:] for msg in request['messages']))
        self.assertEqual(r.input_used,30)

    def test_output_repair_respects_input_budget(self):
        response={'choices':[{'message':{'content':'{"mappings": ['},'finish_reason':'length'}],
                  'usage':{'prompt_tokens':10}}
        r=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core',input_budget=10)
        with patch('run.api_request',return_value=response) as request:
            with self.assertRaisesRegex(ValueError,'input token budget'):
                r.stage('map',{'claims':self.claims})
        request.assert_called_once()

    def test_extraction_rejects_dangling_exclusion(self):
        r=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        output={'functions':self.functions,'claims':self.claims,'evidence':self.evidence,
                'extraction':{'profile':'core','scope':'CLI','limitations':[]}}
        self.assertEqual(r.stage_output('extract',json.dumps(output),{})['excluded'],[])
        output['excluded']=[{'description':'Old mode','reason':'Legacy','evidence':'E17'}]
        with self.assertRaisesRegex(ValueError,'unknown evidence IDs.*E17'):
            r.stage_output('extract',json.dumps(output),{})

    def test_unwrap_stage(self):
        from run import unwrap_stage
        nested = {'extraction': {'functions': [1], 'claims': [2], 'evidence': [], 'excluded': [], 'extraction': {'profile': 'core'}}, 'review': 'phantom'}
        out = unwrap_stage(nested, 'extract')
        self.assertIn('functions', out)          # unwrapped from the nested key
        self.assertEqual(out['functions'], [1])
        self.assertEqual(out['review'], 'phantom')  # unknown sibling kept for warn_extra
        flat = {'functions': [1], 'claims': [2], 'evidence': [], 'excluded': [], 'extraction': {'profile': 'core'}}
        out2 = unwrap_stage(flat, 'extract')
        self.assertEqual(out2['functions'], [1])   # flat shape passes through (merged, same content)
        m = {'mappings': [1]}
        out3 = unwrap_stage({'mapping': m}, 'map')
        self.assertEqual(out3['mappings'], [1])

    def test_candidate_retrieval(self):
        self.drafts();groups=batch(self.snap,artifact(self.run,'claims.tsv'),5);self.assertEqual(groups[0]['candidates'][0]['id'],'operation_1111');self.assertTrue(all(c['id'] not in ('operation_4444','operation_0004') for c in groups[0]['candidates']))
    def test_mock_api_isolated_stages(self):
        captured=[]
        def fake(base,key,payload):
            captured.append(payload['messages'].copy());system=payload['messages'][0]['content'];usage={'prompt_tokens':100,'completion_tokens':20}
            if '# Extraction stage' in system:
                if not any(x['role']=='tool' for x in payload['messages']):
                    msg={'role':'assistant','content':None,'tool_calls':[{'id':'call1','type':'function','function':{'name':'source','arguments':json.dumps({'action':'read','path':'cli.py','start':1,'end':6})}}]}
                    return {'choices':[{'message':msg,'finish_reason':'tool_calls'}],'usage':usage}
                result={'functions':self.functions,'claims':self.claims,'evidence':self.evidence,'excluded':[],'extraction':{'profile':'core','scope':'CLI','limitations':[]}}
            elif '# Mapping stage' in system:result={'mappings':self.mappings}
            elif '# Independent semantic review' in system:
                if not any(x['role']=='tool' for x in payload['messages']):
                    msg={'role':'assistant','content':None,'tool_calls':[{'id':'call2','type':'function','function':{'name':'source','arguments':json.dumps({'action':'read','path':'cli.py','start':3,'end':4})}}]}
                    return {'choices':[{'message':msg,'finish_reason':'tool_calls'}],'usage':usage}
                result={'decision':'approve','comparison':'No previous functions','findings':[],'limitations':[]} 
            else:raise AssertionError(system)
            return {'choices':[{'message':{'role':'assistant','content':json.dumps(result)},'finish_reason':'stop'}],'usage':usage}
        with patch('run.api_request',side_effect=fake):self.assertTrue(Runner(self.run,self.snap,'https://example.org/v1','', 'extract-model','review-model','core').run_all())
        self.assertEqual(len(captured),5);self.assertEqual(len(captured[2]),2);self.assertNotIn('return read_sequences',captured[2][1]['content']);self.assertEqual(len(captured[3]),2);self.assertTrue(artifact(self.run,'usage.jsonl').exists())

if __name__=='__main__':unittest.main()
