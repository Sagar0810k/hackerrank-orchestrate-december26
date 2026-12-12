# Notes and decisions — Orchestrate December 2026

Append-only decision record. "Who" = who decided. Code written is listed
per step; nothing here authorises hand-editing `output.csv`.

## Skills availability (confirmed at start of build)

All skills named by the user are installed/available in this session:
brainstorming, build-and-release, design-system, executing-plans, graphify,
handoff, how-it-works, knowledge-agent, karpathy-guidelines, make-plan,
mcp-builder, mem-search, pathfinder, ponytail-suite, receiving-code-review,
systematic-debugging, using-superpowers, subagent-driven-development,
task-observer, verification-before-completion.

How each is used (fit, not forced):
- Applied now: brainstorming (design gate), karpathy-guidelines +
  ponytail-suite (simplest correct code, stdlib only, verifiable criteria),
  verification-before-completion (run tests, read output, then claim).
- Applied at their step: make-plan (after design approval), then ONE of
  executing-plans (inline) or subagent-driven-development (fresh subagent
  per task) — user asked for multiple agents after data-layer approval, so
  subagent-driven-development is the likely pick; systematic-debugging on
  any failure; receiving-code-review if review feedback arrives;
  handoff if the session gets long; build-and-release adapted to
  build -> verify -> package the three submission zips locally (no PR
  merge / release step exists in this hackathon flow).
- Checked, not fitted: graphify (no existing graph; this corpus is
  SQLite/media, not code relationships — revisit on code/ later if useful);
  design-system (no UI/slides deliverable in the output contract);
  mcp-builder (we are a client of HackerRank's MCP server, not building
  one); mem-search / knowledge-agent / how-it-works (claude-mem tooling,
  not part of the solution deliverable); pathfinder (multi-feature codebase
  mapping — premature on an empty starter); task-observer (its formal
  session-start protocol is deferred in favour of the repo AGENTS.md
  transcript, which takes precedence; its observation workspace exists at
  %USERPROFILE%\.config\opencode\skill-observations).

## Decisions

| # | Decision | Who | Evidence / reason |
|---|---|---|---|
| 1 | Hybrid approach: deterministic core is source of truth for all numbers; optional LLM leg only for flagged cases, OFF until a key exists | User (prior turn: "make it hybrid but i dont have any api key for now") | 500 small cases, structured DBs, nuance-heavy samples; no LLM key in env (names checked, all unset). Rejected pure-LLM (cost/nondeterminism/hallucination) and pure-deterministic-only (brittle on question wording, no creative inspection). |
| 2 | Build order: data layer -> validator/allocator -> agent loop -> evaluator -> full run -> packaging; show interfaces before each step; subagents only after data-layer interface approval | User (this prompt) | Prevents parallel agents editing against unapproved interfaces. |
| 3 | MCP onboarding via get_orchestrate_guide BEFORE local work; connected as officialsagar271, project_state=open (checkout present, do not clone) | Agent followed MCP server instructions; user enabled MCP | Live: slots code-zip/output-csv/chat-transcript, 50 MB each; submission ends 2026-12-13T12:30:00Z; interview ends 2026-12-13T13:30:00Z; no artifacts uploaded. |
| 4 | LOCAL output contract wins over MCP guide column names | Agent proposed, pending user review | MCP guide listed allocation_plan_json/metrics_json/creative_changes_json/comparison_json, but the MCP note itself says local docs are the contract and it is not live rules. dataset/output.csv header (verified): case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale. Local docs used. |
| 5 | Cutoff: reported_on <= as_of for reports/comparisons/segments; BOTH effective_on and reported_on <= as_of for ad limits; delivery_date <= as_of for deliveries | User specified; agent implemented | Recon found ad-limit_430 reported 2026-12-17 but effective 2026-12-21 — reported-only filtering would leak it early. Test covers this. |
| 6 | Latest-report rule: max reported_on <= as_of, tie-break settles_on then row id; latest row with NULL count/numerator = pending (value None), measured 0 stays 0 | User specified "latest per delivery and event/metric"; tie-break proposed by agent, pending review | Recon: pending-first pairs (e.g. secondary-report_04 NULL settling 2026-06-08, then _05 = 0); reversed-id pair delivery_1108 proves id order is not date order. Tests cover both. |
| 7 | Fundable eligibility = eligible == 1 only; NULL eligible (45 scopes) and NULL max_spend_usd (593 scopes) preserved raw, treated as not-eligible / no-cap by later layers, never as 0 or eligible | Agent proposed from data, pending allocator-step approval | Recon counts on case_scopes. Data layer returns raw values and an eligible-only helper. |
| 8 | media_path resolves relative to dataset/ (not repo root); media_info returns only physical metadata (exists/size/sha256, cached by path); no hand-written descriptions | Agent, correcting its own earlier recon error | Earlier recon wrongly reported 213 missing media (wrong base path). Correct count: 6 of 213 ads with a media_path have no file. Description/reading belongs to investigation layer. |
| 9 | Hold out 12 of 37 samples from tuning | User specified | Tuning set = 25 samples; holdout = 12. Which 12 not yet chosen — to decide with user at evaluator step, recorded here when chosen. |
| 10 | Data layer is stdlib-only Python (sqlite3/csv/hashlib), loaded once, plain dicts, per-case bundles are pure reads | Agent proposed (karpathy/ponytail: simplest that works) | Measured: load 500-case dataset 0.101s; all 500 case_evidence bundles sequential 0.256s. Parallelism unnecessary at this layer; revisit only if media-vision/LLM stage appears. |

