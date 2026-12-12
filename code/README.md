# Campaign agent — solution README

Deterministic hybrid agent for HackerRank Orchestrate December 2026
(“Are the Campaigns Working?”). For each of the 500 scored requests it
recommends which client ads to fund, in which eligible scopes, and how
much, respecting scope caps, per-pair ad limits, budget, and the
client’s secondary-metric limit, using only evidence reported on or
before the request’s `as_of` cutoff.

## Setup

- Python 3.12+ (standard library only — no packages to install).
- Optional, gracefully degraded if absent: Pillow (`PIL`, image sizes in
  traces) and `ffprobe` (video durations in traces). Neither affects
  allocations or metrics.
- No API keys or network access are required for the default run.

## Reproduce `output.csv` and the evaluation

From the repository root:

```bash
python code/main.py            # writes output.csv at the repo root + per-case traces
python code/evaluation/main.py # writes evaluation/evaluation.md + evaluation/usage_report.md
python -m unittest discover -s code/tests   # 68 tests
```

`code/main.py` options: `--output`, `--dataset`, `--trace-dir`,
`--limit N` (smoke-run the first N requests), `--workers N`
(thread-parallel; output order and content are identical).

## Architecture (build order)

1. `data_layer.py` — loads/indexes all supplied sources read-only;
   cutoff-filtered, latest-per-key retrieval; load-time integrity issues
   are recorded in `Dataset.load_issues`, never silent.
2. `decision.py` — pooled (ad, scope) candidate metrics, objective
   ranking (`cost_per_outcome` ascending; `net_value` and
   `max_confirmed_outcomes` by value per dollar), greedy allocation
   under shared scope caps, per-pair ad limits and budget, and an
   independent `validate_plan` recomputation. Pending/missing evidence
   never passes a limit and is reported as `null`, never `0`.
3. `agent.py` — deterministic investigator (≤8 named tool steps/case)
   that inspects media metadata/text at runtime (SHA-256 cached, no
   hand-written descriptions), resolves exact efficiency ties from the
   creative the request requires, builds creative recommendations,
   comparisons, evidence refs and rationale, and validates the full row
   with a one-retry fallback. An optional model callable may suggest
   wording only; it cannot change numbers, and defaults to off.
4. `evaluation/main.py` — recomputes every scored case from the dataset
   against `output.csv` as written (evidence/reasoning/decision verdict
   per case), scores structured-field accuracy on the 37 worked samples
   (25 tuning / 12 holdout), and regenerates `usage_report.md` from the
   per-case traces in `evaluation/traces/`.

## How comparisons are used

Completed A/B comparisons in scope (reported by `as_of`, eligible
scopes) are recomputed per arm — pooled spend, qualifying outcomes,
cost per outcome, and secondary rate vs the client limit — and reported
as `analyzed` findings that can change funding (e.g. cheaper-but-failing
arms are not funded). When the request asks for a test and no completed
comparison answers it, a `proposed` two-arm design is emitted with what
varies, what is held fixed, a decision rule on the primary and secondary
metrics, and estimated cost/availability when the request states a
per-arm price. Proposed-test costs never change today’s allocations;
`unallocated_budget_usd` always reflects rollout allocations alone.

## Special metric regimes handled deterministically

- `net_value` with a CSV unit value: `outcomes × value − spend`.
- Per-ad signed terms stated in the question (effective date checked
  against `as_of`): extracted per case at runtime, never hardcoded.
- Full-budget reservation alternatives: signed contribution from the
  ad-limit reason text, reservation price from that limit; projected
  outcomes are floored (`floor(reservation × historical outcomes/spend)`)
  and the best positive projection is the single allocation.

## Nondeterminism

None in decisions: the default run is fully deterministic (no model
calls; see `evaluation/usage_report.md`). Threaded execution (`--workers`)
preserves request order and produces identical output. Optional PIL/
ffprobe probe *metadata* (dimensions/duration recorded in traces) can
vary by machine but is never used in allocations, metrics, or tie
scores, so `output.csv` bytes are stable across machines with the same
inputs. If an optional model callable is configured, its wording
suggestions can vary run to run; structured numbers are still recomputed
and validated deterministically, and that nondeterminism must be
disclosed before such a run is submitted.

## Known limits

- Purely visual creative discriminators (image content, on-image text)
  cannot be read without OCR/vision; those tie/visual cases fall back to
  required-phrase text and secondary-headroom order, traced per case.
- Multi-delivery pooling within an (ad, scope) pair (10 scored pairs)
  has no worked-sample precedent; pooling is used for allocation
  evidence and flagged in `evaluation/evaluation.md`.
- Rationale/creative/comparison prose is templated from recomputed
  numbers; structured fields are measured exactly, wording is not
  sample-identical.
