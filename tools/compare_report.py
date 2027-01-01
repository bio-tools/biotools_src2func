"""Render the registry and curated term comparison as self-contained HTML."""
import html
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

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
        for o in fn.get('operation') or []:
            yield 'operation', o.get('uri'), o.get('term'), i
        for direction in ('input', 'output'):
            for item in fn.get(direction) or []:
                d = item.get('data') or {}
                yield 'data', d.get('uri'), d.get('term'), i
                for f in item.get('format') or []:
                    yield 'format', f.get('uri'), f.get('term'), i


def term_html(atom, classify):
    uri = atom.get('uri') or ''
    label = html.escape(str(atom.get('term') or uri or 'Unknown term'))
    ident = html.escape(uri.rsplit('/', 1)[-1])
    if uri.startswith(('http://edamontology.org/', 'https://edamontology.org/')):
        label = f'<a href="{html.escape(uri)}">{label}</a>'
    return f'<span class="term {classify(uri)}">{label} <small>{ident}</small></span>'


def function_flow(fn, classify, number=1):
    """Preserve the order and grouping of every EDAM annotation in the payload."""
    def io(direction):
        units = []
        for item in fn.get(direction) or []:
            data = term_html(item.get('data') or {}, classify)
            formats = ', '.join(term_html(f, classify) for f in item.get('format') or [])
            units.append(f'<div>{data}' + (f'<div class="formats">{formats}</div>' if formats else '') + '</div>')
        return ''.join(units) or '<span class="muted">None annotated</span>'

    operations = ''.join(f'<div>{term_html(op, classify)}</div>' for op in fn.get('operation') or [])
    note = html.escape(str(fn.get('note') or ''))
    return (f'<article><header><small>F{number:02}</small><div>{operations or "No operation annotated"}</div></header>'
            f'<dl><dt>Input</dt><dd>{io("input")}</dd><dt>Output</dt><dd>{io("output")}</dd></dl>'
            + (f'<p>{note}</p>' if note else '') + '</article>')


def function_comparison(reg_fns, new_fns, classify, title='Curated'):
    def column(label, functions):
        body = ''.join(function_flow(f, classify, i) for i, f in enumerate(functions, 1))
        return f'<section><h2>{label} ({len(functions)})</h2>{body or "<p>No functions annotated</p>"}</section>'
    return '<div class="cols">' + column('bio.tools', reg_fns) + column(title, new_fns) + '</div>'


def study_profile(profile, reference, classify):
    """Display the study's tool-level lists without inferring function groups."""
    seen = set()
    parts = []
    for field in ('operation', 'input data', 'input format', 'output data', 'output format'):
        items = []
        for phrase in profile['record'][field]:
            keys = profile['links'].get(field, {}).get(phrase, [])
            seen.update(keys)
            links = ' '.join(term_html({'uri':'http://edamontology.org/'+key, 'term':reference[key]},
                                       classify) for key in keys)
            items.append(f'<div>{html.escape(phrase)}' + (f' · {links}' if links else '') + '</div>')
        parts.append(f'<article><b>{field.capitalize()}</b>{"".join(items) or "—"}</article>')
    remaining = sorted(reference.keys() - seen)
    if remaining:
        parts.append('<article><b>Other validated terms without an exact text and role match</b>')
        for key in remaining:
            atom = {'uri':'http://edamontology.org/'+key, 'term':reference[key]}
            parts.append(f'<div>{term_html(atom, classify)}</div>')
        parts.append('</article>')
    return ('<section><h2>Study ground truth</h2>'
            '<p class="muted">The study gives tool-level lists. EDAM IDs appear where the validated '
            'annotation text and role match. Plain text provides context and does not add to the score.</p>'
            + ''.join(parts) + '</section>')


GAP_LABELS = {'ontology_gap':'Possible ontology gap', 'mapping_gap':'Mapping gap',
              'dependency_gap':'Missing dependency', 'out_of_scope':'Outside scope'}


def gap_report(items):
    if not items:
        return ''
    def category(row):
        if any(k.startswith('needs_') for k in row):
            return 'dependency_gap'
        return row.get('category','mapping_gap')

    sections = []
    for key,label in GAP_LABELS.items():
        group = [r for r in items if category(r)==key]
        if not group:
            continue
        lines = []
        for r in group:
            parents = list(r.get('needs_one_operation', []))
            if r.get('needs_data'):
                parents.append(r['needs_data'])
            reason = r['reason']
            if parents:
                reason += ' · Requires ' + ', '.join(parents)
            elif 'needs_data' in r:
                reason += ' · Missing data item in the same group'
            lines.append(f'<li><b>{html.escape(r["claim_id"])}</b> {html.escape(r["description"])}'
                         f'<br><span class="muted">{html.escape(reason)}</span></li>')
        sections.append(f'<details><summary>{label} ({len(group)})</summary><ul>{"".join(lines)}</ul></details>')
    return f'<h2>Unresolved claims ({len(items)})</h2>' + ''.join(sections)


