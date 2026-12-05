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


def load_ontology(path):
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
    versions = sorted({str(x) for n in g.subjects(RDF.type, OWL.Ontology) for x in g.objects(n, OWL.versionIRI)})
    infos = sorted({str(x) for n in g.subjects(RDF.type, OWL.Ontology) for x in g.objects(n, OWL.versionInfo)})
    return result, {'version_iris': versions, 'version_info': infos}

