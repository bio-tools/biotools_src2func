# Intermediate contracts

UTF-8 TSV, exact header order, tab separated. Use one line per record, no literal tabs/newlines in fields; semicolon-separated identifiers for lists. IDs are unique within each table. Empty string denotes not applicable. The API runner generates tables from arrays of objects, not raw TSV. These files are model outputs except hashes, links, URIs and final JSON, which are script-generated.

| File | Header (columns separated here by spaces) |
|---|---|
| functions.tsv | id mode |
| claims.tsv | id function io role description evidence |
| evidence.tsv | id kind path start end summary |
| excluded.tsv (optional) | description reason evidence |
| mappings.tsv | claim edam_id confidence rationale alternatives |
| parameters.tsv (optional) | id functions name description type default_json default_source evidence |

Use function F01, claim C01, evidence E01, parameter P01 identifiers. Roles: operation, input.data, input.format, output.data, output.format. Operation io is empty; I/O groups (e.g. I01/O01) identify a single data item, shared with each format claim in that direction within a function. Evidence kind code/workflow/test/documentation; start/end integer line numbers from bounded reader. Every mapping row corresponds to one claim; edam_id empty for unresolved, confidence high/medium/unresolved, alternatives semicolon-separated EDAM IDs. `rationale` may note why alternatives were rejected. One data claim per group. Merge duplicate operation/format claims before building.

`extraction.json`: {"profile":"core","scope":"CLI ...","limitations":[]}. Profile core/extended/parameters. Missing modes, version mismatch, gaps, or budget exhaustion imply partial status.

`review.json`: candidate_sha256, provenance_sha256, reviewer, decision, comparison (short original-vs-new annotation summary), findings (objects severity minor/major, pointer, comment), limitations (strings), registry_checks. Return one check per registry-only URI with uri, status (supported/not_found/not_checked), reason, and ranges (objects with path, start and end). Use integer line numbers and cite ranges read during independent review. Use an empty registry_checks array when all registry terms were emitted. See schemas/review.schema.json.

For API stages, return one JSON object with these top-level keys.

| Stage | Keys |
|---|---|
| Extraction | functions, claims, evidence, extraction, excluded (optional) |
| Mapping | mappings |
| Parameters | parameters, evidence, limitations |
| Review | decision, comparison, findings, limitations, registry_checks |

Use an array of objects for each TSV table. Use the TSV headers as object keys and strings for the values. Line numbers may also be integers. `default_json` is a string containing JSON, such as `"0.01"` or `"null"`. Each evidence ID used in claims or exclusions must match a row in the same extraction response. The runner adds the reviewer and hashes. Return raw JSON without Markdown fences.
