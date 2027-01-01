# bio.tools function curation from source code

Generate a local proposal for the `function` field of a bio.tools entry. Starting from a bio.tools ID and a pinned Git commit, the skill traces user-facing workflows, maps their operations and data to EDAM, validates the JSON, and independently reviews the result. Each emitted term can be traced to source lines at the pinned commit. The workflow reads source statically and makes no changes to bio.tools.

## Quick start

**1. Install the dependencies.** Use Python 3.10+ and Git. Run these commands from the repository root.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
test -e .env || cp .env.example .env
```

Set `BATCH_BASE_URL` to an OpenAI-compatible API base URL (typically ending in `/v1`), `BATCH_MODEL` to your provider's model ID, and `UCLOUD_INFERENCE_TOK` to your token. The endpoint must support tool calls and JSON text responses. Environment variables take precedence over `.env`. `OPENAI_BASE_URL` and `OPENAI_API_KEY` are also accepted.

**2. Choose a frozen EDAM and biotoolsSchema snapshot.** Use the directory containing `manifest.json`, `EDAM.owl`, `biotoolsj.json`, and `edam-index.json` as `--snapshot`. If you already have those files in `resources/`, use `--snapshot resources`. On a fresh checkout, obtain the official OWL and schema versions you want to use, then freeze them into a new directory. [Snapshot setup](references/runbook.md#freeze-resources-once-per-batch)

The [EDAM relationship lookup](references/runbook.md#inspect-edam-relationships) shows input, output and format links, hierarchy and extensions for individual terms.

For optional hybrid search, [build a local EDAM embedding index](references/runbook.md#hybrid-edam-search) once. A snapshot without a built index uses lexical retrieval.

**3. Run a tool and open the comparison.**

```bash
SNAP=resources/batch-01  # Change to resources if that directory holds your snapshot.
python scripts/run_batch.py omicsq --snapshot "$SNAP"
```

Use the exact run directory printed by the command. The directory uses the registry's canonical ID casing, so `omicsq` can produce `results/OmicsQ/run-NNN`. Open `comparison.html` to compare all original and curated functions side by side. Each function lists its operations, inputs and outputs, with formats grouped under their data items. Colors indicate whether an ID occurs anywhere on both sides. Expand **Term comparison and evidence** for source links and registry checks.

## Run options

| Task | Option |
|---|---|
| Run multiple tools | Pass a text file with one bio.tools ID per line to `scripts/run_batch.py`. |
| Run a tool again | Add `--force`. The batch driver otherwise skips a tool with an existing local result. |
| Use a verified repository and revision | Add `--pin 'REPO_URL::REVISION[::SCOPE]'`. For mixed repositories, prepare and pin each run, then use `tools/campaign.py`. |
| Prepare the registry entry for manual source selection | Add `--skip-pin`. Continue with `tools/prepare.py pin` and `tools/run.py`. |
| Find formats for existing registry data items | Use [formats-only extraction](references/runbook.md#formats-only-extraction) on a fresh pinned run. |
| Include secondary modes | Use `--profile extended`. The default `core` profile focuses on primary functionality. |
| Collect scientific parameters | Use `--profile parameters` for a separate parameter pass alongside core extraction. |
| Choose a separate mapping model | Set `--mapping-model MODEL_ID` or `BATCH_MAPPING_MODEL`. Otherwise the extraction model handles mapping. |
| Select retrieval | Use `--embeddings DIR` to choose an index or `--embeddings off` for lexical search. |
| Choose a separate review model | Set `--review-model MODEL_ID`. Otherwise the extraction model reviews in a fresh context. |
| Change the uncached input budget | Add `--input-budget 500000`, or supply another token count. The default is 350,000. |

The batch driver automatically pins `HEAD` when the entry lists a single supported public repository. The resolved upstream commit is the reference for the annotation. With zero or multiple candidates it leaves the run prepared for manual pinning. For reproducible comparisons, reuse the same snapshot and pin the same verified commit. [Source preparation](references/runbook.md#prepare-a-run)

## Find the outputs

| Location in a new run | What to look for |
|---|---|
| `biotools.json` | Final local annotation after validation and independent review. Use the `function` field when updating an entry manually. |
| `provenance.json` | Pinned commit, claim-to-term links, evidence, parameters, unresolved claims, review findings, and run status. |
| `comparison.html` | Human-readable comparison generated automatically after review. Run `python scripts/compare.py "$RUN"` to regenerate it for an existing run. |
| `drafts/` | Candidate JSON, `functions.tsv`, `claims.tsv`, `evidence.tsv`, `mappings.tsv`, and `parameters.tsv` when collected. |
| `audit/` | Source and run metadata, inspection ledgers, validation, review, token usage, failure details, and any registry refinement history. |

For parameters, open the **Parameters** section of the comparison or the `parameters` array in `provenance.json`. The records include the declared default where available and link to generic function IDs and source evidence. A run with parameter extraction disabled shows `parameter_status: "not_requested"`. Existing flat runs use the same filenames at their original locations.

## Scientific context

Full runs use the bio.tools description, README and up to three linked abstracts to guide code searches, mapping and coverage review. Missing abstracts are looked up by identifier through Europe PMC. Set `SCIENTIFIC_CONTEXT=local` to use only supplied material or `SCIENTIFIC_CONTEXT=off` to disable the inventory. See [settings and audit files](references/runbook.md#scientific-context).

## Finding implementations

The [Tree-sitter source index](references/runbook.md#structural-source-navigation) supports Python, R, Java, C and C++. It finds definitions and likely call sites in the pinned source. A bounded function read records exact lines for evidence. The three format searches share one scan per cached file.

## What the skill does

1. **Extracts workflows** from pinned source without seeing existing EDAM annotations. The extractor traces inputs, actions, results and formats together. It checks for missing implementation evidence or data items once within the extraction budget.
2. **Maps and validates** claims against frozen EDAM in a fresh context. The builder merges equivalent inputs and outputs, validates the candidate against the OWL and biotoolsSchema and records unresolved claims.
3. **Reviews independently** and checks registry-only terms against source. The reviewer may request one revision covering up to eight claims, including targeted extraction if needed. Verified registry findings can use the same revision allowance. A changed candidate requires validation and fresh review.

For Codex or a shell agent, start at [SKILL.md](SKILL.md). The [runbook](references/runbook.md) covers manual stages, prepared runs, and evidence handling.

## Diagnose a run or adjust a limit

The final status in `provenance.json` describes coverage within the requested scope. The first three outcomes produce a local `biotools.json`.

- **complete** — core workflows and essential I/O are covered without recorded gaps.
- **complete_with_limitations** — the core is covered, with minor gaps such as an optional export format.
- **partial** — a primary workflow or essential input or output is missing or uncertain.
- **failed** — no annotation passed the workflow. Check `failure_kind`, `status_reason` and the audit files.

See [status rules and historical codes](references/runbook.md#run-status). Coverage and benchmark F1 are assessed separately.

The report groups unresolved claims by `category` in `provenance.json`. A `mapping_gap` indicates an uncertain match. An `ontology_gap` is a suspected gap in the frozen release that needs confirmation. A `dependency_gap` means the claim already has a mapping but lacks its required operation or data item. An `out_of_scope` claim falls outside the requested profile. These categories explain omissions and do not change the score.

If a run has a validated candidate and review was interrupted before saving a review, resume from that candidate:

```bash
python tools/run.py --run "$RUN" --snapshot "$SNAP" \
  --model YOUR_MODEL_ID --resume-review
```

| Limit | Where to change it |
|---|---|
| Total uncached input | `--input-budget`, default 350,000. Cached input is excluded when the provider reports cache usage. The budget is checked before each request. |
| Output per response | `MAX_COMPLETION` in [tools/run.py](tools/run.py), default 8,192 tokens. |
| Pinned source excerpts | `BUDGETS` in [tools/source_inspect.py](tools/source_inspect.py), measured in bytes. Review starts with 40,000 bytes. |

Read provider-reported usage with `python tools/token_usage.py "$RUN/audit/usage.jsonl"`. A source-inspection limit is independent of the model token budget. [Recovery details](references/runbook.md#recover-a-run)

## Tests

```bash
python -m unittest discover -s tests -v
```

The suite uses synthetic Git, OWL, and schema fixtures with mocked API responses. It checks construction, evidence validation, review, refinement, and output layout.
