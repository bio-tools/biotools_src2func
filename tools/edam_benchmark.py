"""Score distinct tool-level EDAM IDs against a study reference."""


def score_terms(predicted, reference, terms=None):
    """Use exact matching unless an EDAM index's terms dictionary is supplied.

    A prediction covers itself and any reference ancestors in the same branch.
    Count unique IDs independently on each side, even for multiple inheritance.
    """
    predicted, reference = set(predicted), set(reference)
    shared = predicted & reference
    pairs = set()
    if terms is not None:
        for key in predicted:
            for uri in terms.get(key, {}).get('ancestors', []):
                parent = uri.rsplit('/', 1)[-1]
                if (parent in reference and key != parent
                        and key.partition('_')[0] == parent.partition('_')[0]):
                    pairs.add((key, parent))
    accepted = shared | {key for key, _ in pairs}
    covered = shared | {parent for _, parent in pairs}
    precision = len(accepted) / len(predicted) if predicted else 0
    recall = len(covered) / len(reference) if reference else 0
    return dict(exact=shared, pairs=pairs, accepted=accepted, covered=covered,
                extra=predicted - accepted, missing=reference - covered,
                precision=precision, recall=recall,
                f1=2 * precision * recall / (precision + recall) if precision + recall else 0)