def benchmark_comparison(reference, functions, profile=None):
    """Compare flat study IDs while preserving all curated I/O groups."""
    annotated = {uri.rsplit('/', 1)[-1]: label for _, uri, label, _ in iter_atoms(functions) if uri}
    shared = reference.keys() & annotated.keys()
    missing = reference.keys() - annotated.keys()
    extra = annotated.keys() - reference.keys()
    labels = {**annotated, **reference}

    def classify(uri):
        key = (uri or '').rsplit('/', 1)[-1]
        return 'keep' if key in shared else 'drop' if key in missing else 'add'

    def cell(keys, branch):
        atoms = [dict(uri='http://edamontology.org/'+key, term=labels[key])
                 for key in sorted(keys) if key.startswith(branch+'_')]
        return ''.join(f'<div>{term_html(atom, classify)}</div>' for atom in atoms) or '—'

    rows = ''.join(f'<tr><th>{name}</th>' +
                   ''.join(f'<td>{cell(keys, branch)}</td>' for keys in (shared, missing, extra)) + '</tr>'
                   for branch, name in zip(ROLES, ('Operations', 'Data types', 'Formats')))
    flows = ''.join(function_flow(fn, classify, i) for i, fn in enumerate(functions, 1))
    diff = (f'<div style="overflow:auto"><table><tr><th>EDAM</th><th>Matched ({len(shared)})</th>'
            f'<th class="drop">Ground truth only ({len(missing)})</th>'
            f'<th class="add">Annotation only ({len(extra)})</th></tr>{rows}</table></div>')
    left = study_profile(profile, reference, classify) if profile else ''
    return (diff + '<div class="cols">' + left +
            f'<section><h2>Annotated functions ({len(functions)})</h2>'
            '<p class="muted">Each format appears beneath its data item. Green marks additional terms. '
            'The study does not assign individual inputs and outputs to operations.</p>'
            + flows + '</section></div>')


def partial_reason(prov, reason=None):
    if not prov or prov.get('status') not in ('partial','complete_with_limitations'):
        return ''
    gaps = list(dict.fromkeys(prov.get('limitations', [])))
    reasons = [reason or next(iter(gaps), '')]
    for key in ('unresolved', 'rejected'):
        count = len(prov.get(key, []))
        if count:
            reasons.append(f'{count} {key} claim' + ('s' if count > 1 else ''))
    return ' · '.join(html.escape(r) for r in reasons if r) or 'The reviewer reported limited coverage.'


STYLE = """
body{margin:2rem auto;max-width:1320px;padding:0 3%;font:15px/1.5 system-ui,sans-serif;color:#193347}
h1{font-size:1.55rem;margin:0}h2{font-size:1.05rem;margin:.9rem 0 .45rem}
a{color:#096663}small,.muted,.meta,dt{font-size:.83em;color:#536673}
.cols{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2rem}
article{border-top:1px solid #ccd7de;padding:.8rem 0;overflow-wrap:anywhere;break-inside:avoid}
header{display:flex;align-items:baseline;gap:.7rem;font-weight:650;font-size:1.04rem}
dl{display:grid;grid-template-columns:4rem 1fr;gap:.5rem;margin:.6rem 0 0}
dd{margin:0}dd>div+div{margin-top:.4rem}.formats{margin-left:1rem;font-size:.92em}
.term a{color:inherit;text-decoration:none}.term a:hover{text-decoration:underline}
.term small{white-space:nowrap;font-weight:400}.term{padding:0 .12em}
.add{color:#066448;background:#e4f6ed}.drop{color:#8b4219;background:#fff0df}
.keep{color:#193347}.legend{margin:1rem 0}.legend span{padding:.15em .4em}
details{border-top:1px solid #ccd7de;padding:.65rem 0;overflow:auto}
summary{font-weight:600;cursor:pointer}table{width:100%;border-collapse:collapse;font-size:.9rem}
td,th{padding:.45rem;text-align:left;vertical-align:top;border-bottom:1px solid #dee5e9}
th,:target{background:#edf5fa}.mono,.ev{font: .85rem monospace}.ev{display:inline-block;margin:.15rem}
@media(max-width:850px){.cols{grid-template-columns:1fr;gap:0}body{margin:1rem auto}}
"""


