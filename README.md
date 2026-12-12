# HackerRank Orchestrate - December 2026

## Are the Campaigns Working?

Build an agent that tells a marketing agency where to spend its clients’ remaining campaign budgets.

Across 30 client campaigns, decide which ads to fund, where to run them, and how much to spend. Use each client’s goal, the metric they need to protect, and the evidence available at the decision date.

Inspect the copy, image, or video when it could change your recommendation. Use completed A/B comparisons to explain what the evidence supports, or propose a future test when the client needs more evidence.

Read [`problem_statement.md`](./problem_statement.md) for the complete challenge contract.

---

## Quick Start

Clone the repository and open it at the root.

```bash
git clone https://github.com/interviewstreet/hackerrank-orchestrate-december26.git
cd hackerrank-orchestrate-december26
```

Start your AI coding tool from the repository root. Follow the per-turn logging format in [`AGENTS.md`](./AGENTS.md).

Build your agent and evaluator in `code/`. Use the Python starter files or another language, and document your setup and run commands in your solution README.

- Read the supplied files in `dataset/` and use the sample requests and worked plans to check your implementation.
- Generate one campaign plan for each request in `dataset/marketing_requests.csv`. Write the generated file to `output.csv` in the repository root.
- Run your evaluator on the agent traces for the scored requests and include the results in `code.zip`.

After implementing the Python starter, run it with the command below.

```bash
python3 code/main.py
```

The blank template at [`dataset/output.csv`](./dataset/output.csv) shows the required header. Submit the `output.csv` generated at the repository root.

---

## Dataset

The supplied performance figures are synthetic. Each request is a separate client decision from the campaign archive. Use `case_id` to find the evidence for that request and `campaign_id` to find the shared brief.

| File or folder | Contents |
| --- | --- |
| [`marketing_requests.csv`](./dataset/marketing_requests.csv) | 500 scored requests with decision dates, budgets, and metric rules |
| [`sample_marketing_requests.csv`](./dataset/sample_marketing_requests.csv) | 37 sample requests |
| [`sample_output.csv`](./dataset/sample_output.csv) | 37 worked plans matched to the sample requests by `case_id` |
| [`campaign_briefs/`](./dataset/campaign_briefs/) | Goals, target audiences, success criteria, budgets, and deadlines for 30 campaigns |
| [`ads.sqlite`](./dataset/ads.sqlite) | Client and competitor ad copy, call-to-action labels, and media paths |
| [`media/`](./dataset/media/) | Creative assets referenced in the ad catalog |
| [`case_scopes.sqlite`](./dataset/case_scopes.sqlite) | Markets, audiences, placements, eligibility, and scope caps |
| [`delivery_report.sqlite`](./dataset/delivery_report.sqlite) | Ads that ran, delivery dates, impressions, engagement, and spend |
| [`outcome_reports.sqlite`](./dataset/outcome_reports.sqlite) | Funnel counts and qualifying outcomes by reporting date |
| [`secondary_reports.sqlite`](./dataset/secondary_reports.sqlite) | Secondary metric counts, denominators, and observation windows |
| [`ad_limits.sqlite`](./dataset/ad_limits.sqlite) | Ad-specific spending and fulfillment limits |
| [`ab_tests.sqlite`](./dataset/ab_tests.sqlite) | Completed A/B comparisons and the deliveries assigned to each arm |
| [`video_segment_metrics.sqlite`](./dataset/video_segment_metrics.sqlite) | Playback and CTA engagement by timestamp range for selected videos |
| [`output.csv`](./dataset/output.csv) | Blank submission template |

