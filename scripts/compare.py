#!/usr/bin/env python3
"""Generate a self-contained HTML report comparing one curation run against the
registry record: functions and EDAM terms side by side, atom-level diff
(retained/added/dropped) with evidence links, plus a browsable evidence table.

Usage:
    python scripts/compare.py results/TOOL_ID/run-NNN [--out PATH] [--open]

Works for both skill generations: v2 runs (biotools.json/candidate.json,
provenance.candidate.json) and v1 runs (biotools.json/functions.draft.json,
provenance.json). Standard library only; no network access needed.
"""
import argparse
import html
import json
import sys
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from run_files import artifact

ROLES = ('operation', 'data', 'format')


def load_first(run, names):
    for name in names:
        p = artifact(run, name)
        if p.is_file():
            return json.loads(p.read_text(encoding='utf-8')), name
    return None, None


def tool_functions(doc):
    """Function list from a registry entry or a published/draft payload."""
    if doc is None:
        return []
    if isinstance(doc, list):
        doc = doc[0] if doc else {}
    return doc.get('function', []) or []


def iter_atoms(fns):
    """Yield (role, uri, term, function_index) for every annotated atom."""
    for i, fn in enumerate(fns):
        for o in fn.get('operation', []):
            yield 'operation', o.get('uri'), o.get('term'), i
        for direction in ('input', 'output'):
            for item in fn.get(direction, []):
                d = item.get('data', {})
                yield 'data', d.get('uri'), d.get('term'), i
                for f in item.get('format', []):
                    yield 'format', f.get('uri'), f.get('term'), i


def _fmt_list(item):
    return [f.get('term') or '?' for f in item.get('format', [])]


def _io_box(item, classify):
    """One input/output unit: data term + its file formats, diff-colored."""
    d = item.get('data', {})
    cls = classify(d.get('uri'))
    fmts = _fmt_list(item)
    fmt_html = ('<div class="fmts">' +
                ' '.join(f'<span class="fmt {classify(f.get("uri"))}">{html.escape(str(f.get("term") or "?"))}</span>'
                         for f in item.get('format', [])) + '</div>') if fmts else ''
    return (f'<div class="io {cls}" title="{html.escape(d.get("uri") or "")}">'
            f'<div class="dt">{html.escape(str(d.get("term") or d.get("uri") or "?"))}</div>'
            f'{fmt_html}</div>')


def function_flow(fn, classify):
    """Render one function as: input data + formats -> operation(s) -> output data + formats."""
    ops = fn.get('operation', [])
    op_cls = classify(ops[0].get('uri')) if ops else ''
    op_html = ' + '.join(html.escape(str(o.get('term') or '?')) for o in ops) or '(no operation)'
    op_title = html.escape(' ; '.join(str(o.get('uri') or '') for o in ops))
    parts = ['<div class="flow">']

    def group(items, label):
        if not items:
            return ''
        boxes = ''.join(_io_box(it, classify) for it in items)
        return (f'<div class="iogroup"><div class="grouplabel">{label}</div>'
                f'<div class="ioboxes">{boxes}</div></div>')

    parts.append(group(fn.get('input', []), 'input'))
    parts.append('<div class="flowarrow">&rarr;</div>')
    parts.append(f'<div class="op {op_cls}" title="{op_title}">{op_html}</div>')
    parts.append('<div class="flowarrow">&rarr;</div>')
    parts.append(group(fn.get('output', []), 'output'))
    parts.append('</div>')
    return ''.join(parts)



