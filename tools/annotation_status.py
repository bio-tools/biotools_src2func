"""Final annotation outcomes, separate from the model's review decision."""


def accepted_status(provenance, review):
    """Classify an accepted candidate. Keep older reviews usable without guessing from prose."""
    major = [f['comment'] for f in review.get('findings', [])
             if f.get('kind') == 'coverage' and f['severity'] == 'major']
    if major:
        return 'partial', major[0]
    if review['decision'] == 'partial' or review.get('core_covered') is False:
        return 'partial', 'The reviewer reported incomplete or uncertain core coverage.'
    # Legacy reviews could approve despite a whole workflow being absent.
    if 'core_covered' not in review:
        emitted = {a['generic_function_id'] for a in provenance.get('annotations', [])
                   if '/operation/' in a['pointer']}
        missing = [f['id'] for f in provenance.get('generic_functions', [])
                   if not f.get('merged_into') and f['id'] not in emitted]
        if missing:
            return 'partial', ('Core coverage unconfirmed. No annotated operation for '
                               + ', '.join(missing) + '.')
        for f in provenance.get('generic_functions', []):
            if f.get('merged_into'):
                continue
            for side in ('input', 'output'):
                if (any(c['role'] == side+'.data' for c in f.get('claims', []))
                        and not any(a['generic_function_id']==f['id'] and '/'+side+'/' in a['pointer']
                                    for a in provenance.get('annotations', []))):
                    return 'partial', f"Core coverage unconfirmed. No annotated {side} for {f['id']}."
    if (any(provenance.get(key) for key in ('limitations', 'unresolved', 'rejected'))
            or review.get('limitations') or any(f.get('kind')=='coverage' for f in review.get('findings', []))):
        return 'complete_with_limitations', 'Core coverage accepted with remaining limitations.'
    return 'complete', 'No coverage gaps were recorded for the requested scope.'
