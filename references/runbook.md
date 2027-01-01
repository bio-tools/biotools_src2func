# Runbook (Linux, Python 3.10+ and Git)

From the skill root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Freeze resources once per batch

Supply the exact OWL release compatible with your bio.tools deployment and an official biotoolsSchema JSON snapshot. The following URLs are examples for retrieval; prefer explicitly versioned/commit-pinned sources. No automatic rolling update is performed.

```bash
mkdir -p resources/downloads
curl -fL https://edamontology.org/EDAM.owl -o resources/downloads/EDAM.owl
curl -fL https://raw.githubusercontent.com/bio-tools/biotoolsSchema/main/jsonschema/biotoolsj.json -o resources/downloads/biotoolsj.json
python tools/edam_index.py --owl resources/downloads/EDAM.owl \
  --schema resources/downloads/biotoolsj.json --out resources/batch-01 \
  --owl-url https://edamontology.org/EDAM.owl \
  --schema-url https://raw.githubusercontent.com/bio-tools/biotoolsSchema/main/jsonschema/biotoolsj.json
```

The manifest contains the ontology version metadata and byte hashes. Never overwrite snapshots. Supply local official files if network retrieval is blocked. Schema compatibility with the production registry must be checked by the curator.

## Inspect EDAM relationships

Use the frozen snapshot with the following commands. Inspect definitions and relationships before choosing a specific term. Ancestors are useful for benchmark comparisons. Include a parent in a published annotation only when independently warranted.

```bash
SNAP=resources/batch-01
python tools/edam_search.py --snapshot "$SNAP" term operation_0313
python tools/edam_search.py --snapshot "$SNAP" children operation_3432
```

## Hybrid EDAM search

Install optional dependencies and build a local index for this snapshot. Pass the resulting directory to the runner with `--embeddings "$SNAP/embeddings/edam-lsa"`. Select `--embeddings off` for lexical retrieval. Rebuild the index when the frozen EDAM terms change.

```bash
python -m pip install -r requirements-embeddings.txt
python tools/edam_embeddings.py --snapshot "$SNAP" --backend lsa --out "$SNAP/embeddings/edam-lsa"
```

## Prepare a run

```bash
python tools/prepare.py entry TOOL_ID
# Optionally: --entry /path/to/registry.json
# Use the exact returned run directory (example):
RUN=results/TOOL_ID/run-001
SNAP=resources/batch-01
python tools/prepare.py pin --run "$RUN" --repo https://github.com/OWNER/REPO \
  --revision RELEASE_TAG_OR_COMMIT \
  --identity-rationale 'Verified upstream source for this tool'
```

Verify the repository identity, wrappers, forks and monorepo scope (`--scope path`). Use the pinned commit as the reference. Do not align versions with bio.tools. `--local /path/to/trusted/git/repo` permits an offline Git snapshot with the same commit, after verifying identity yourself. The default clone is bare, no code executed, no submodules; only public GitHub/GitLab/Bitbucket HTTPS repos currently supported. Other repositories or archives require an adapter or manual conversion to a verified Git snapshot; do not invent a commit or remote link.

When the entry declares no repository candidate (auto-pin reports zero candidates), resolve the source in this order before declaring a block:

1. Browse the registry's other link fields (homepage, documentation, download) in a host web browser or `curl`: a project page often links the true Git repository even when the registry entry does not. Record the followed link chain.
2. Search the web for the tool name plus author or publication venue to find the canonical upstream repository (GitHub, GitLab, Bitbucket). Prefer links appearing in the publication or the publisher's data availability statement.
3. As a last resort, consult the publication itself: the paper's abstract, home page or code availability section usually names the software source location and version.

Only after all three steps fail, record the run as blocked:

```bash
python tools/review_gate.py --run "$RUN" --blocked 'Source identity or revision unavailable'
```

The fallback research (steps 1-3) happens outside the runner, with its outcome — URLs followed, search terms, publication consulted — recorded in the pin's `--identity-rationale`. Any repository found this way must still satisfy the same verification as a registry-declared candidate before pinning.

## Automatic staged API run (after pinning)

Set `BATCH_BASE_URL` and `UCLOUD_INFERENCE_TOK` (the token) in `.env` at the project root — both `tools/run.py` and the batch drivers load it automatically, and the real environment takes precedence. Then:

```bash
python tools/run.py --run "$RUN" --snapshot "$SNAP" --model MODEL_ID \
  --review-model REVIEW_MODEL_ID --profile core
```

Use your provider's model IDs. The extraction model also reviews in a fresh context when `--review-model` is omitted. `--profile parameters` adds a separate extraction pass, and `extended` includes secondary modes. The runner uses OpenAI-compatible chat completions and function calls.

The mapping model defaults to the extraction model. Use `--mapping-model` for a separate mapper. The model receives compact candidates and contextual evidence from related claims. For a data claim use the scientific object first, then a dash and its qualifiers. Retrieval can use both the short object and full description.

## Scientific context

Before full extraction the runner builds one inventory of up to eight scientific goals, with inputs, outputs, source identifiers and search suggestions. It reads a bounded README excerpt from the pinned revision and up to three publications linked by bio.tools. Primary papers are prioritized and benchmarking-only papers are skipped. The runner prefers abstracts embedded in the entry. For missing abstracts it queries Europe PMC with the registered PMID, PMCID or DOI. It sends no code to Europe PMC.

Set `SCIENTIFIC_CONTEXT=local` to skip external abstract lookup. Use `SCIENTIFIC_CONTEXT=off` to run the earlier workflow. Local mode still sends selected text to the configured annotation model. Formats-only runs skip the inventory. Missing sources or an invalid inventory leave the original code inspection available.

The inventory is generated once per full run with at most one regeneration for invalid output. Inspect the sources, hashes, notes and goals in `audit/scientific-context.json` or the scientific context section of `comparison.html`. The stage counts against the shared input budget. A resumed review uses the saved inventory. Its suggestions never enter the evidence ledger. A matching operation or data claim can receive one extra EDAM candidate based on goal terminology, outside the shared retrieval cache. The reviewer checks primary workflows against the final functions and can request the existing single correction.

## Formats-only extraction

Use a fresh pinned run with existing registry input or output data. Follow [formats.md](formats.md). This mode produces unreviewed suggestions in `formats.json` and stops before full curation.

```bash
python tools/run.py --run "$RUN" --snapshot "$SNAP" --model MODEL_ID --formats-only
```

## Find the outputs

| Location in a new run | Contents |
|---|---|
| `biotools.json` | Final EDAM-annotated functions |
| `provenance.json` | Evidence, parameter records and function links, review findings, unresolved claims and status |
| `comparison.html` | Readable comparison and parameter section generated automatically after review |
| `drafts/` | Candidate JSON, extraction and mapping tables, and `parameters.tsv` when collected |
| `audit/` | Entry and pinned source metadata, inspection logs, validation, review, token usage and any refinement history |

Use `--profile parameters` in a fresh run to collect scientifically relevant parameters alongside the function annotations. Read the `parameters` array in `provenance.json` or the Parameters section in the comparison. Each record links to source evidence and generic function IDs. The intermediate table is `drafts/parameters.tsv`. Runs made with the `core` or `extended` profile report `parameter_status: "not_requested"`. Existing flat run directories remain readable and keep their original paths.

## Run status

Check `status` in the final `provenance.json` and look for the local `biotools.json`. A draft’s provisional status does not establish that it passed review.

| Status | Meaning | Local result |
|---|---|---|
| `complete` | All primary workflows and essential I/O covered without recorded gaps. | Published |
| `complete_with_limitations` | Core covered with minor gaps, optional formats missing or other residual limitations. | Published |
| `partial` | Significant workflow or essential input/output coverage missing or uncertain. | Published |
| `failed` | The workflow could not publish an accepted annotation. | Unpublished |

The reviewer checks `core_covered` against the proposed functions. A major coverage finding or partial decision overrides a positive assessment. When an older review lacks that field, a missing operation or an entirely missing claimed input or output side on an unmerged function conservatively leads to partial. Status is independent of benchmark F1. The HTML report and `status_reason` explain the decision.

Publication means writing local files. Failures retain `failure_kind` as `blocked` for processing errors, `review_failed` for semantic rejection or `validation_failed` for standalone validation errors. Older provenance can use these codes as its status. A failed optional revision can still leave a published initial candidate. Check the final provenance separately from batch and revision logs.

## Recover a run

The runner can request up to two regenerations of malformed, truncated or contract-invalid stage output using the same evidence context and input budget. If a valid review still cites unread ranges after the inspection budget or retries are exhausted, those registry checks are recorded as `not_checked`. They cannot contribute terms to refinement.