def build_report(run):
    run = Path(run)
    entry, _ = load_first(run, ['entry.json'])
    candidate, cand_name = load_first(run, ['biotools.json', 'candidate.json', 'functions.draft.json'])
    prov, prov_name = load_first(run, ['provenance.json', 'provenance.candidate.json', 'provenance.draft.json'])
    if entry is None:
        raise SystemExit(f'{run}: no entry.json (not a run directory?)')
    if candidate is None:
        raise SystemExit(f'{run}: no biotools.json/candidate.json/functions.draft.json to compare')
    # A blocked/failed run writes a stub provenance.json with no evidence; if the
    # richer draft/candidate provenance exists, prefer it.
    candidate_provenance = artifact(run, 'provenance.candidate.json')
    if prov_name == 'provenance.json' and candidate_provenance.is_file():
        cand_prov = json.loads(candidate_provenance.read_text(encoding='utf-8'))
        if len(cand_prov.get('evidence', [])) > len(prov.get('evidence', [])):
            prov, prov_name = cand_prov, 'provenance.candidate.json'

    reg_fns, new_fns = tool_functions(entry), tool_functions(candidate)
    reg_atoms = {uri: (role, term) for role, uri, term, _ in iter_atoms(reg_fns)}
    new_atoms = {uri: (role, term) for role, uri, term, _ in iter_atoms(new_fns)}
    retained = set(reg_atoms) & set(new_atoms)
    added = set(new_atoms) - set(reg_atoms)
    dropped = set(reg_atoms) - set(new_atoms)

    def classify(uri):
        if uri in retained: return 'keep'
        if uri in added: return 'add'
        if uri in dropped: return 'drop'
        return ''

    # provenance joins (evidence, per-atom annotations, parameters, review buckets)
    evidence, annotations, parameters = {}, [], []
    unresolved, rejected, excluded = [], [], []
    registry_evidence = {}
    if prov:
        evidence = {e.get('id'): e for e in prov.get('evidence', [])}
        annotations = prov.get('annotations', [])
        parameters = prov.get('parameters', [])
        unresolved = prov.get('unresolved', [])
        rejected = prov.get('rejected', [])
        excluded = prov.get('excluded', [])
        registry_evidence = {row['uri']: row for row in
                             prov.get('existing_annotation_comparison', {}).get('registry_evidence', [])}
    by_uri = {}
    for a in annotations:
        by_uri.setdefault(a.get('uri'), []).append(a)

    def evidence_chips(evidence_ids):
        out = []
        for eid in evidence_ids or []:
            e = evidence.get(eid)
            if e:
                out.append(f'<a class="ev" href="#{eid}" title="{html.escape(str(e.get("summary", ""))[:160])}">{eid}</a>')
            else:
                out.append(f'<span class="ev missing">{eid}</span>')
        return ' '.join(out)

    # atom diff table rows
    rows = []
    for uri in sorted(retained | added | dropped, key=lambda u: (u.rsplit('/', 1)[-1])):
        role, term = reg_atoms.get(uri) or new_atoms.get(uri)
        where = ('reg+new' if uri in retained else 'new only' if uri in added else 'reg only')
        anns = by_uri.get(uri, [])
        conf = '/'.join(sorted({a.get('confidence', '?') for a in anns})) or '-'
        rationale = '<br>'.join(html.escape(a.get('rationale', '')) for a in anns if a.get('rationale'))
        ev = evidence_chips(anns[0].get('evidence_ids') if anns else [])
        if uri in dropped:
            check = registry_evidence.get(uri, {})
            status = {'supported': 'Source evidence found', 'not_found': 'No evidence found in inspected source'}
            rationale = '<b>' + status.get(check.get('status'), 'Not checked') + '</b>'
            if check.get('reason'):
                rationale += '<br>' + html.escape(check['reason'])
            ev = ' '.join(
                f'<a class="ev" href="{html.escape(r["url"])}">'
                f'{html.escape(r["path"])}:{r["start"]}-{r["end"]}</a>'
                for r in check.get('ranges', []) if r.get('url')
            )
        rows.append(f'<tr><td>{role}</td><td>{html.escape(term or uri)}</td>'
                    f'<td class="mono">{html.escape(uri.rsplit("/", 1)[-1])}</td>'
                    f'<td class="{classify(uri)}">{where}</td><td>{conf}</td>'
                    f'<td class="rat">{rationale}</td><td>{ev}</td></tr>')

    # evidence table rows
    ev_rows = []
    for eid in sorted(evidence):
        e = evidence[eid]
        url = e.get('url') or ''
        loc = f'{e.get("path", "?")}:{e.get("line_start", "?")}-{e.get("line_end", "?")}'
        link = f'<a href="{html.escape(url)}">{html.escape(loc)}</a>' if url else html.escape(loc)
        ev_rows.append(f'<tr id="{eid}"><td class="mono">{eid}</td><td>{e.get("kind", "")}</td>'
                       f'<td class="mono">{link}</td><td>{html.escape(str(e.get("summary", "")))}</td></tr>')

    def bucket(title, items, fields):
        if not items: return ''
        lis = []
        for it in items:
            if not isinstance(it, dict): continue
            desc = html.escape(str(it.get('description', it.get('reason', ''))))[:220]
            reason = html.escape(str(it.get('reason', '')))[:220]
            lis.append(f'<li><b>{html.escape(str(it.get("claim_id", it.get("id", ""))))}</b> {desc}'
                       + (f' <i>({reason})</i>' if reason and reason != desc else '') + '</li>')
        return f'<h2>{title} ({len(items)})</h2><ul class="bucket">{"".join(lis)}</ul>'

    param_rows = ''.join(
        f'<tr><td class="mono">{p.get("id")}</td><td>{html.escape(str(p.get("name", "")))}</td>'
        f'<td class="mono">{html.escape(", ".join(p.get("functions", [])))}</td>'
        f'<td>{html.escape(str(p.get("type", "")))}</td><td class="mono">{html.escape(json.dumps(p.get("default")))}</td>'
        f'<td>{html.escape(str(p.get("default_source", "")))}</td>'
        f'<td>{evidence_chips(p.get("evidence_ids"))}</td></tr>'
        for p in parameters)
    if parameters:
        parameter_section = (f'<h2 id="parameters">Parameters ({len(parameters)})</h2>'
                             '<table><tr><th>id</th><th>name</th><th>functions</th><th>type</th>'
                             '<th>default</th><th>default source</th><th>evidence</th></tr>'
                             f'{param_rows}</table>')
    else:
        parameter_status = (prov or {}).get('parameter_status')
        parameter_note = {
            'provided': 'The parameter stage found no parameters to report.',
            'not_requested': 'Parameters were not collected. Use the parameters profile to collect them.',
        }.get(parameter_status, 'Parameter results are unavailable for this run.')
        parameter_section = f'<h2 id="parameters">Parameters</h2><p>{parameter_note}</p>'

    src = (prov or {}).get('source', {})
    repo = src.get('url', '')
    rev = (src.get('revision') or '')[:12]
    status = (prov or {}).get('status', 'unknown (no provenance)')
    header_meta = (prov or {}).get('run', {})
    models = f'{header_meta.get("model", "?")} / review: {header_meta.get("review_model", "?")}' if header_meta else ''

    css = ('body{font-family:sans-serif;margin:2rem;color:#202124}h1{font-size:1.3rem}h2{font-size:1.05rem;margin-top:2rem}'
           '.stats span{padding:.15rem .6rem;border-radius:4px;margin-right:.5rem;font-size:.9rem}'
           '.keep{background:#e8eaed}.add{background:#e6f4ea}.drop{background:#fce8e6}'
           '.cols{display:flex;gap:1.5rem}.col{flex:1;min-width:0}.col h3{margin:.2rem 0}'
           '.flow{display:flex;align-items:center;gap:.4rem;border:1px solid #dadce0;border-radius:8px;'
           'padding:.5rem .6rem;margin:.45rem 0;flex-wrap:wrap}'
           '.iogroup{display:flex;flex-direction:column;gap:.25rem}'
           '.grouplabel{font-size:.7rem;color:#5f6368;text-transform:uppercase;letter-spacing:.05em}'
           '.ioboxes{display:flex;flex-direction:column;gap:.25rem}'
           '.io{border-radius:6px;padding:.3rem .5rem;min-width:8rem;max-width:15rem;border:1px solid #bdc1c6}'
           '.dt{font-weight:600;font-size:.9rem}'
           '.fmts{margin-top:.2rem;display:flex;flex-wrap:wrap;gap:.2rem}'
           '.fmt{border:1px solid #bdc1c6;border-radius:10px;padding:0 .4rem;font-size:.75rem;font-family:monospace}'
           '.op{border:2px solid #202124;border-radius:14px;padding:.4rem .8rem;font-weight:700;font-size:.95rem;'
           'text-align:center;max-width:16rem}'
           '.flowarrow{font-size:1.4rem;color:#5f6368;padding:0 .1rem}'
           '.legend{color:#5f6368;font-size:.85rem}'
           'table{border-collapse:collapse;width:100%;font-size:.85rem;margin-top:.4rem}'
           'th,td{border:1px solid #dadce0;padding:.25rem .45rem;text-align:left;vertical-align:top}'
           'th{background:#f8f9fa}.mono{font-family:monospace;font-size:.8rem}.rat{max-width:26rem}'
           '.ev{display:inline-block;background:#e8f0fe;color:#174ea6;border-radius:3px;padding:0 .3rem;margin:1px;font-family:monospace;font-size:.75rem;text-decoration:none}'
           '.ev.missing{background:#fce8e6;color:#c5221f}.bucket li{margin:.3rem 0;font-size:.9rem}'
           '.meta{color:#5f6368;font-size:.85rem}')
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')

    return f'''<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(run.parts[-2])} comparison</title><style>{css}</style></head><body>
<h1>{html.escape(entry.get('name', run.parts[-2]))} <span class="mono">({html.escape(entry.get('biotoolsID', ''))})</span></h1>
<div class="meta">Run <span class="mono">{html.escape(str(run))}</span> &middot; status: <b>{html.escape(str(status))}</b> &middot;
source: <a href="{html.escape(repo)}">{html.escape(repo)}</a> @ <span class="mono">{html.escape(rev)}</span>
{('&middot; models: ' + html.escape(models)) if models else ''}<br>
Registry functions: {len(reg_fns)} &rarr; curated: {len(new_fns)} &middot; compared from <span class="mono">{html.escape(cand_name or '')}</span>
{('+' + html.escape(prov_name)) if prov_name else ''} &middot; generated {now}</div>
<div class="stats" style="margin:1rem 0">
<span class="keep">retained {len(retained)}</span><span class="add">added {len(added)}</span><span class="drop">registry only {len(dropped)}</span>
</div>
<div class="cols">
<div class="col"><h3>Registry annotation</h3>{''.join(function_flow(f, classify) for f in reg_fns) or '<p>(none)</p>'}</div>
<div class="col"><h3>Curated annotation</h3>{''.join(function_flow(f, classify) for f in new_fns) or '<p>(none)</p>'}</div>
</div>
<p class="legend">&#9632; retained &nbsp; &#9632; added &nbsp; &#9632; registry only</p>
<h2>EDAM term diff</h2>
<table><tr><th>role</th><th>term</th><th>EDAM ID</th><th>present</th><th>confidence</th><th>rationale</th><th>evidence</th></tr>{''.join(rows)}</table>
<h2>Evidence ({len(evidence)})</h2>
<table><tr><th>id</th><th>kind</th><th>location (linked to pinned lines)</th><th>summary</th></tr>{''.join(ev_rows)}</table>
{parameter_section}
{bucket('Unresolved claims', unresolved, ())}
{bucket('Rejected claims (documented, not emitted)', rejected, ())}
{bucket('Excluded scope', excluded, ())}
</body></html>'''


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('run', help='run directory, e.g. results/TOOL_ID/run-001')
    ap.add_argument('--out', help='output HTML path (default: <run>/comparison.html)')
    ap.add_argument('--open', action='store_true', help='open the report in a browser')
    args = ap.parse_args()

    report = build_report(Path(args.run))
    out = Path(args.out) if args.out else Path(args.run) / 'comparison.html'
    out.write_text(report, encoding='utf-8')
    print(f'wrote {out} ({len(report)//1024} KiB)')
    if args.open:
        webbrowser.open(out.resolve().as_uri())


if __name__ == '__main__':
    main()