def scientific_inventory(run):
    context, _ = load_first(run, ['scientific-context.json'])
    if not context:
        return ''
    goals = context['goals']
    rows = []
    for goal in goals:
        values = [goal['goal'], goal['inputs'], goal['outputs'],
                  ', '.join(goal['queries']), ', '.join(goal['sources'])]
        rows.append('<tr>'+''.join('<td>'+html.escape(v)+'</td>' for v in values)+'</tr>')
    sources = []
    for doc in context['sources']:
        details = [doc['id'],doc['origin'],doc.get('path'),doc.get('title')]
        details.extend(k.upper()+' '+v for k,v in doc.get('identifiers',{}).items())
        sources.append(' · '.join(v for v in details if v))
    return (f'<details><summary>Scientific context · {len(goals)} proposed goals</summary>'
            '<p>These are search leads. See the evidence table for verified claims.</p>'
            '<table><tr><th>Goal</th><th>Inputs</th><th>Outputs</th><th>Searches</th><th>Sources</th></tr>'
            + ''.join(rows) + '</table><ul>' +
            ''.join('<li>'+html.escape(x)+'</li>' for x in sources+context['notes']) + '</ul></details>')


def registry_review(provenance):
    """Show concerns about the existing entry independently of candidate coverage."""
    comparison = (provenance or {}).get('existing_annotation_comparison', {})
    findings = comparison.get('registry_findings', [])
    checks = [r for r in comparison.get('registry_evidence', [])
              if r.get('status') in ('not_found', 'not_checked')]
    if not findings and not checks:
        return ''
    notes = ''.join(f'<li><b>{html.escape(f["severity"].capitalize())}</b> '
                    f'{html.escape(f["comment"])}</li>' for f in findings)
    rows = []
    for check in checks:
        status = 'Not checked' if check['status']=='not_checked' else 'No support found in inspected code'
        links = ' '.join(
            f'<a class="ev" href="{html.escape(r["url"])}">'
            f'{html.escape(r["path"])}:{r["start"]}-{r["end"]}</a>'
            for r in check.get('ranges', []) if r.get('url'))
        rows.append(f'<tr><td>{term_html(check, lambda _: "")}</td><td>{status}</td>'
                    f'<td>{html.escape(check.get("reason", ""))}</td><td>{links or "—"}</td></tr>')
    table = ('<table><tr><th>Existing term</th><th>Check</th><th>Reason</th>'
             '<th>Source lines</th></tr>' + ''.join(rows) + '</table>') if rows else ''
    return ('<details id="registry-review"' + (' open' if findings else '') +
            '><summary>Existing bio.tools annotations · curator review</summary>'
            '<p>These observations concern the original entry. Missing evidence alone '
            'does not establish that a term is incorrect.</p>'
            + ('<ul>' + notes + '</ul>' if notes else '') + table + '</details>')


