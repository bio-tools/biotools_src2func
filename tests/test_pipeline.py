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
from run import Runner,table,dependency_priorities,extraction_gaps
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
        self.run=new_run('fixture',entry,self.root);pin(self.run,'https://github.com/example/fixture','HEAD','synthetic fixture',local=self.repo)
        g=Graph();base='http://edamontology.org/'
        ont=URIRef(base);g.add((ont,RDF.type,OWL.Ontology));g.add((ont,OWL.versionInfo,Literal('synthetic-test')))
        for ident,label in [('operation_1111','Multiple sequence alignment'),('data_2222','Protein sequences'),('format_3333','FASTA'),('format_3334','FASTQ'),('operation_4444','Obsolete operation'),('operation_0004','Operation'),('data_5555','Alignment'),('operation_6666','Alignment refinement')]:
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
        source_path=artifact(self.run,'source.json')
        source=read(source_path)
        source['version_alignment']='unknown'
        write(source_path,source)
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
        self.assertIn('status: <b>failed</b>',(self.run/'comparison.html').read_text())
        outcome=read(artifact(self.run,'provenance.json'))
        self.assertEqual(outcome['failure_kind'],'review_failed')

    def test_approved_secondary_gap_is_reported_as_limited(self):
        self.drafts()
        build(self.run,self.snap)
        self.review()
        review=read(artifact(self.run,'review.json'))
        review.update(core_covered=True,limitations=['Optional export unverified'])
        self.assertTrue(publish(self.run,review))
        p=read(artifact(self.run,'provenance.json'))
        self.assertEqual(p['status'],'complete_with_limitations')
        self.assertTrue(p['semantic_review']['core_covered'])
        self.assertTrue(artifact(self.run,'biotools.json').exists())
        self.assertIn('Optional export unverified',(self.run/'comparison.html').read_text())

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
        self.assertEqual(len(idx['terms']),8)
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

    def test_registry_findings_preserve_evidence_without_penalizing_candidate(self):
        uri='http://edamontology.org/operation_9999'
        entry=read(artifact(self.run,'entry.json'))
        entry['function']=[dict(operation=[dict(uri=uri,term='Unrelated')])]
        write(artifact(self.run,'entry.json'),entry)
        self.drafts()
        build(self.run,self.snap)
        self.review()
        for kind in ('registry_issue','invalid_annotation','other'):
            with self.subTest(kind=kind):
                review=read(artifact(self.run,'review.json'))
                issue=dict(kind=kind,pointer='registry_only',severity='major',
                           comment='operation_9999 concerns <another tool>')
                review['findings']=[issue]
                review['registry_checks']=[dict(uri=uri,status='not_found',reason='Only alignment observed',
                    ranges=[dict(path='cli.py',start=3,end=4)])]
                self.assertTrue(publish(self.run,review))
                prov=read(artifact(self.run,'provenance.json'))
                self.assertEqual(prov['status'],'complete')
                self.assertEqual(prov['existing_annotation_comparison']['registry_findings'],[issue])
                page=(self.run/'comparison.html').read_text().split('id="registry-review"')[1].split('</details>')[0]
                for text in ('&lt;another tool&gt;', 'Only alignment observed', 'operation_9999', '#L3-L4'):
                    self.assertIn(text,page)
        review=read(artifact(self.run,'review.json'))
        self.assertFalse(publish(self.run,dict(review,decision='reject')))
        error=dict(issue,kind='invalid_annotation',pointer='/function/0/operation/0',severity='minor')
        self.assertFalse(publish(self.run,dict(review,findings=[issue,error])))
        with self.assertRaisesRegex(ValueError,'registry_only'):
            publish(self.run,dict(review,findings=[dict(error,kind='registry_issue')]))

    def test_registry_pointer_without_registry_differences_cannot_bypass_gate(self):
        self.drafts()
        build(self.run,self.snap)
        self.review(findings=[dict(kind='invalid_annotation',pointer='registry_only',
                                   severity='major',comment='Invalid claim')])
        self.assertFalse(publish(self.run))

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

    def test_format_variants_and_paired_conversions(self):
        self.functions.append(dict(id='F02',mode='FASTQ input'))
        self.claims.extend([dict(c,id='C1'+c['id'][-1],function='F02') for c in self.claims])
        self.mappings.extend([dict(m,claim='C1'+m['claim'][-1]) for m in self.mappings])
        self.mappings[-1]['edam_id']='format_3334'
        self.drafts()
        build(self.run,self.snap)
        fs=read(artifact(self.run,'candidate.json'))[0]['function']
        self.assertEqual(len(fs),1)
        self.assertEqual([x['term'] for x in fs[0]['input'][0]['format']],['FASTA','FASTQ'])
        p=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual(len(p['annotations']),6)
        for i,fmt in enumerate(['format_3334','format_3333']):
            for j,(role,term) in enumerate([('data','data_2222'),('format',fmt)]):
                cid=f'C{i}{j+4}'
                self.claims.append(dict(self.claims[j+1],id=cid,function=f'F0{i+1}',io='O01',role='output.'+role))
                self.mappings.append(dict(self.mappings[j+1],claim=cid,edam_id=term))
        self.drafts()
        build(self.run,self.snap)
        self.assertEqual(len(read(artifact(self.run,'candidate.json'))[0]['function']),2)

    def test_discover_sibling_handlers(self):
        from format_claims import discover_formats
        files=[dict(path=x,category='io',bytes=100) for x in
               ['export.png','ExportNetworkPNGTask.java','ExportNetworkJPGTask.java',
                'SVGWriter.java','PDFWriter.java','io.py']]
        leads=discover_formats(files,lambda f:['read_csv(path)'] if f['path']=='io.py' else [])
        self.assertEqual(leads['png','output'],'ExportNetworkPNGTask.java')
        self.assertEqual(leads['csv','input'],'io.py:1')
        self.assertTrue(all((x,'output') in leads for x in ['pdf','svg','jpeg']))

    def test_formats_require_correct_direction_and_inspected_lines(self):
        from formats_only import validate_formats
        items=[dict(function='F01',io='I01',role='input.format')]
        result=dict(claims=self.claims[2:],evidence=self.evidence[1:],limitations=[])
        with self.assertRaises(ValueError):
            validate_formats(result,items,{})
        result['claims'][0]['role']='output.format'
        with self.assertRaises(ValueError):
            validate_formats(result,items,{'cli.py':[[1,2]]})

    def test_bad_inventory_falls_back_after_one_retry(self):
        runner=Runner(self.run,self.snap,'unused','','m',None,'core')
        entry={'publication':[dict(metadata=dict(abstract='Sequence alignment.'))]}
        reply={'choices':[{'message':{'content':'invalid'}}]}
        with patch('run.api_request',return_value=reply) as api:
            runner.prepare_context(entry,{})
        self.assertEqual(api.call_count,2)
        self.assertEqual(runner.goals,[])
        report=read(artifact(self.run,'scientific-context.json'))
        self.assertIn('Inventory unavailable',report['notes'][0])
        self.assertNotIn('text',report['sources'][0])

    def test_disable_inventory(self):
        runner=Runner(self.run,self.snap,'unused','','m',None,'core')
        with patch.dict('os.environ',SCIENTIFIC_CONTEXT='off'),patch('run.scientific_context.collect') as load:
            runner.prepare_context({},{})
            load.assert_not_called()
        self.assertFalse(artifact(self.run,'scientific-context.json').exists())

    def test_inventory_reuse_and_retrieval_isolation(self):
        runner=Runner(self.run,self.snap,'unused','','m',None,'core')
        entry={'name':'demo','publication':[dict(pmid='123',metadata=dict(abstract='Sequence alignment.'))]}
        goal=dict(goal='Multiple sequence alignment',inputs='proteins',outputs='alignment',
                  queries=['align'],sources=['P1'])
        reply={'choices':[{'message':{'content':json.dumps(dict(goals=[goal]))}}],
               'usage':dict(prompt_tokens=103,prompt_tokens_details={'cached_tokens':3})}
        with patch('run.api_request',return_value=reply) as api:
            runner.prepare_context(entry,{})
            self.assertNotIn('tools',api.call_args.args[2])
            self.assertEqual(runner.input_used,100)
        fresh=Runner(self.run,self.snap,'unused','','m',None,'core')
        self.assertEqual(fresh.goals,[goal])
        for stage in ['extract','formats','review']:
            with patch('run.api_request',side_effect=StopIteration) as api:
                with self.assertRaises(StopIteration):
                    fresh.stage(stage,{})
                payload=json.loads(api.call_args.args[2]['messages'][1]['content'])
                self.assertEqual('scientific_goals' in payload,stage!='formats')
        self.drafts()
        path=artifact(self.run,'claims.tsv')
        cache=self.snap/'cache.json'
        baseline=batch(self.snap,path,1,cache=cache)
        hinted=batch(self.snap,path,1,cache=cache,goals=fresh.goals)
        self.assertIn('scientific_hint',hinted[0])
        self.assertNotIn('scientific_hint',hinted[-1])
        self.assertEqual(baseline[0]['candidates'][0],hinted[0]['candidates'][0])
        self.assertEqual(baseline,batch(self.snap,path,1,cache=cache))

    def test_opening_searches_only_for_initial_extraction(self):
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        for stage,data,expected in [('extract',{},True),('formats',{},True),
                                    ('extract',{'targeted_request':'check export'},False),
                                    ('review',{},False),('map',{},False)]:
            with self.subTest(stage=stage,data=data),patch('run.api_request',side_effect=StopIteration) as request:
                with self.assertRaises(StopIteration):
                    runner.stage(stage,data)
                payload=request.call_args.args[2]
                prompt=payload['messages'][0]['content']
                inputs=json.loads(payload['messages'][1]['content'])
                self.assertEqual('source_languages' in inputs,expected)
                self.assertEqual('In your first response' in prompt,expected)
                self.assertEqual('Full inspection allows' in prompt,expected and stage=='extract')
                if expected:
                    self.assertEqual(inputs['source_languages'],{'python':1})
                    for action in ('readers','writers','formats'):
                        self.assertIn('"action":"'+action+'"',prompt)

    def test_coverage_reminders_during_full_inspection(self):
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        tool=dict(id='overview',type='function',function=dict(name='source',arguments='{"action":"overview"}'))
        reply={'choices':[{'message':{'tool_calls':[tool]},'finish_reason':'tool_calls'}]}
        with patch('run.api_request',side_effect=[reply]*18+[StopIteration]) as request:
            with self.assertRaises(StopIteration):
                runner.stage('extract',{})
        for turn,expected in [(6,0),(7,1),(18,1),(19,2)]:
            messages=request.call_args_list[turn-1].args[2]['messages']
            self.assertEqual(sum(m['role']=='user' and m['content'].startswith('Coverage check')
                                 for m in messages),expected)

    def test_cross_block_context_preserves_direction_and_function(self):
        from run import data_context
        op,data,fmt=self.claims
        claims=[op,data,fmt,dict(fmt,id='C04',description='Other',role='output.format'),
                dict(fmt,id='C05',description='Different',function='F02'),
                dict(fmt,id='C06',description='Separate',io='I02')]
        context=data_context([data],claims)
        self.assertEqual(context,{'F01':{'operations':[op['description']],
                                        'formats_by_claim':{'C02':['FASTA']}}})
        self.assertEqual(data_context(self.claims,claims),{})
        self.assertNotIn('E02',str(context))

    def test_review_context_preserves_provenance_and_checks(self):
        from run import review_context
        self.drafts()
        build(self.run,self.snap)
        prov=read(artifact(self.run,'provenance.candidate.json'))
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        with patch.object(runner,'stage') as stage:
            runner.review_candidate(self.run,prov)
        data=stage.call_args.args[1]
        saved=json.dumps(data,sort_keys=True)
        compact=review_context(data)
        self.assertEqual(compact['registry_only'],data['registry_only'])
        self.assertEqual(compact['candidate'],data['candidate'])
        self.assertEqual(compact['generic_functions'],data['generic_functions'])
        self.assertNotIn('url',compact['evidence'][0])
        self.assertNotIn('candidate_sha256',compact)
        self.assertEqual(saved,json.dumps(data,sort_keys=True))
        self.assertLess(len(json.dumps(compact)),len(saved))

    def test_formats_only(self):
        from formats_only import run_formats
        path=artifact(self.run,'entry.json')
        entry=read(path)
        entry['function']=[dict(input=[dict(data=dict(term='Protein sequences'))])]
        write(path,entry)
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        answers=[dict(claims=self.claims[2:],evidence=self.evidence[1:],limitations=[]),
                 dict(mappings=self.mappings[2:])]
        def respond(*args):
            payload=args[2]
            if len(payload['messages'])==2 and len(answers)==2:
                self.assertIn('format_leads',payload['messages'][1]['content'])
                schema=payload['tools'][0]['function']['parameters']['properties']
                self.assertIn('readers',schema['action']['enum'])
                return {'choices':[{'message':dict(role='assistant',tool_calls=[dict(id='find1',
                    type='function',function=dict(name='source',arguments=json.dumps(
                    dict(action='readers',language='python',query='fasta'))))])}]}
            if len(payload['messages'])==4 and len(answers)==2:
                hit=json.loads(payload['messages'][-1]['content'])['hits'][0]
                self.assertEqual((hit['path'],hit['line']),('cli.py',1))
                return {'choices':[{'message':dict(role='assistant',tool_calls=[dict(id='read1',
                    type='function',function=dict(name='source',arguments=json.dumps(
                    dict(action='read',path='cli.py',start=1,end=2))))])}]}
            return {'choices':[{'message':dict(content=json.dumps(answers.pop(0)))}]}
        with patch('run.api_request',side_effect=respond):
            run_formats(runner,table)
        result=read(self.run/'formats.json')
        self.assertEqual(result['items'][0]['suggestions'][0]['term'],'FASTA')
        self.assertEqual(entry,read(path))
        self.assertFalse((self.run/'biotools.json').exists())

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

    def test_consolidation_keeps_distinct_outputs_and_claim_links(self):
        self.functions.append({'id':'F02','mode':'Refine alignment'})
        self.claims.extend([
            {'id':'C20','function':'F02','io':'','role':'operation','description':'Refinement','evidence':'E01'},
            {'id':'C21','function':'F02','io':'O01','role':'output.data','description':'Alignment','evidence':'E01'},
        ])
        self.mappings.extend([
            {'claim':'C20','edam_id':'operation_6666','confidence':'high','rationale':'valid','alternatives':''},
            {'claim':'C21','edam_id':'data_5555','confidence':'high','rationale':'valid','alternatives':''},
        ])
        self.drafts()
        groups=[{'functions':['F01','F02'],'rationale':'Related alignment operations'}]
        write(artifact(self.run,'consolidation.json'),{'groups':groups})
        result=build(self.run,self.snap)
        self.assertEqual(result['functions'],1)
        function=read(artifact(self.run,'candidate.json'))[0]['function'][0]
        self.assertEqual(len(function['operation']),2)
        self.assertEqual(function['input'][0]['format'][0]['term'],'FASTA')
        self.assertEqual(function['output'][0]['data']['term'],'Alignment')
        evidence=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual(evidence['run']['function_consolidation'],groups)
        self.assertEqual({a['claim_id'] for a in evidence['annotations']},{'C01','C02','C03','C20','C21'})
        self.assertIn('consolidation.json',evidence['validation']['inputs'])
        self.review()
        self.assertTrue(publish(self.run))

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
        self.assertEqual(p['status'],'complete_with_limitations')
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

    def test_correction_and_registry_edit_share_one_final_review(self):
        uri='http://edamontology.org/operation_6666'
        entry=read(artifact(self.run,'entry.json'))
        entry['function']=[{'operation':[{'uri':uri,'term':'Alignment refinement'}]}]
        write(artifact(self.run,'entry.json'),entry)
        self.drafts()
        build(self.run,self.snap)
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        stages=[]
        def fake(stage,data,run_dir=None):
            stages.append(stage)
            if stage=='map':
                return {'mappings':[dict(self.mappings[2],edam_id='format_3334')]}
            if stage=='refine':
                self.assertEqual(data['protected_claims'],['C03'])
                self.assertTrue(any(x['uri'].endswith('format_3334') for x in data['annotations']))
                return {'functions':[],'edits':[{'uri':uri,'claim':'C01','rationale':'More specific'}]}
            Inspector(run_dir,'review').read('cli.py',3,4)
            first=data['correction_available']
            result=dict(decision='partial' if first else 'approve',comparison='Reviewed',findings=[],
                        limitations=[],registry_checks=[])
            if first:
                result.update(remap_claims=['C03'],registry_checks=[dict(uri=uri,status='supported',
                    reason='Refines alignment',ranges=[dict(path='cli.py',start=3,end=4)])])
            return runner.stage_output(stage,json.dumps(result),data,{'cli.py':[[3,4]]})
        with patch.object(runner,'stage',side_effect=fake):
            self.assertTrue(runner.review_only())
        self.assertEqual(stages,['review','map','refine','review'])
        final=read(artifact(self.run,'biotools.json'))[0]['function'][0]
        self.assertEqual(final['operation'][0]['uri'],uri)
        self.assertEqual(final['input'][0]['format'][0]['term'],'FASTQ')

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

    def correction_run(self, request, final='approve', initial='reject'):
        self.drafts()
        build(self.run,self.snap)
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        stages=[]
        def fake(stage,data,run_dir=None):
            stages.append(stage)
            if stage=='review':
                Inspector(run_dir,'review').read('cli.py',3,4)
                first=stages.count('review')==1
                self.assertEqual(data['correction_available'], first)
                result=dict(decision=initial if first else final,comparison='Reviewed',
                            findings=[dict(severity='minor',pointer='scope',comment='Check refinement')],
                            limitations=[],**(request if first else {'remap_claims':['C01']}))
            elif stage=='extract':
                self.assertIn('targeted_request',data)
                Inspector(run_dir,'correction').read('cli.py',3,4)
                result=dict(functions=[],claims=[dict(self.claims[0],id='C04',description='Refine',evidence='E03')],
                            evidence=[dict(self.evidence[0],id='E03')],excluded=[],
                            extraction=dict(profile='core',scope='target',limitations=['targeted']))
            elif stage=='map':
                cid='C04' if 'extract' in stages else 'C01'
                self.assertEqual([x['id'] for x in data['claims']],[cid])
                self.assertNotIn('evidence',data['claims'][0])
                self.assertEqual(data['review_findings'][0]['comment'],'Check refinement')
                self.assertEqual(len(data['previous_mappings']),int(cid=='C01'))
                self.assertTrue(any(cid in x['claims'] for x in data['candidates']))
                result={'mappings':[dict(self.mappings[0],claim=cid,edam_id='operation_6666')]}
            else:
                self.fail(stage)
            return runner.stage_output(stage,json.dumps(result),data)
        with patch.object(runner,'stage',side_effect=fake):
            ok=runner.review_only()
        return ok,stages,artifact(self.run,'review-correction')

    def test_remap_only_once(self):
        ok,stages,work=self.correction_run({'remap_claims':['C01']})
        self.assertTrue(ok)
        self.assertEqual(stages,['review','map','review'])
        self.assertEqual(read(work/'baseline/review.json')['decision'],'reject')
        self.assertEqual(read(work/'status.json')['status'],'applied')
        f=read(self.run/'biotools.json')[0]['function'][0]
        self.assertEqual(f['operation'][0]['term'],'Alignment refinement')
        self.assertEqual(f['input'][0]['format'][0]['term'],'FASTA')

    def test_targeted_extraction_then_remap(self):
        ok,stages,work=self.correction_run({'extraction_request':'Check for refinement'})
        self.assertTrue(ok)
        self.assertEqual(stages,['review','extract','map','review'])
        self.assertTrue(artifact(self.run,'inspection-correction.json').is_file())
        p=read(self.run/'provenance.json')
        self.assertEqual(p['inspection']['scope'],'CLI')
        self.assertIn('targeted',p['limitations'])
        self.assertEqual(len(p['annotations']),4)
        for name,value in p['validation']['inputs'].items():
            self.assertEqual(digest(artifact(self.run,name)),value)

    def test_second_rejection_stops(self):
        ok,stages,work=self.correction_run({'remap_claims':['C01']},final='reject')
        self.assertFalse(ok)
        self.assertEqual(stages,['review','map','review'])
        self.assertEqual(read(work/'status.json')['status'],'review_failed')
        self.assertFalse((self.run/'biotools.json').exists())

    def test_remap_skips_documentation_only_operation_and_reviews_new_evidence(self):
        self.claims.append(dict(self.claims[0],id='C05',description='Refine',evidence='E05'))
        self.evidence.append(dict(self.evidence[0],id='E05',kind='documentation'))
        self.mappings.append(dict(self.mappings[0],claim='C05',edam_id='operation_6666'))
        ok,stages,work=self.correction_run({'remap_claims':['C05'],'extraction_request':'Trace refinement'})
        self.assertTrue(ok)
        self.assertEqual(stages,['review','extract','map','review'])
        status=read(work/'status.json')
        self.assertEqual(status['skipped_missing_evidence'],['C05'])
        self.assertEqual(status['remap_claims'],['C04'])
        p=read(self.run/'provenance.json')
        self.assertEqual([c['claim_id'] for c in p['rejected']],['C05'])
        self.assertIn('C04',{a['claim_id'] for a in p['annotations']})

    def test_no_mapping_call_for_missing_evidence_alone(self):
        self.claims.append(dict(self.claims[0],id='C05',description='Refine',evidence='E05'))
        self.evidence.append(dict(self.evidence[0],id='E05',kind='documentation'))
        self.mappings.append(dict(self.mappings[0],claim='C05',edam_id='operation_6666'))
        ok,stages,work=self.correction_run({'remap_claims':['C05']})
        self.assertFalse(ok)
        self.assertEqual(stages,['review'])
        self.assertIn('targeted extraction',read(work/'status.json')['error'])

    def test_unknown_remap_keeps_accepted_baseline(self):
        ok,stages,work=self.correction_run({'remap_claims':['C99']},initial='partial')
        self.assertTrue(ok)
        self.assertEqual(stages,['review'])
        self.assertEqual(read(work/'status.json')['status'],'failed')
        self.assertTrue((self.run/'biotools.json').exists())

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

    def extract_formats(self,description,**data):
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        output=dict(functions=self.functions,claims=self.claims[:2]+[dict(self.claims[2],description=description)],
                    evidence=self.evidence,extraction=dict(profile='core',scope='CLI',limitations=[]))
        return runner.stage_output('extract',json.dumps(output),data)

    def test_alternate_formats_share_input_and_evidence(self):
        for description in (['FASTA','FASTQ','fasta'],'FASTA or FASTQ, optionally gzip-compressed'):
            result=self.extract_formats(description)
            self.claims=result['claims']
            self.assertEqual(self.claims[2:],[dict(self.claims[2],description='FASTA'),
                                              dict(self.claims[2],id='C04',description='FASTQ')])
        self.mappings.append(dict(self.mappings[2],claim='C04',edam_id='format_3334'))
        self.drafts()
        build(self.run,self.snap)
        data=read(artifact(self.run,'candidate.json'))[0]['function'][0]['input']
        self.assertEqual(len(data),1)
        self.assertEqual([x['term'] for x in data[0]['format']],['FASTA','FASTQ'])
        prov=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual([a['evidence_ids'] for a in prov['annotations'][-2:]],[['E02'],['E02']])

    def test_format_lists_and_qualifiers(self):
        result=self.extract_formats('PNG/JPEG and other cv2-supported images via cv2.imread; ND2 via nd2; NRRD via pynrrd; DAX via dedicated loader')
        self.assertEqual([c['description'] for c in result['claims'][2:]],['PNG','JPEG','ND2','NRRD','DAX'])
        for text in ['Matrix Market (mtx, mtx.gz) format','CSV with sample,gene columns','TIFF images (.tif/.tiff)']:
            self.assertEqual(self.extract_formats(text)['claims'][2]['description'],text)
        ambiguous=self.extract_formats('PNG/JPEG not supported')
        self.assertEqual(ambiguous['claims'],self.claims[:2])
        self.assertTrue(ambiguous['extraction']['limitations'])
        sam='SAM (unmapped reads via --readFilesType SAM SE/PE, parsed field-by-field)'
        self.assertEqual(self.extract_formats(sam)['claims'][2]['description'],sam)
        self.assertEqual(self.extract_formats('SAM (unsupported SE/PE)')['claims'],self.claims[:2])

    def test_tentative_mapping_can_be_reconsidered_without_publishing_it(self):
        runner=Runner(self.run,self.snap,'unused','','m',None,'core')
        row=dict(self.mappings[1],confidence='low',alternatives='data_5555')
        output=runner.stage_output('map',json.dumps({'mappings':[row]}),{'claims':self.claims})
        self.mappings[1]=output['mappings'][0]
        self.drafts()
        build(self.run,self.snap)
        p=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual(p['rejected'],[])
        self.assertEqual(p['unresolved'][0]['candidates'],['data_2222','data_5555'])
        self.assertEqual(p['unresolved'][1]['needs_data'],'C02')
        self.assertEqual([a['claim_id'] for a in p['annotations']],['C01'])

    def test_verified_registry_addition_with_proposed_id(self):
        from registry_refinement import apply_plan
        self.drafts()
        uri='http://edamontology.org/format_3334'
        supported={uri:dict(roles=['input.format'],id='format_3334',reason='Reader accepts FASTQ',
                            ranges=[dict(path='cli.py',start=1,end=2)])}
        edit=dict(claim='C22',function='F01',role='input.format',io='I01',
                  description='FASTQ',uri=uri,rationale='Alternate encoding')
        tables,applied=apply_plan(self.run,dict(functions=[],edits=[edit]),supported)
        self.assertEqual(applied,{'C04':uri})
        self.assertEqual(tables[1][-1]['io'],'I01')
        with self.assertRaisesRegex(ValueError,'invalid or duplicate'):
            apply_plan(self.run,dict(functions=[],edits=[dict(uri=uri,claim='C22',rationale='x')]),supported)

    def test_batch_reads_match_individual_git_blobs(self):
        from source_index import batch_lines,lines
        i=Inspector(self.run)
        files=i.files*2
        expected=[(f,lines(i.meta['repo_path'],f)) for f in files]
        self.assertEqual(list(batch_lines(i.meta['repo_path'],files)),expected)
        with self.assertRaises(ValueError):
            list(batch_lines(i.meta['repo_path'],[dict(files[0],bytes=0)]))

    def test_large_implementation_file_is_searchable(self):
        inspector=Inspector(self.run)
        inspector.files=[dict(inspector.files[0],bytes=310000)]
        self.assertTrue(inspector.locate(['multiple_alignment'])['hits'])
        self.assertTrue(inspector.search('multiple_alignment')['hits'])
        self.assertTrue(inspector.symbols('def align')['hits'])
        self.assertEqual(inspector.state['ranges'],{})

    def test_narrow_citation_only_within_original_inspected_source(self):
        from run import add_evidence
        old=dict(self.evidence[0],end=175)
        draft=dict(functions=self.functions,claims=self.claims,evidence=[old])
        content=json.dumps(dict(evidence=[self.evidence[0]]))
        revised=json.loads(add_evidence(draft,content,{'cli.py':[[3,4]]}))
        self.assertEqual(revised['evidence'],[self.evidence[0]])
        with self.assertRaises(ValueError):
            add_evidence(draft,content,{'cli.py':[[3,3]]})
        with self.assertRaises(ValueError):
            add_evidence(revised,content,{'cli.py':[[3,4]]})

    def test_repeated_io_during_correction_remaps_missing_parent(self):
        self.drafts()
        work=self.root/'correction'
        work.mkdir()
        for name in ('functions.tsv','claims.tsv','evidence.tsv','mappings.tsv','entry.json'):
            (work/name).write_bytes(artifact(self.run,name).read_bytes())
        write(work/'inspection-correction.json',{'ranges':{'cli.py':[[1,4]]}})
        runner=Runner(self.run,self.snap,'unused','','m',None,'core')
        p=dict(generic_functions=[dict(claims=[dict(self.claims[0],evidence_ids=['E01'])])],
               evidence=self.evidence,unresolved=[dict(generic_function_id='F01',needs_one_operation=['C01'])])
        repeated=[dict(c,id=f'C{i}',evidence='E03') for i,c in enumerate(self.claims[1:],4)]
        def fake(stage,data,run_dir=None):
            if stage=='extract':
                return dict(functions=[],claims=repeated,evidence=[dict(self.evidence[1],id='E03')])
            self.assertEqual(stage,'map')
            self.assertEqual([c['id'] for c in data['claims']],['C01'])
            return dict(mappings=self.mappings[:1])
        with patch.object(runner,'stage',side_effect=fake):
            result=runner.correct_claims(work,dict(extraction_request='Trace input',findings=[]),p)
        self.assertEqual(result['remap_claims'],['C01'])
        self.assertEqual((work/'claims.tsv').read_bytes(),artifact(self.run,'claims.tsv').read_bytes())

    def test_correction_ids_are_local_to_added_evidence(self):
        from run import rekey_additions,normalize_rows
        extra=dict(claims=[dict(self.claims[0],evidence='E01;E03')],
                   evidence=[self.evidence[0].copy(),dict(self.evidence[1],id='E03')])
        rekey_additions(extra,self.claims,self.evidence)
        self.assertEqual(extra['claims'][0]['id'],'C04')
        self.assertEqual(extra['claims'][0]['evidence'],'E04;E03')
        self.assertEqual(extra['evidence'][0]['id'],'E04')
        self.assertEqual(self.claims[0]['evidence'],'E01')
        row=normalize_rows([dict(self.evidence[0],kind='interface')],EVIDENCE,'evidence')[0]
        self.assertEqual(row['kind'],'documentation')

    def test_targeted_formats_respect_ids_and_cap(self):
        result=self.extract_formats(['PNG','JPEG','TIFF'],existing_claims=[{'id':'C04'}],max_new_claims=4)
        self.assertEqual([c['id'] for c in result['claims']],['C01','C02','C03','C05'])
        self.assertTrue(result['extraction']['limitations'])

    def test_high_confidence_format_triggers_automatic_parent_repair(self):
        self.check_parent_repair(False)

    def test_review_sees_data_dependency_and_repair_recovers_format(self):
        self.check_parent_repair(True)

    def check_parent_repair(self,requested):
        self.mappings[1].update(edam_id='',confidence='unresolved')
        self.drafts()
        build(self.run,self.snap)
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        stages=[]
        def fake(stage,data,run_dir=None):
            stages.append(stage)
            if stage=='review':
                Inspector(run_dir,'review').read('cli.py',3,4)
                result=dict(decision='approve',comparison='Checked',findings=[],limitations=[])
                if data['correction_available']:
                    self.assertEqual(data['dependency_priorities'],[dict(data='C02',mapped_terms=1)])
                    self.assertEqual(data['blocked_formats'][0]['data'],'C02')
                    if requested:
                        result.update(decision='partial',remap_claims=['C02'])
                else:
                    self.assertNotIn('dependency_priorities',data)
            else:
                self.assertEqual(stage,'map')
                self.assertEqual([x['id'] for x in data['claims']],['C02'])
                result=dict(mappings=[dict(self.mappings[1],edam_id='data_2222',confidence='high')])
            return runner.stage_output(stage,json.dumps(result),data)
        with patch.object(runner,'stage',side_effect=fake):
            self.assertTrue(runner.review_only())
        self.assertEqual(stages,['review','map','review'])
        item=read(self.run/'biotools.json')[0]['function'][0]['input'][0]
        self.assertEqual(item['format'][0]['term'],'FASTA')

    def test_rank_parent_repairs_by_distinct_terms_per_slot(self):
        rows=[dict(needs_one_operation=['C01','C02'],candidates=[x]) for x in
              ['data_1111','format_1112','format_1112','format_1113']]
        rows.extend([dict(needs_data='C03',candidates=['format_3333']),
                     dict(needs_one_operation=['C01','C02'],needs_data='C04',candidates=['format_3334']),
                     dict(needs_one_operation=[],needs_data='C05',candidates=['format_3335'])])
        self.assertEqual(dependency_priorities(dict(unresolved=rows)),[
            dict(one_operation_from=['C01','C02'],mapped_terms=3),
            dict(one_operation_from=['C01','C02'],data='C04',mapped_terms=4),
            dict(data='C03',mapped_terms=1)])

    def test_missing_operation_evidence_requires_extraction(self):
        self.functions.append(dict(id='F02',mode='Export'))
        self.claims.extend(dict(c,id=f'C{i}',function='F02',evidence='E03')
                           for i,c in enumerate(self.claims.copy(),4))
        self.evidence.append(dict(self.evidence[0],id='E03',kind='documentation'))
        self.mappings.extend(dict(m,claim=f'C{i}') for i,m in enumerate(self.mappings.copy(),4))
        self.mappings[3].update(edam_id='',confidence='unresolved')
        self.drafts()
        build(self.run,self.snap)
        p=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual(dependency_priorities(p),[dict(extract_operation_for='F02',mapped_terms=2,already_present=2)])
        self.evidence[-1]['kind']='code'
        table(artifact(self.run,'evidence.tsv'),self.evidence,EVIDENCE)
        build(self.run,self.snap)
        p=read(artifact(self.run,'provenance.candidate.json'))
        self.assertEqual(dependency_priorities(p),[dict(one_operation_from=['C4'],mapped_terms=2,already_present=2)])

    def test_model_io_actions_require_read_for_evidence(self):
        from run import SOURCE_TOOL
        actions=SOURCE_TOOL['function']['parameters']['properties']['action']['enum']
        runner=Runner(self.run,self.snap,'https://example.org/v1','','m',None,'core')
        for stage,ledger in [('extract','extract'),('formats','extract'),('review','review'),
                             ('extract','correction')]:
            inspector=Inspector(self.run,ledger)
            for action in ('readers','writers','formats'):
                self.assertIn(action,actions)
                result=runner.call_tool('source',dict(action=action,language='python'),stage,inspector)
                self.assertEqual(result['hits'][0]['path'],'cli.py')
            self.assertFalse(inspector.state['ranges'])
            self.assertGreater(inspector.state['bytes'],0)
        with self.assertRaises(ValueError):
            runner.call_tool('source',dict(action='readers'),'map',None)

    def test_locate_prefers_nearby_hits_without_recording_evidence(self):
        inspector=Inspector(self.run)
        inspector.files=[dict(inspector.files[0],path=name) for name in ['noisy.py','parser.py']]
        def sample(repo,file):
            return ['open(path)']*30 if file['path']=='noisy.py' else ['open(path)','read_fasta(path)']
        with patch('source_inspect.lines',side_effect=sample):
            result=inspector.locate(['OPEN','read_fasta'],limit=1)
            self.assertEqual(result['hits'][0]['path'],'parser.py')
            self.assertEqual(result['hits'][0]['nearby_terms'],2)
            self.assertTrue(result['truncated'])
            self.assertEqual(inspector.locate(['open'],path='noisy')['files_examined'],1)
        self.assertFalse(inspector.state['ranges'])
        self.assertGreater(inspector.state['bytes'],0)
        with self.assertRaises(ValueError):inspector.locate(['open']*7)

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
    def test_extraction_checks_operation_and_directional_format_parent(self):
        draft=dict(functions=self.functions,claims=self.claims[1:]+[
            dict(self.claims[2],id='C04',role='output.format')],evidence=self.evidence)
        gaps=extraction_gaps(draft,{'cli.py':[[1,2]]})
        self.assertEqual(gaps['missing operation'],['F01'])
        self.assertEqual(gaps['check cited lines'],['E01'])
        self.assertEqual(gaps['format missing its data item'],['C04'])
        self.assertEqual(gaps['check output'],['F01'])
        self.assertNotIn('check input',gaps)

    def test_extraction_fills_missing_evidence_and_output_in_place(self):
        runner=Runner(self.run,self.snap,'unused','','m',None,'core')
        Inspector(self.run).read('cli.py',1,2)
        draft=dict(functions=self.functions,claims=self.claims,
                   evidence=[dict(self.evidence[0],kind='documentation',start=1,end=2),self.evidence[1]],
                   extraction=dict(profile='core',scope='CLI',limitations=[]))
        patch_rows=dict(evidence=[dict(self.evidence[0],id='E03',end=6)],
                        claims=[dict(id='C01',evidence='E03'),
                                dict(id='C04',function='F01',io='O01',role='output.data',
                                     description='Sequence alignment',evidence='E03')])
        request=dict(id='read1',type='function',function=dict(name='source',arguments=json.dumps(
            dict(action='read',path='cli.py',start=3,end=6))))
        replies=[dict(content=json.dumps(draft)),dict(content=None,tool_calls=[request]),
                 dict(content=json.dumps(patch_rows))]
        with patch('run.api_request',side_effect=[{'choices':[{'message':msg}]} for msg in replies]) as api:
            runner.extract()
        self.assertEqual(api.call_count,3)
        prompt=api.call_args_list[1].args[2]['messages'][-1]['content']
        self.assertIn('need implementation evidence',prompt)
        self.assertIn('check output',prompt)
        self.assertNotIn('tools',api.call_args.args[2])
        self.mappings.append(dict(self.mappings[1],claim='C04',edam_id='data_5555'))
        table(artifact(self.run,'mappings.tsv'),self.mappings,MAPPINGS)
        build(self.run,self.snap)
        candidate=read(artifact(self.run,'candidate.json'))[0]['function'][0]
        self.assertEqual(candidate['output'][0]['data']['term'],'Alignment')
        self.assertEqual(candidate['input'][0]['format'][0]['term'],'FASTA')
        provenance=read(artifact(self.run,'provenance.candidate.json'))
        self.assertFalse(provenance['rejected'])
        self.assertEqual(next(a['evidence_ids'] for a in provenance['annotations']
                              if a['claim_id']=='C01'),['E01','E03'])

    def test_retry_preserves_one_remaining_evidence_check(self):
        runner=Runner(self.run,self.snap,'unused','','m',None,'core')
        Inspector(self.run).read('cli.py',1,4)
        draft=dict(functions=self.functions,claims=self.claims,
                   evidence=[dict(self.evidence[0],kind='documentation'),self.evidence[1],
                             dict(self.evidence[0],id='E03')],excluded=[],
                   extraction=dict(profile='core',scope='CLI',limitations=[]))
        addition={'claims':[{'id':'C01','evidence':'E03'}]}
        replies=[{'choices':[{'message':{'content':answer}}]}
                 for answer in ['invalid',json.dumps(draft),json.dumps(addition)]]
        with patch.dict('run.CALLS',extract=2),patch('run.api_request',side_effect=replies) as api:
            result=runner.stage('extract',{})
        self.assertEqual(api.call_count,3)
        self.assertIn('single evidence string',api.call_args_list[1].args[2]['messages'][-1]['content'])
        self.assertEqual(result['claims'][0]['evidence'],'E01;E03')
        self.assertNotIn('tools',api.call_args.args[2])

    def test_optional_check_preserves_draft_on_unread_or_invalid_additions(self):
        runner=Runner(self.run,self.snap,'unused','','m',None,'core')
        Inspector(self.run).read('cli.py',1,4)
        draft=dict(functions=self.functions,claims=self.claims,evidence=self.evidence,excluded=[],
                   extraction=dict(profile='core',scope='CLI',limitations=[]))
        for reply in ['{}','invalid',json.dumps(dict(evidence=[dict(self.evidence[0],id='E03',end=6)])),
                      json.dumps(dict(claims=[dict(id='C01',evidence='E99')]))]:
            with self.subTest(reply=reply),patch('run.api_request',side_effect=[
                    {'choices':[{'message':{'content':answer}}]} for answer in (json.dumps(draft),reply)]) as api:
                self.assertEqual(runner.stage('extract',{}),draft)
                self.assertEqual(api.call_count,2)
        with patch('run.api_request',return_value={'choices':[{'message':{'content':json.dumps(draft)}}]}) as api:
            with self.assertRaisesRegex(ValueError,'cite only inspected lines'):
                runner.stage('extract',{'targeted_request':'check one output'})
            self.assertGreater(api.call_count,1)
            api.reset_mock()
            api.return_value={'choices':[{'message':{'content':json.dumps(dict(draft,claims=[],evidence=[],functions=[]))}}]}
            runner.stage('extract',{'targeted_request':'check one output'})
            api.assert_called_once()
            api.reset_mock()
            api.return_value={'choices':[{'message':{'content':json.dumps(draft)}}]}
            with patch.dict('run.CALLS',extract=2):
                self.assertEqual(runner.stage('extract',{}),draft)
            api.assert_called_once()

    def test_mock_api_isolated_stages(self):
        self.claims.append(dict(id='C04',function='F01',io='O01',role='output.data',
                                description='Sequence alignment',evidence='E01'))
        self.mappings.append(dict(self.mappings[1],claim='C04',edam_id='data_5555'))
        # A distinct second workflow must survive without another model stage.
        self.functions.append(dict(id='F02',mode='Refine alignment'))
        self.claims.extend([dict(self.claims[0],id='C05',function='F02',description='Refine alignment'),
                            dict(self.claims[3],id='C06',function='F02',role='input.data',io='I02'),
                            dict(self.claims[3],id='C07',function='F02',io='O02')])
        self.mappings.extend([dict(self.mappings[0],claim='C05',edam_id='operation_6666'),
                              dict(self.mappings[3],claim='C06'),dict(self.mappings[3],claim='C07')])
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
        self.assertEqual(len(read(self.run/'biotools.json')[0]['function']),2)
        self.assertEqual(len(captured),5);self.assertEqual(len(captured[2]),2);self.assertNotIn('return read_sequences',captured[2][1]['content']);self.assertEqual(len(captured[3]),2);self.assertTrue(artifact(self.run,'usage.jsonl').exists())

if __name__=='__main__':unittest.main()