For a build failure, inspect `audit/failure.json` and the compact tables, then correct the drafts and rebuild. To resume an interrupted review of a validated candidate, use the same runner command with `--resume-review` on a run without a saved review or published result. The runner archives the failed inspection ledger and starts the new review with a fresh source budget. A semantic rejection requires a revised candidate and fresh review. Use a fresh run directory for a new experiment.

## Manual stages (separate fresh agent sessions)

In each session load only its stage reference and relevant contract. Extraction agent may use the following bounded commands (never cat whole files or inspect raw repository):

```bash
python tools/source_inspect.py --run "$RUN" overview
python tools/source_inspect.py --run "$RUN" list --category interface
python tools/source_inspect.py --run "$RUN" symbols --category interface
python tools/source_inspect.py --run "$RUN" read src/cli.py 20 80
python tools/source_inspect.py --run "$RUN" search 'argparse' --limit 15
```

For full and formats-only extraction, follow [the opening search instructions](opening-searches.md). Call `readers`, `writers` and `formats` together with four hits each. For full extraction, also request an overview and inspect primary scientific workflows before following I/O leads. Full extraction allows up to 36 model calls before output retries. After tool use on turns 6 and 18 the runner reminds the model to inspect uncovered scientific workflows. Formats-only extraction retains 24 calls. Skip this opening step for targeted corrections. Only `read` and `read_function` record evidence ranges. Add reusable rules to `tools/io_search.py` and test both directions in `tests/test_io_search.py`.

Write `functions.tsv`, `claims.tsv`, `evidence.tsv`, optional `excluded.tsv` and `extraction.json` under `drafts/`. A fresh mapping session receives only claims/functions and compact candidates.

```bash
python tools/edam_search.py --snapshot "$SNAP" map --claims "$RUN/drafts/claims.tsv" \
  --cache "$SNAP/cache.json" --out "$RUN/drafts/candidates.json"
python tools/edam_search.py --snapshot "$SNAP" term operation_0492
python tools/edam_search.py --snapshot "$SNAP" search operation 'sequence alignment'
```

Write `drafts/mappings.tsv`. Optionally add `drafts/parameters.tsv` and evidence using `--stage parameters`. Build, then inspect the candidate and provenance in a fresh review session using `--stage review` for excerpts.

```bash
python tools/build.py --run "$RUN" --snapshot "$SNAP"
sha256sum "$RUN/drafts/candidate.json" "$RUN/drafts/provenance.candidate.json"
# Write audit/review.json using references/review.md and contracts.md
python tools/review_gate.py --run "$RUN"
```

The builder combines operations when the curated inputs and outputs match, including associated formats and the number of I/O items. A mode with no I/O claims can contribute to a single I/O-bearing function with the same operation set. Modes with unresolved I/O or multiple possible targets stay separate. Provenance records each merge and retains the evidence for every contributing claim at its output pointer.

The independent reviewer checks EDAM terms found only in the registry entry. The final provenance records the result, rationale and links to the reviewed source. The comparison HTML reflects the reviewed result after any automatic refinement. Run `python scripts/compare.py "$RUN"` to regenerate the report for an existing run.

Successful review creates `biotools.json` and `provenance.json`. Mark omissions as `kind: coverage` and reserve `partial` for significant or uncertain core gaps. The gate records these gaps as limitations even for major omissions. Use `registry_issue` with pointer `registry_only` for problems confined to the original entry. Keep the affected IDs and reasoning in the finding and the evidence in the per-URI checks. The gate records these findings under `existing_annotation_comparison.registry_findings` and displays them in the HTML report. With validated registry checks, the same pointer also scopes legacy `invalid_annotation` and `other` findings to the registry. An explicit rejection, any candidate `invalid_annotation` or a major candidate finding outside coverage blocks publication. Only merge the function field from the minimal tool object into a registry entry manually.

The first reviewer can request a correction using `remap_claims` and an optional `extraction_request`. The latter opens a separate source reader limited to 24,000 bytes and six model calls plus normal output retries. The runner maps the requested and newly evidenced claims together in one block of up to eight. All calls count toward the same input budget. See `audit/review-correction/status.json` for the outcome. Corrections and registry additions share one revision and final review.


## Refine functions using registry-only findings