## Code written

### Step 1 — data layer (this turn)
- `code/data_layer.py` — Dataset class: load/index all sources; request/
  brief/scope/ad getters (KeyError on unknown entity); cutoff-filtered
  deliveries; latest_outcome / latest_secondary (+ secondary_rate_pct);
  latest_by_event/metric bundles; ad_limit (both-dates rule);
  comparison(s)_for_delivery; video_segments; media_info (sha256 cache);
  case_evidence(case_id) bundle for the next layers.
- `code/tests/test_data_layer.py` — 24 unittest cases, stdlib only
  (13 original + 11 edge-case: multi-line media, path traversal, numeric
  tie-break, window filter, unknown scope, malformed as_of, sample flag,
  peer scopes, comparison visibility, empty load_issues).
  Command: `python -m unittest discover -s code/tests -v` -> 24 passed.
- Smoke (measured, this machine): load ~0.1s with integrity checks;
  500 case_evidence sequential 0.08–0.26s across runs (media cache warm
  after integrity pass); 37 samples 0.034s.

### Step 2 — validator + allocator (this turn)
- `code/decision.py` — `candidate_metrics(bundle)` pooled metrics +
  fundability reasons; `allocate(bundle)` greedy plan with
  allocations/unallocated/decision_metrics/candidate pool;
  `validate_plan(bundle, plan, evidence_refs=...)` independent
  recomputation (budget, eligibility, caps, secondary, metric agreement,
  evidence IDs retrieved in-case); `collect_bundle_ids(bundle)`.
- `code/tests/test_decision.py` — 8 synthetic-bundle tests (secondary
  fail-skip, pending-never-funded, ad-limit before scope cap, cap-zero/
  ineligible, peer exclusion, net_value ranking, validator catches
  overspend, evidence-ID check).
- `code/tests/sample_score.py` — dev scorer vs sample_output.csv,
  tuning/holdout split. Results: tuning 25/25 exact allocations+amounts,
  212/212 metric entries; holdout 12/12 exact, 58/58 metric entries;
  37/37 plans valid. Total tests: 32/32 pass.
- Smoke over all 500 scored (in-memory, no CSV written): allocate+validate
  0.11s, 500/500 valid, 17 cases with zero allocations.
- Data-layer fix found by this layer: sample request rows now parsed to
  floats like scored rows (was crashing _meets with str limit).

### Combined check (subagent cross-check + breaking-point suite)
- Subagent (read-only, ses_d959ce228ffeDt46TeoGTpD1dY) independently
  recomputed 270/270 sample DM entries and reproduced 37/37 greedy
  allocations; disagreements were only the qualifications in decision 20.
- `code/tests/test_combined_breaking.py` — 15 combined tests: 37 samples
  exact + DM coverage exact, 500 scored valid, threaded==sequential,
  future-row/delivery injection ignored, shuffled bundle stable,
  missing-ad bundle safe, funnel-stage guard, 6 plan-tampering catches,
  foreign-case evidence rejected, corrupted on-disk dataset (duplicate +
  bad numeric + deleted DB + no media) loads with recorded issues.
  Total: 47/47 tests pass. sample_score.py still 37/37 exact.

### Breaking-point fixes (this turn)
- `code/decision.py`: net regimes A/B extraction + reservation allocation;
  primary `unavailable`/`partial_window` honesty; pending-component block;
  secondary-headroom tie-break + `tie_preferences` interface.
- `code/tests/test_decision.py`: +7 tests (54 total, all pass).
  sample_score.py still 37/37 exact. Scored smoke: 500/500 valid,
  2 zero-allocation cases.