See the [problem statement](problem_statement.md#input) for how to use the request fields and reporting cutoff.

---

## Approach Overview

This solution uses a deterministic, three-layer pipeline:

1. **Data Layer** (`code/data_layer.py`): Read-only SQLite indexing of the dataset. Indexes all deliveries, outcomes, scopes, ad limits, AB tests, secondary reports, and video segments. Supports cutoff filtering (as_of date), latest-snapshot selection, multi-line media paths, and peer scope handling. All data retrieval is deterministic — no model calls.

2. **Decision Layer** (`code/decision.py`): Pooled (ad, scope) metrics with a greedy allocator. Handles:
   - Shared scope caps (total allocation per scope across all ads)
   - Per-pair ad limits (max spend per ad-scope combination)
   - Budget reconciliation (allocations + unallocated = budget)
   - Secondary metric limits (meets_limit checks)
   - Efficiency ranking: primary value → secondary headroom → outcomes → ad variant IDs
   - Tie-breaking: secondary headroom → outcomes → IDs (creative tie-break is conservative, 7/37 samples)
   - Reservation projection regime (10 scored cases from question terms)
   - Per-ad question terms regime (6 scored cases)

3. **Agent Layer** (`code/agent.py`): Deterministic investigator with max 8 tool steps per case:
   - brief → scopes → performance → limits → ab_tests → video_segments → inspect_media → validate
   - Media inspection: SHA-256 hash, optional PIL/ffprobe with graceful degrade
   - Tie resolution from required-phrase tokens
   - Creative/comparison triggers (conservative: creative 7/37, comparisons 9/37 samples)
   - Model hook is decorative (model=None default, model_calls=0 on all traces)

4. **Evaluator** (`code/evaluation/main.py`): Independent recomputation (fixed — previously self-validating). Rebuilds case bundles from dataset, re-validates budget/caps/eligibility/secondary limits/metrics/evidence references/creative/comparison references against the CSV as written. Now uses `validate_plan` + `collect_bundle_ids` from `decision.py` instead of `validate_row` from `agent.py`.

5. **Holdout**: Last 12 samples (case_26..case_35, case_636, case_637) for aggregate-only scoring.

```markdown
## Setup and Reproduction

### Prerequisites
- Python 3.12+
- Stdlib only (no pip installs required)
- Dataset at `dataset/` relative to repository root

### Build and Run
```bash
# From repository root
python code/main.py --dataset dataset --output output.csv
```

This generates `output.csv` with 500 rows at the repository root.

### Verify Reproducibility
```bash
# Extract code.zip to a clean directory, then:
python code/main.py --dataset dataset --output regen_output.csv
# Compare: SHA-256 of both files must match
# Verified: 802269d7646aa6022a585439669619f25dc72534a52ce810c0e2c3b52349824d
```

### Run the Evaluator
```bash
python code/evaluation/main.py --dataset dataset --output output.csv --traces code/evaluation/traces
```
This generates `code/evaluation/evaluation.md` and `code/evaluation/usage_report.md`.

### Test Suite
```bash
python -m pytest code/tests/ -v
# All 68 tests pass
```

## Output Format

`output.csv` header (exact match):
```
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

- 501 lines total = 1 header + 500 data rows
- LF line endings only (0 CR bytes)
- JSON cells: compact single-line JSON arrays (`[{...}]` or `[]`)
- `null` for pending: decision_metrics primary "value":null with status "unavailable"
- `0` for measured zero: unallocated_budget_usd numeric
- rationale: plain string (not JSON array)
- All JSON cells parse as lists without error
```

```markdown
## Output

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

Include exactly 500 data rows, one per scored `case_id`. Each plan gives the recommended ad variants, scopes, and amounts, plus the unallocated budget, supporting metrics and citations, and a brief rationale. Include a creative recommendation or A/B comparison where the request calls for one.

Each `_json` column holds a JSON array of objects. Use `[]` for an empty array, `null` for a pending or undefined value, and `0` for a measured zero. Use the [JSON field guide](./dataset/output_json.md) as references.

---

## Evaluation

Scoring considers whether each plan uses eligible ads and placements, reconciles to the request budget, and supports the client’s objective and secondary limit. It also considers whether the metrics, creative recommendations, comparison findings or test proposals, citations, and rationale follow from the evidence available by `as_of`.

Build and run an evaluator on your agent’s full scored run. Check how the agent retrieved evidence, reasoned about the available results, and reached its final decision. Include the following files in `code.zip`.

```text
evaluation/evaluation.md
evaluation/usage_report.md
```
---

## Chat Transcript

Keep an append-only `log.txt` beside `AGENTS.md`. Each turn should include `User Prompt`, `Agent Response Summary`, `Actions`, and `Context`. Mark any summaries, omissions, and redactions. Follow the [development transcript format](./AGENTS.md#development-transcript).

Export the coding-agent sessions you used to build the solution into `agent-trace.zip`. Put it alongside `log.txt` at the root of `chat_transcript.zip`. Follow the [trace export instructions](./agent_trace_instructions.md).

```text
chat_transcript.zip
├── log.txt
└── agent-trace.zip
```

---

## Packaging and Submission

| Item | Description |
| --- | --- |
| `code.zip` | Runnable agent, evaluator, and tools, plus prompts, dependencies, configuration templates, a solution README, scored agent traces, and both evaluation reports |
| `output.csv` | Generated campaign plans for the 500 scored requests |
| `chat_transcript.zip` | Development log and exported coding-agent session traces |

Include setup instructions and commands to reproduce `output.csv` and the evaluator results in your solution README. Explain how your agent uses comparisons, how your evaluator reviews decisions, and any nondeterminism that affects reproducibility.

From the repository root, archive the contents of `code/` so the reports land at `evaluation/evaluation.md` and `evaluation/usage_report.md` inside the ZIP. Follow the [Code ZIP instructions](SUBMISSION.md#code-zip) to exclude local files, and move any earlier `code.zip` aside before packaging.

**macOS and Linux**

```bash
(cd code && zip -r ../code.zip . -x '__pycache__/*' '*/__pycache__/*' '.venv/*' '*/.venv/*' 'node_modules/*' '*/node_modules/*')
```

**Windows PowerShell**

```powershell
Compress-Archive -Path .\code\* -DestinationPath .\code.zip
```

### Submit with Orchestrate MCP

1. Open the [December challenge](https://www.hackerrank.com/contests/hackerrank-orchestrate-december26/challenges/are-the-campaigns-working), click **Setup MCP**, and follow the instructions for your coding assistant. If prompted, sign in with the HackerRank account you registered with and authorize the connection.
2. Open this repository in your assistant. When your solution is ready, ask **“Help me prepare my December Orchestrate submission.”** Your assistant can check the live requirements and help prepare `code.zip`, `output.csv`, and `chat_transcript.zip` using [SUBMISSION.md](SUBMISSION.md).
3. Review the files, then ask **“Upload my prepared files and ask me before final submission.”** Check the file list and any warnings before confirming. After final submission, complete the AI interview before its deadline.

You can also upload directly on the challenge page. See [Step 3 · Submit your work](https://help.hackerrank.com/articles/3728112689-hackerrank-orchestrate?lang=en#step-3-submit-your-work) for both options.