def build_report(run, *, reference=None, reason=None, profile=None):
    run = Path(run)
    entry, _ = load_first(run, ['entry.json'])
    candidate, cand_name = load_first(run, ['biotools.json', 'candidate.json', 'functions.draft.json'])
    prov, prov_name = load_first(run, ['provenance.json', 'provenance.candidate.json', 'provenance.draft.json'])
    if not entry:
        raise ValueError(f'{run}: no entry.json (not a run directory?)')
    if candidate is None:
        raise ValueError(f'{run}: no biotools.json/candidate.json/functions.draft.json to compare')
    # A blocked/failed run writes a stub provenance.json with no evidence; if the
    # richer draft/candidate provenance exists, prefer it.
    status = (prov or {}).get("status", "draft")
    candidate_provenance = artifact(run, 'provenance.candidate.json')
    if prov_name == 'provenance.json' and candidate_provenance.is_file():
        cand_prov = json.loads(candidate_provenance.read_text(encoding='utf-8'))
        if len(cand_prov.get('evidence', [])) > len(prov.get('evidence', [])):
            prov, prov_name = cand_prov, 'provenance.candidate.json'

    if isinstance(entry, list):
        entry = entry[0]
    reg_fns, new_fns = tool_functions(entry), tool_functions(candidate)
    reg_atoms = {uri: (role, term) for role, uri, term, _ in iter_atoms(reg_fns) if uri}
    if reference is not None:
        reg_atoms = {'http://edamontology.org/'+key: (key.split('_')[0], label)
                     for key, label in reference.items()}
    new_atoms = {uri: (role, term) for role, uri, term, _ in iter_atoms(new_fns) if uri}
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
        if profile:
            for item in prov.get('unresolved', []):
                item['category'] = profile['categories'][item['claim_id']]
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
        where = ('Shared' if uri in retained else 'Annotation only' if uri in added
                 else 'Ground truth only' if reference is not None else 'bio.tools only')
        anns = by_uri.get(uri, [])
        conf = '/'.join(sorted({a.get('confidence', '?') for a in anns})) or '-'
        rationale = '<br>'.join(html.escape(a.get('rationale', '')) for a in anns if a.get('rationale'))
        ev = evidence_chips(dict.fromkeys(eid for a in anns for eid in a.get('evidence_ids', [])))
        if uri in dropped and reference is not None:
            rationale = 'Absent from the annotation'
        elif uri in dropped:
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

    def bucket(title, items):
        if not items: return ''
        lis = []
        for it in items:
            if not isinstance(it, dict): continue
            desc = html.escape(str(it.get('description', it.get('reason', ''))))[:220]
            reason = html.escape(str(it.get('reason', '')))[:220]
            lis.append(f'<li><b>{html.escape(str(it.get("claim_id", it.get("id", ""))))}</b> {desc}'
                       + (f' <i>({reason})</i>' if reason and reason != desc else '') + '</li>')
        return f'<details><summary>{title} ({len(items)})</summary><ul>{"".join(lis)}</ul></details>'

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
    review = (prov or {}).get('semantic_review', {})
    scope = (prov or {}).get('inspection', {}).get('scope', '')
    limits = list(dict.fromkeys((prov or {}).get('limitations', [])))
    coverage = ''
    if prov:
        coverage = (f'<details><summary>Review and coverage · {html.escape(str(review.get("decision","pending")))}'
                    f' · {len(unresolved)} unresolved · {len(rejected)} rejected · {len(limits)} limitations</summary>'
                    f'<p>{html.escape(str(scope))}</p><ul>' +
                    ''.join(f'<li>{html.escape(str(item))}</li>' for item in limits) + '</ul></details>')
    header_meta = (prov or {}).get('run', {})
    models = f'{header_meta.get("model", "?")} / review: {header_meta.get("review_model", "?")}' if header_meta else ''

    title = html.escape(str(entry.get('name') or entry.get('biotoolsID') or run.name))
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    label = 'Curated' if cand_name == 'biotools.json' else 'Draft'
    why = partial_reason(prov, reason)
    explanation = html.escape(str((prov or {}).get('status_reason', '')))
    if status == 'failed' and prov:
        explanation = html.escape(prov.get('failure_kind', 'failed')) + ' · ' + explanation
    heading = 'Why partial?' if status == 'partial' else 'Limitations'
    if reference is not None:
        comparison = benchmark_comparison(reference, new_fns, profile)
    else:
        comparison = (f'<p class="legend">Distinct terms · <span class="keep">{len(retained)} shared</span>'
                      f'<span class="drop">{len(dropped)} bio.tools only</span>'
                      f'<span class="add">{len(added)} {label.lower()} only</span></p>'
                      '<p class="muted">Formats appear under their data item. Colors compare term IDs across '
                      'the whole tool. Each column uses its own function order.</p>'
                      + function_comparison(reg_fns, new_fns, classify, label))
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · EDAM functions</title><style>{STYLE}</style></head><body>
<h1>{title} · EDAM functions</h1>
<div class="meta">{html.escape(entry.get('biotoolsID', ''))} · status: <b>{html.escape(str(status))}</b></div>
{f'<p>{explanation}</p>' if explanation and explanation not in why else ''}
{f'<p><b>{heading}</b> {why}</p>' if why else ''}
{scientific_inventory(run)}
{registry_review(prov)}
{comparison}
{coverage}
<details><summary>Term comparison and evidence</summary>
<table><tr><th>Role</th><th>Term</th><th>EDAM ID</th><th>Present</th><th>Confidence</th><th>Rationale</th><th>Evidence</th></tr>{''.join(rows)}</table>
<h2>Evidence ({len(evidence)})</h2>
<table><tr><th>ID</th><th>Kind</th><th>Source lines</th><th>Summary</th></tr>{''.join(ev_rows)}</table>
</details>
<details><summary>Parameters ({len(parameters)})</summary>{parameter_section}</details>
{gap_report(unresolved)}
{bucket('Rejected claims', rejected)}
{bucket('Excluded scope', excluded)}
<details><summary>Run details</summary>
<p>Run <span class="mono">{html.escape(str(run))}</span> · compared from <span class="mono">{html.escape(cand_name or '')}</span>
{(' + ' + html.escape(prov_name)) if prov_name else ''}</p>
<p><a href="{html.escape(repo)}">{html.escape(repo)}</a> @ {html.escape(rev)} · {html.escape(models)} · {now}</p></details>
</body></html>'''


def write_report(run, out=None, *, reference=None, reason=None, profile=None):
    """Render a comparison and atomically replace the requested report."""
    report = build_report(run, reference=reference, reason=reason, profile=profile)
    out = Path(out) if out is not None else artifact(run, 'comparison.html')
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=out.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(report)
        temporary.replace(out)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return out


def write_run_report(run):
    """Report rendering is independent of the annotation review outcome."""
    try:
        print(f'wrote {write_report(run)}', flush=True)
    except (OSError, ValueError) as error:
        print(f'warning: could not write comparison report for {run}: {error}', flush=True)