### Step 3 — investigation/agent layer (this turn)
- `code/agent.py` — Investigator (8 tool steps, trace per case),
  tie_preferences from required-phrase/media text, media inspection
  (hash + optional PIL/ffprobe, cached), analyzed/proposed comparisons,
  creative triggers, evidence refs, templated rationale, validate_row,
  one-retry fallback + zero-allocation last resort, optional model hook.
- `code/tests/test_agent.py` — 11 tests. Total suite: 65/65 pass.
- Combined all-layer stress: 500 scored agent rows sequential ~4-5s,
  0 invalid, max tool calls 8; threaded (8) == sequential rows;
  sample scorer (decision layer) still 37/37 exact.

Not written yet: evaluator reports (evaluation.md verdicts, usage_report),
LLM leg, creative/comparison wording), evaluator reports, main.py entry
point, full run writing output.csv, packaging. `code/main.py` and
`code/evaluation/*` remain the empty starter files.

| 11 | `media_path` may contain several newline-separated files (ad_36: 8 JPGs, ad_104/ad_106/ad_33/ad_103/ad_153 similar). `media_info` splits lines and reports per-file exists/sha256; all 6 multi-line ads' files exist. Earlier "213 missing" was this agent's bug (wrong base + no split), corrected. | Agent (bugfix), user prompted the edge-case pass | recon3 + test_multiline_media_path_splits_into_existing_files |
| 12 | Scopes with `case_id=NULL` (and `eligible=NULL`) are peer/shared scopes, not orphans. Integrity checker must not flag them; they are never returned by `scopes_for_case`. | Agent from data | _check_integrity + test_peer_scopes_have_null_case_and_are_not_case_scopes |
| 13 | Load-time integrity is recorded in `Dataset.load_issues` (duplicate PKs, orphan refs, missing media, bad numerics, brief decode fallback, missing sample file). Real dataset currently yields []. Sample file absence is non-fatal for scored runs. | Agent proposed (robustness focus from user prompt) | test_no_load_issues_in_real_dataset |
| 14 | Latest tie-break compares trailing ID numbers numerically (report_9 < report_10); same-date ties do not occur in current data (verified), so this is future-proofing only. | Agent | test_numeric_id_tiebreak |
| 15 | `deliveries_for_scope` on an unknown scope raises KeyError (loud) instead of returning [] silently; missing evidence still returns None/[] only for known scopes/deliveries. `latest_secondary` gained an optional `window_days` filter (no per-delivery multi-window rows exist today; verified). `case_evidence(..., sample=True)` forces the sample row (no scored/sample ID overlap today; verified). Media paths resolving outside dataset/ are refused. | Agent | Edge-case tests (11 new) |

| 16 | Allocator = global greedy by objective rank over fundable (ad,scope) candidates, with shared per-scope cap, per-pair ad-limit max_spend, remaining_capacity treated as outcome-unit capacity converted at observed cost/outcome, and remaining budget. Ranking: cost_per_outcome asc; net_value and max_confirmed_outcomes by value-per-dollar desc. Ties: ad_id then scope_id. Rejected alternative: per-scope winner-takes-all (falsified by case_16/case_26, where an ad-limit-capped winner leaves scope room for the next ad). | Agent reverse-engineered from samples; user approved moving to this layer | Scores 37/37 exact (see step 2 below); cases_01/02/06/16/26 worked by hand in recon |
| 17 | Pooled candidate metrics: sum spend, qualifying outcomes (latest per delivery), secondary numerator/denominator over all deliveries of the pair. Any pending component makes secondary/outcome unconfirmed and the candidate unfundable. Primary values rounded to 2dp in output metrics (samples use 2dp). | Agent from samples | 270/270 sample metric entries match on value/status/meets |
| 18 | net_value unit value: request.outcome_value_usd when present (36/52 scored), else must be extracted from question/brief by the agent layer (16 scored cases, 42 candidates currently rejected `net_value_unit_value_missing`). Incentive: net = outcomes*(value-incentive)-spend when incentive present (10 scored cases; no sample covers it — assumption flagged). | Agent; extraction approach pending agent-layer approval | Smoke run over 500 scored: 500/500 plans valid, 17 cases fund nothing, missing-value case list in log |
| 19 | Holdout = last 12 samples in file order (case_26..case_35, case_636, case_637); first 25 are tuning. Used for allocator scoring in aggregate only. | Agent default, user invited to correct | sample_score.py output split tuning/holdout |

