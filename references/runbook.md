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

## Prepare a run

```bash
python tools/prepare.py entry TOOL_ID
# Optionally: --entry /path/to/registry.json
# Use the exact returned run directory (example):
RUN=results/TOOL_ID/run-001
SNAP=resources/batch-01
python tools/prepare.py pin --run "$RUN" --repo https://github.com/OWNER/REPO \
  --revision RELEASE_TAG_OR_COMMIT --alignment matched \
  --identity-rationale 'Verified official source and registered release'
```

Inspect candidate URLs and version evidence before pinning; registry links are candidates only. Resolve wrappers/forks, version, monorepo scope (`--scope path`) and upstream identity. If the registered version cannot be matched use `--alignment unknown` or `mismatch`; do not assert matched without evidence. `--local /path/to/trusted/git/repo` permits an offline Git snapshot with the same commit, after verifying identity yourself. The default clone is bare, no code executed, no submodules; only public GitHub/GitLab/Bitbucket HTTPS repos currently supported. Other repositories or archives require an adapter or manual conversion to a verified Git snapshot; do not invent a commit or remote link.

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

## Find the outputs

| Location in a new run | Contents |
|---|---|
| `biotools.json` | Final EDAM-annotated functions |
| `provenance.json` | Evidence, parameter records and function links, review findings, unresolved claims and status |
| `comparison.html` | Readable comparison and parameter section generated automatically after review |
| `drafts/` | Candidate JSON, extraction and mapping tables, and `parameters.tsv` when collected |
| `audit/` | Entry and pinned source metadata, inspection logs, validation, review, token usage and any refinement history |

Use `--profile parameters` in a fresh run to collect scientifically relevant parameters alongside the function annotations. Read the `parameters` array in `provenance.json` or the Parameters section in the comparison. Each record links to source evidence and generic function IDs. The intermediate table is `drafts/parameters.tsv`. Runs made with the `core` or `extended` profile report `parameter_status: "not_requested"`. Existing flat run directories remain readable and keep their original paths.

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

Successful review creates biotools.json and provenance.json. Candidate is not final until review gate passes. A rejected review writes review_failed provenance without biotools.json. Only merge the function field from the minimal tool object into a registry entry manually. Original entry remains unchanged.

## Refine functions using registry-only findings

The API runner does this automatically after the first review, including when started with `--resume-review`. It plans at most one round of edits from verified registry-only findings, validates the revised candidate, and reviews it in a fresh context. The first reviewed candidate remains available if revision fails or review rejects it. Inspect `audit/registry-refinement/status.json` for the outcome and `audit/registry-refinement/baseline/` for the original artifacts when a revision is applied.

For manual sessions, use `references/refine.md` to select changes and apply the following steps.

Use the reviewed `existing_annotation_comparison.registry_evidence` in `provenance.json` as a list of leads. For each `supported` term, compare its frozen EDAM definition and reviewed source ranges with the current claim and its function. Replace a broader mapping when the supported term fits the same claim more precisely. Add a claim when the evidence establishes a distinct operation or a missing input, output or format. Attach formats to the I/O item whose encoding the source confirms. Leave broader terms already covered by an emitted term in the comparison.

Create a fresh run pinned to the same commit, scope and resource snapshot. Reuse unchanged drafts and inspection records from that pinned source. Reopen any newly cited ranges with the bounded reader and associate them with the affected claims in `evidence.tsv` and `claims.tsv`. Update `mappings.tsv` with the selected terms and rationale. Record the prior run ID and the reason for the revision in `run.json`. Build the revised candidate with `tools/build.py` and independently review it with `tools/run.py --resume-review` or the manual review commands above.

## Budget and accounting

The source reader starts with 140,000 UTF-8 bytes for extraction, 40,000 for review and 48,000 for parameters. Each response is capped at 12,000 bytes, and each read covers up to 150 lines. The API reviewer can reread evidence on a resumed review within the review budget. Search returns truncated navigation snippets from up to 500 files per call. The API runner also limits stage calls, completion length and request size. Inspect provider-reported usage with `python tools/token_usage.py "$RUN/audit/usage.jsonl"`. The default input budget is 350,000 uncached tokens (`--input-budget`), checked before each request. When the provider omits cache details, all reported input tokens count toward the budget.

## Campaigns

Prepare and pin each run, then pass the run directories to `tools/campaign.py` directly; see README.md. Campaigns share a frozen snapshot and process serially, record per-tool status and isolate failures. Do not run concurrent workers against the same run or cache.

For an end-to-end batch from a list of bio.tools IDs (registry fetch, run preparation, pinning, staged run), use `scripts/run_batch.py` with a one-ID-per-line file. It pins the sole registry-declared repository candidate automatically (alignment `unknown`); pass `--pin REPO_URL::REVISION[::SCOPE]` for a verified source or `--skip-pin` to prepare only, then continue with the staged runner. Tools with an existing published run are skipped unless `--force` is given, so re-invoking the same ID list resumes the batch.
