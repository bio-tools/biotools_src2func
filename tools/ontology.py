"""Parse the original EDAM OWL (derived from the earlier skill)."""
import re
from rdflib import Graph, URIRef
from rdflib.namespace import OWL, RDF, RDFS

BASE = 'http://edamontology.org/'
TERM = re.compile(r'^http://edamontology\.org/(operation|data|format|topic)_\d{4}$')
ROOTS = {BASE+x for x in ('operation_0004', 'data_0006', 'format_1915', 'topic_0003')}
OBO = 'http://www.geneontology.org/formats/oboInOwl#'


def vals(g, node, predicates):
    return sorted({str(v) for p in predicates for v in g.objects(node, URIRef(p))})


def enrich(g, terms):
    """Keep asserted OWL restrictions separate from reverse navigation links."""
    fields = {
        'extensions': BASE+'file_extension', 'media_types': BASE+'media_type',
        'related_terms': BASE+'related_term', 'examples': BASE+'example',
        'documentation': BASE+'documentation', 'comments': RDFS.comment,
        'replaced_by': OBO+'replacedBy', 'consider': OBO+'consider',
    }
    for uri, term in terms.items():
        node = URIRef(uri)
        for key, prop in fields.items():
            values = vals(g, node, [prop])
            if values:
                term[key] = values
        if any(x.lower() in ('true','1') for x in vals(g,node,[BASE+'notRecommendedForAnnotation'])):
            term['not_recommended'] = True
        for parent in term['parents']:
            if parent in terms:
                terms[parent].setdefault('children', []).append(uri)
        for restriction in g.objects(node, RDFS.subClassOf):
            prop = g.value(restriction, OWL.onProperty)
            target = str(g.value(restriction, OWL.someValuesFrom))
            if not isinstance(prop, URIRef) or target not in terms:
                continue
            key = str(prop).removeprefix(BASE)
            term.setdefault('relations', {}).setdefault(key, []).append(target)
            terms[target].setdefault('incoming', {}).setdefault(key, []).append(uri)
    for term in terms.values():
        if 'children' in term:
            term['children'].sort()
        for direction in ('relations','incoming'):
            for key, links in term.get(direction, {}).items():
                term[direction][key] = sorted(set(links))
        ancestors = set()
        pending = list(term['parents'])
        while pending:
            parent = pending.pop()
            if parent in terms and parent not in ancestors and parent != term['uri']:
                ancestors.add(parent)
                pending.extend(terms[parent]['parents'])
        if ancestors:
            term['ancestors'] = sorted(ancestors)


def load_ontology(path, *, enriched=True):
    g = Graph().parse(str(path), format='xml')
    result = {}
    for node in set(g.subjects(RDF.type, OWL.Class)):
        uri = str(node)
        match = TERM.fullmatch(uri)
        if not match:
            continue
        labels = sorted({str(x) for x in g.objects(node, RDFS.label) if getattr(x, 'language', None) in (None, 'en')})
        deprecated = any(str(x).lower() in ('true', '1') for x in g.objects(node, OWL.deprecated))
        subsets = vals(g, node, [OBO+'inSubset'])
        deprecated |= any(s.rsplit('/', 1)[-1].rsplit('#', 1)[-1].lower() == 'obsolete' for s in subsets)
        parents = sorted(str(x) for x in g.objects(node, RDFS.subClassOf) if isinstance(x, URIRef))
        synonyms = vals(g, node, [OBO+x for x in ('hasExactSynonym','hasNarrowSynonym','hasBroadSynonym','hasRelatedSynonym')])
        definitions = vals(g, node, [OBO+'hasDefinition', 'http://purl.obolibrary.org/obo/IAO_0000115', BASE+'definition'])
        result[uri] = {'uri': uri, 'branch': match[1], 'labels': labels, 'deprecated': deprecated,
                       'organizational': uri in ROOTS, 'synonyms': synonyms, 'definitions': definitions, 'parents': parents}
    if not result or not all(any(t['branch']==b for t in result.values()) for b in ('operation','data','format')):
        raise ValueError('OWL does not contain all required EDAM branches')
    if enriched:
        enrich(g, result)
    versions = sorted({str(x) for n in g.subjects(RDF.type, OWL.Ontology) for x in g.objects(n, OWL.versionIRI)})
    infos = sorted({str(x) for n in g.subjects(RDF.type, OWL.Ontology) for x in g.objects(n, OWL.versionInfo)})
    return result, {'version_iris': versions, 'version_info': infos}