| 20 | Independent subagent cross-check (read-only, 270/270 DM recomputed, greedy 37/37) agrees with decisions 16-18, with two qualifications now applied: decision_metrics covers exactly eligible-scope client-ad pairs (ineligible/peer diagnostics stay in candidate pool only), and outcome rows prefer stage='outcome' over funnel rows for the same event. remaining_capacity dollar conversion REMOVED (subagent + DB check: 18 non-null rows = 1x(12,$55) + 17x(0,$0); units unprovable, conversion could only invent a cap). | Agent integrated subagent findings; user asked to wait for subagent then check combined layers | test_all_37_samples_exact_and_dm_coverage_exact; DB counts in log |
| 21 | Defense in depth at the layer seam: decision layer re-filters delivery_date/reported_on/effective_on against bundle as_of and re-selects the latest applicable ad limit per pair, so a tampered or wrongly-built bundle cannot leak future evidence into allocations. | Agent | test_future_rows_injected_into_bundle_are_ignored, test_future_delivery_injected_is_ignored |
| 22 | Multi-delivery pooling exposure (unverifiable from samples, both agents agree): 10 scored eligible (ad,scope) pairs have 2 deliveries; under pooling 8 are fundable+funded, 1 fails secondary pooled, 1 has a pending component. Latest-delivery-only would change those cases' metrics/ranks. Pooling kept (sums are the natural reading of combined spend/outcomes and of sample case_06's combined-figure narration at rationale level), flagged for agent/evaluator layer scrutiny. | Agent assumption, pending evaluator-layer review | Combined smoke output listing the 10 pairs |

| 23 | net_value missing-unit breaking point FIXED deterministically, two regimes found in source texts: (A) 6 cases carry per-ad signed terms in the question ("$22 per qualifying unit for ad_09...", effective date checked against as_of; values differ per case for same ad, so extraction is per-case, never hardcoded) -> observed formula outcomes*unit-spend. (B) 10 cases are full-budget reservation alternatives: signed contribution in the ad-limit reason ("Contribution is $9.20 per qualifying order"), reservation price = that limit's max_spend_usd; projected outcomes = floor(reservation * hist_outcomes/hist_spend), projected net = projected*(contribution-incentive)-reservation, status `projected`, at most one allocated (best projected net, only if positive). All 16 cases now plan validly; case_470 correctly allocates nothing (both nets negative). | Agent from question/limit texts (recon5/6) | Tests: regime A, not-yet-effective terms, regime B at-most-one; real-data run listing all 16 |
| 24 | Primary-status honesty: primary value None (zero outcomes or missing net unit) now reports status `unavailable` instead of `confirmed`; a pending component in any pooled delivery blocks funding (`primary_pending_component`, status `partial_window` when partially confirmed). Scored impact: 0 previously-funded partial candidates existed; samples unchanged. | Agent | Tests zero-outcomes + pending-component; scorer still 37/37 |
| 25 | Exact efficiency ties DO matter in 31 scored cases (identical spend/outcomes, both secondary-pass; questions demand a specific approved creative, so the intended discriminator is media/copy inspection, not numbers). Interim deterministic tie-break: secondary headroom desc, then outcomes desc, then IDs. `allocate(..., tie_preferences={(ad,scope)})` lets the agent layer override within ties using creative evidence; without it, tied cases are principled guesses. max_confirmed ranking ambiguity simulated: 0 scored cases diverge between per-dollar and raw-count ranking (resolved, moot). Smallest scored allocation is $19 (1 case); no minimum-allocation evidence, none imposed. | Agent; creative-preference production is agent layer (next step) | Recon8 tie listing; simulation counts (ties 31 cases, max-ranking divergence 0); tie tests |
| 26 | Multi-delivery pooling re-examined: the 10 question texts are mostly experiment-reconstruction cases (assigned-arm readouts, caption-lift delivery blocks). Pooling kept for allocation evidence (total placement spend/outcomes), but agent layer MUST disaggregate arms/deliveries in comparisons and rationale for these cases; pooling across scopes remains forbidden (subagent counterexamples case_01/04/07). | Agent | Recon5 multi-case questions; decision 22 exposure list |