The API runner does this automatically after the first review, including when started with `--resume-review`. It plans at most one round of edits from verified registry-only findings, validates the revised candidate, and reviews it in a fresh context. The first reviewed candidate remains available if revision fails or review rejects it. Inspect `audit/registry-refinement/status.json` for the outcome and `audit/registry-refinement/baseline/` for the original artifacts when a revision is applied.

For manual sessions, use `references/refine.md` to select changes and apply the following steps.

Use the reviewed `existing_annotation_comparison.registry_evidence` in `provenance.json` as a list of leads. For each `supported` term, compare its frozen EDAM definition and reviewed source ranges with the current claim and its function. Replace a broader mapping when the supported term fits the same claim more precisely. Add a claim when the evidence establishes a distinct operation or a missing input, output or format. Attach formats to the I/O item whose encoding the source confirms. Leave broader terms already covered by an emitted term in the comparison.

Create a fresh run pinned to the same commit, scope and resource snapshot. Reuse unchanged drafts and inspection records from that pinned source. Reopen any newly cited ranges with the bounded reader and associate them with the affected claims in `evidence.tsv` and `claims.tsv`. Update `mappings.tsv` with the selected terms and rationale. Record the prior run ID and the reason for the revision in `run.json`. Build the revised candidate with `tools/build.py` and independently review it with `tools/run.py --resume-review` or the manual review commands above.

## Budget and accounting

The source reader starts with 140,000 UTF-8 bytes for extraction, 40,000 for review and 48,000 for parameters. Each response is capped at 12,000 bytes, and each read covers up to 150 lines. The API reviewer can reread evidence on a resumed review within the review budget. Search returns truncated navigation snippets from up to 500 files per call. The API runner also limits stage calls, completion length and request size. Inspect provider-reported usage with `python tools/token_usage.py "$RUN/audit/usage.jsonl"`. The default input budget is 350,000 uncached tokens (`--input-budget`), checked before each request. When the provider omits cache details, all reported input tokens count toward the budget.

## Campaigns

Prepare and pin each run, then pass the run directories to `tools/campaign.py` directly; see README.md. Campaigns share a frozen snapshot and process serially, record per-tool status and isolate failures. Do not run concurrent workers against the same run or cache.

For an end-to-end batch from a list of bio.tools IDs (registry fetch, run preparation, pinning, staged run), use `scripts/run_batch.py` with a one-ID-per-line file. It pins the sole registry-declared repository candidate automatically; pass `--pin REPO_URL::REVISION[::SCOPE]` for a verified source or `--skip-pin` to prepare only, then continue with the staged runner. Tools with an existing published run are skipped unless `--force` is given, so re-invoking the same ID list resumes the batch.

## Structural source navigation

Install the dependencies from `requirements.txt`. The bundled language pack supplies the grammars locally. The first structural query or `symbols` call builds `audit/code-index.json` for the pinned revision and file inventory. Extraction, correction and review can reuse it without sharing evidence ledgers. Pure text and file format searches do not require a structural build.

For example, on a prepared MAFFT run use the following commands.

```bash
python tools/source_inspect.py --run "$RUN" entrypoints --limit 4
python tools/source_inspect.py --run "$RUN" definitions --query Falign
python tools/source_inspect.py --run "$RUN" callers --query Falign
python tools/source_inspect.py --run "$RUN" callees --query Falign --path core/Falign.c
python tools/source_inspect.py --run "$RUN" read_function --query Falign --path core/Falign.c
```

The model uses the same actions through `source`. Use a fragment for definitions and an exact terminal name for calls or function reads. The path filter applies to the file containing the hit. If several functions match, choose a path or use `read` around a specific line. Function reads return up to 60 lines. Pass `next_offset` as `offset` for the next page. Only returned source ranges count toward evidence.

Entry points are ranked suggestions. Calls show the first occurrence of each callee name per enclosing definition. Overloads, aliases, dynamic dispatch and incomplete syntax can produce ambiguous or missing matches. The index covers up to 1,500 eligible files and 12 MB, preferring interfaces and leaving tests until last. Check `partial_index`, `files_indexed`, `eligible` and `unavailable`. For an omitted file, give its exact indexed path or use `locate`, `search` and `read`. Unsupported languages retain text navigation.

A stage caches up to 12 MB of original source by file size. The readers, writers and formats actions share handler matches for up to 128 files. These caches preserve the source response and token budgets.
