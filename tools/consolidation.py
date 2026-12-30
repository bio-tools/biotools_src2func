"""Validate proposed groups of mapped functions."""
from common import need


def validate_groups(groups, available):
    need(isinstance(groups, list), 'consolidation groups must be an array')
    used = set()
    for group in groups:
        need(isinstance(group, dict) and set(group) == {'functions', 'rationale'},
             'consolidation group requires functions and rationale')
        functions = group['functions']
        need(isinstance(functions, list) and len(functions) >= 2
             and all(isinstance(fid, str) and fid in available for fid in functions),
             'consolidation group requires at least two known function IDs')
        need(len(set(functions)) == len(functions) and not used.intersection(functions),
             'a function may appear in only one consolidation group')
        need(isinstance(group['rationale'], str) and group['rationale'].strip(),
             'consolidation rationale is required')
        used.update(functions)


def consolidate_families(families, groups):
    """Apply proposed groups in extraction order, keeping the earliest family first."""
    roots = {fid: root for root, family in families.items() for fid in family}
    targets = {}
    for group in groups:
        members = {roots[fid] for fid in group['functions']}
        need(not members.intersection(targets), 'consolidation groups overlap after automatic grouping')
        first = next(root for root in families if root in members)
        targets.update({root: first for root in members})
    result = {}
    for root, family in families.items():
        result.setdefault(targets.get(root, root), []).extend(family)
    return result


def merge_format_variants(families, items, operations, selected):
    """Union one varying format slot per family, never paired conversions."""
    result = {}
    slots = {}
    for key, family in families.items():
        kind, signature = key
        if kind != 'io' or len({s[:2] for s in signature}) != len(signature):
            result[key] = family
            continue
        ops = frozenset(selected[c]['uri'] for f in family for c in operations[f])
        variants = []
        for i, (direction, data, formats) in enumerate(signature):
            if formats:
                variants.append((ops, signature[:i], direction, data, signature[i+1:]))
        match = next((v for v in variants if v in slots), None)
        if match is None:
            result[key] = family
            for v in variants:
                slots[v] = key
            continue
        root = slots[match]
        result[root].extend(family)
        # Lock this family to its first varying slot.
        for other in list(slots):
            if slots[other] == root and other != match:
                del slots[other]
        for fid in family:
            i = len(match[1])
            _, cid, formats = items[fid][i]
            items[fid][i] = (root[1][i], cid, formats)
    return result