| 27 | Agent layer = deterministic investigator (8 named tool steps/case: brief, scopes, performance, limits, ab_tests, video_segments, inspect_media, validate) over Layers 1-2. Optional model callable may only suggest creative/comparison/rationale wording; structured numbers ignore model output entirely and merged rows must re-validate. No API key configured, so default runs are fully deterministic (model_calls=0). | User spec (max 8 calls, code arithmetic cannot be overridden) + no-key constraint; ponytail minimal interface (one callable parameter, no framework) | Tests: bad model suggestion rejected, model exception falls back, tool calls <=8 on all samples |
| 28 | Creative tie resolution: exact rank ties scored by required-phrase tokens from the question ("requires ... to use X") against ad copy/CTA/media-filename tokens at runtime, then whole-question overlap; unique winner becomes tie_preferences for the allocator. Proven on case_61 (ad_64) and case_64 (ad_132 filename phrase). Cases where the discriminator is purely visual (e.g. case_101 identical filenames -01/-02) stay unresolved by text and fall back to secondary-headroom order; trace records scores. | Agent | test_tie_case61/64; recon9 overlap listing |
| 29 | Media inspection is dependency-free: data-layer sha256/size, ad copy/CTA/filename text, DB video-segment engagement (best segment by CTA clicks per playback-start, sample case_34 picks the exact sample segment video-segment_473). PIL dimensions and ffprobe duration are opportunistic (locally available: PIL 10.4, ffprobe present; both wrapped in try/except, cached per file on the Investigator). No OCR (no tesseract): visual-text questions (storefront address cases) cannot be read by the solution runtime; recorded as a limit, never guessed. | Agent (ponytail: minimum dependency) | inspect_media; 62 distinct files probed in 500-case run; threaded==sequential rows |
| 30 | Creative/comparison triggers are conservative (samples: creative 7/37, comparisons 9 entries/37): analyzed only with a completed comparison in eligible scopes + question language; proposed only on explicit propose/test/follow-up language, with per-arm price extraction ("$25 for each arm" -> estimated/available/fits_budget) and objective-templated decision rules; creative only on video-segment, required-phrase, peer-copy, copy-sentence (target = sentence the request is about; case_636/637 second sentence), or visual-composition-isolation triggers. Scored prevalence: creative 73/500, comparisons analyzed-only 18 / proposed-only 71 / both 32 / none 379. Sample field presence: creative 7/7 cases, comparison presence 7/7 cases, comparison status+id 9/9 entries (text wording differs by design). | Agent from sample field patterns | test_agent triggers; recon10 field-accuracy counts |

## Confirmation (2026-12-12, user: "take notes and move to next layer and confirm all notes")

All decisions 1-30 above are confirmed by the user as the working record,
including previously-pending items: Decision 4 (local contract over MCP
guide columns), Decision 6 (latest tie-break), Decision 7 (eligible==1
only), Decision 9 as resolved by Decision 19 (holdout = last 12 samples
in file order). Supersessions recorded so old rows are not read as current:
Decision 8's missing-media count is superseded by Decision 11 (multi-line
paths; no media files missing after splitting); Decision 16's
remaining_capacity conversion and ID-only ties are superseded by
Decisions 20 and 25; Decision 18's missing-unit-value gap is superseded
by Decision 23 (both regimes implemented).

### Step 4 — evaluator + full run + packaging (this turn)
- `code/main.py` — full-run entry point (request-order output, optional
  --workers/--limit/--trace-dir); writes repo-root `output.csv`
  (UTF-8, LF, compact single-line JSON) and 500 per-case traces to
  `code/evaluation/traces/`. Measured full run: 500 rows, ~6s,
  SHA-256 802269d7646aa6022a585439669619f25dc72534a52ce810c0e2c3b52349824d.
- `code/evaluation/main.py` — independent per-case verdicts + sample
  accuracy + usage report generation. Result on submitted output:
  PASS 500 / FAIL 0. Sample structured accuracy: allocations 37/37,
  metric entries 270/270, creative presence 37/37 cases, comparison
  presence 37/37, comparison status+id 9/9.
- `code/evaluation/{evaluation.md,usage_report.md}` — generated reports
  ( usage: deterministic run, 0 model calls/tokens, $0.00 — honest for
  the run that produced output.csv).
- `code/README.md` — setup, one-command reproduction, comparison usage,
  nondeterminism disclosure, known limits.
- `code/tests/test_fullrun.py` — output-contract, determinism,
  workers-identical, evaluator-missing-rows tests. Suite: 68/68 pass.
- `code.zip` — packaged from `code/` contents (514 entries incl. 500
  traces, ~416 KB, no caches); extracted-zip reproduction verified
  byte-identical to submitted `output.csv`.
- Deferred deliberately: `chat_transcript.zip` must be built from a
  completed-session export of `agent-trace.zip` after this session closes
  (per agent_trace_instructions.md); building it mid-session would bake
  in an incomplete trace. Upload/final-submit remain user-confirmed
  steps via MCP after that.

## Open decisions for the user

1. (Future, optional) When an LLM/vision key is available: provider +
   env var name (never the key in chat) and a cost ceiling. The current
   deterministic submission needs no key.
2. Final packaging step after this session closes: export OpenCode
   session traces, build `chat_transcript.zip`, then MCP upload review
   and explicit final-submit confirmation.
