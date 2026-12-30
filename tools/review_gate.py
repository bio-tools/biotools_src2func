"""Publish only a validated candidate with a matching independent review."""
import argparse
from pathlib import Path
from common import read,write,digest,now,need
from run_files import artifact
from build import check_schema,evidence_url
from compare_report import write_run_report
from annotation_status import accepted_status


def registry_only(comparison):
    return [term for term in comparison.get('registry_evidence', [])
            if not term['status'].startswith('kept')]


def range_covered(ranges,path,start,end):
    return 1<=start<=end and all(
        any(a<=line<=b for a,b in ranges.get(path,[])) for line in range(start,end+1)
    )


def registry_range_covered(ranges,citation):
    path,start,end=(citation[key] for key in ('path','start','end'))
    return end-start<150 and range_covered(ranges,path,start,end)


def mark_unverified_registry_checks(checks,ranges):
    """Keep well-formed checks whose complete cited evidence was seen."""
    for check in checks:
        citations=check['ranges']
        if (check['status']!='not_checked' and not citations) or any(
            not registry_range_covered(ranges,citation) for citation in citations
        ):
            check.update(status='not_checked',ranges=[],
                         reason='The review did not read all the source lines needed to verify this term.')


def validate_registry_checks(checks,terms,ranges):
    expected={term['uri'] for term in terms}
    seen=set()
    for check in checks:
        uri=check['uri']
        need(uri in expected,f'registry check has unexpected URI: {uri}')
        need(uri not in seen,f'duplicate registry check: {uri}')
        seen.add(uri)
        need(check['status']=='not_checked' or bool(check['ranges']),
             f'registry check for {uri} requires cited review source ranges')
        for citation in check['ranges']:
            path,start,end=(citation[key] for key in ('path','start','end'))
            need(registry_range_covered(ranges,citation),
                 f'registry check for {uri} cites unread or invalid range {path}:{start}-{end}')
    need(expected==seen,'missing registry checks: '+', '.join(sorted(expected-seen)))


def publish(run,review=None,*,render_report=True):
    run=Path(run)
    review_path=artifact(run,'review.json')
    pending_review=review is not None
    if review is None:
        review=read(review_path)
    p=read(artifact(run,'provenance.candidate.json'))
    check_schema(review,'review.schema.json')
    need(p['validation']['status']=='pass','candidate validation failed')
    h=digest(artifact(run,'candidate.json'));need(h==p['validation']['candidate_sha256']==review['candidate_sha256'],'review refers to a different candidate')
    need(digest(artifact(run,'provenance.candidate.json'))==review['provenance_sha256'],'review refers to different provenance')
    for name,expected in p['validation']['inputs'].items():need(digest(artifact(run,name))==expected,'input changed after validation: '+name)
    ledger_path=artifact(run,'inspection-review.json')
    ledger=read(ledger_path) if ledger_path.exists() else {'ranges':{},'bytes':0,'calls':0,'budget_exhausted':False}
    comparison=p['existing_annotation_comparison']
    terms=registry_only(comparison)
    checks=review.get('registry_checks',[])
    if 'registry_checks' in review or any(term['status']=='pending' for term in terms):
        validate_registry_checks(checks,terms,ledger['ranges'])
    evidence={e['id']:e for e in p['evidence']}
    covered=[]
    for eid,e in evidence.items():
        if range_covered(ledger['ranges'],e['path'],e['line_start'],e['line_end']):covered.append(eid)
    op_evidence={eid for a in p['annotations'] if '/operation/' in a['pointer'] for eid in a['evidence_ids'] if evidence[eid]['kind'] in ('code','workflow','test')}
    # Older reviewers sometimes classified a registry-only error as invalid_annotation.
    # Require explicit scope and actual checked registry differences, never infer from prose.
    registry_findings=[]
    candidate_findings=[]
    for finding in review['findings']:
        registry_scope = bool(checks) and finding['pointer'] == 'registry_only'
        kind = finding.get('kind')
        if kind == 'registry_issue':
            need(registry_scope, 'registry_issue requires registry_only pointer and registry checks')
        if registry_scope and kind in ('registry_issue', 'invalid_annotation', 'other'):
            registry_findings.append(finding)
        else:
            candidate_findings.append(finding)
    comparison['registry_findings']=registry_findings
    coverage=[f['comment'] for f in candidate_findings if f.get('kind')=='coverage']
    blocking=any(
        f.get('kind')=='invalid_annotation' or
        (f['severity']=='major' and f.get('kind')!='coverage')
        for f in candidate_findings
    )
    accepted=review['decision']!='reject' and not blocking
    if accepted:
        need(bool(op_evidence.intersection(covered)), 'review must inspect at least one full cited operation evidence range using the review reader')
    if pending_review:
        write(review_path,review)
    checks_by_uri={check['uri']:check for check in checks}
    for term in terms:
        if term['uri'] in checks_by_uri:
            check=checks_by_uri[term['uri']]
            term.update(status=check['status'],reason=check['reason'],ranges=[
                {**citation,'url':evidence_url(p['source'],citation['path'],citation['start'],citation['end'])}
                for citation in check['ranges']
            ])
    if any(check['status']=='not_checked' for check in checks):
        p['limitations'].append('Some registry-only terms could not be checked against the pinned source')
    p['semantic_review']=review;p['semantic_review']['human_review']='pending';p['semantic_review']['evidence_ranges_reviewed']=sorted(covered);p['semantic_review']['review_inspection']={k:v for k,v in ledger.items() if k!='ranges'};p['existing_annotation_comparison']['review']=review['comparison']
    if ledger['budget_exhausted']:
        p['limitations'].append('Review inspection budget exhausted')
    if not accepted:
        artifact(run,'biotools.json').unlink(missing_ok=True)
        p['status']='failed'
        p['failure_kind']='review_failed'
        p['status_reason']=next((f['comment'] for f in candidate_findings
                                 if f.get('kind')=='invalid_annotation' or
                                 (f['severity']=='major' and f.get('kind')!='coverage')),
                                'The reviewer rejected the candidate.')
    else:
        p['limitations']=list(dict.fromkeys([*p['limitations'],*review['limitations'],*coverage]))
        p['status'],p['status_reason']=accepted_status(p,review)
        write(artifact(run,'biotools.json'),read(artifact(run,'candidate.json')))
        p['validation']['output_sha256']=digest(artifact(run,'biotools.json'))
    write(artifact(run,'provenance.json'),p)
    if render_report:
        write_run_report(run)
    return accepted


def blocked(run,reason):
    run=Path(run);meta=read(artifact(run,'run.json'));artifact(run,'biotools.json').unlink(missing_ok=True)
    write(artifact(run,'provenance.json'),{'provenance_version':'2.0.0','run':meta,'status':'failed','failure_kind':'blocked','status_reason':reason,'blockers':[reason],'validation':None})


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run',required=True);p.add_argument('--blocked');a=p.parse_args()
    if a.blocked:blocked(a.run,a.blocked)
    else:raise SystemExit(0 if publish(a.run) else 2)
