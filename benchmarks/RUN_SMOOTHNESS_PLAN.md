# Benchmark Run Smoothness — Improvement Plan

Status: draft, 2026-11-29
Owner: Phase 2 (Tier 2 pilot/run)
Scope: make every Tier 1/2/3 unit complete reliably within a bounded time and cost budget.

> **Resolution note (2026-12-12).** This plan is historical. Its four steps landed: route facts
> are recorded (`route_capability` + `route_observed` in every `run_meta.json`), stale-PoC purge
> and fork pins are in `prepare_unit_workspace`, and `recost.py` repriced Arm D from a stored
> mean of $0.308 to $0.177. The `$0.9/unit` figure quoted below was a Sonnet-list-rate artifact;
> measured Arm D mean is now **$0.177/unit** (`summary_full120.json`), Arm D pilot **$0.098**.
> Where the example block below says `served_by_anthropic: false` / `per_turn_effort_active:
> false`, the artifacts actually carry `null` in per-unit `route` and a tally
> (`{"unknown": N}`) in `route_observed`. The block is an illustrative excerpt, not a verbatim
> artifact.

---

## 1. Evidence from the failed pilot

Pilot Arm B/C/D at 300s wall-clock, `--workers 1`, `--model sonnet --effort low`:

| Arm | Units ok | Units timed out | Recorded cost |
|---|---|---|---|
| B | 2 / 10 | 8 | $0.8153 |
| C | 1 / 10 | 9 | $0.5785 |
| D | (killed) | — | — |

Successful units cost $0.37–0.58 and took 110–295s. Timeouts recorded `$0.0000`.

Diagnostic trace of one timing-out unit (`2025-04-impermaxv3_exp`, 3 files, 3,859 LOC),
captured with `--output-format stream-json --verbose` for 200s:

- 11 assistant messages, only 5 tool calls (manifest read, `ls`, 3× `Read`).
- 5,930 `system/thinking_tokens` events — the model thinks heavily on each large read.
- Never emitted the final JSON.
- `usage` on every turn recorded `cache_creation_input_tokens = 0` and
  `cache_read_input_tokens = 0`, while `input_tokens` grew 24,284 → 50,252.

Independent probe (2-turn job, direct `claude`, same proxy): `cache_creation = 0`,
`cache_read = 0`, `input = 65,304`, cost $0.197. **At that context size** nothing was cached.

Counter-example: `hardened-aave-v3-origin` (244 files, 27,093 LOC) **succeeded** in 110s.
So file count / LOC alone does not predict failure — per-turn latency variance does.

**Correction after context slimming.** Caching is *not* broken end-to-end. Once the context
was slimmed (Step 2/3), the same proxy reported `cache_read_input_tokens` of **668,672** on
`2024-01-radiantcapital_exp` and **349,952** on `2025-04-impermaxv3_exp`. The zero-cache
observation was a property of an over-large per-turn context (and of runs that never got past
turn 2), not of the proxy. Treat caching as working; see §2 root cause 1.

**Route correction.** The flag previously written here as `-c` was misidentified. In
`claude-switch.sh` there is no `-c` branch: `-c` is the claude CLI's own `--continue` (resume
the most recent conversation), and unused flags pass straight through to the binary. The real
provider flags are `-s` (SiliconFlow Qwen), `-d` (SiliconFlow DeepSeek-V4-Flash, 256K),
`-g` (GLM-5.1), `-o` (OpenRouter), `-a` (Aliyun Qwen), `-x` (MiMo), `-p` (OpenCode).

Separately, the `sonnet` **alias** behind `ANTHROPIC_BASE_URL=http://127.0.0.1:15721` already
resolves to `deepseek/deepseek-v4-flash`, and the result object reports this honestly:

```
"model": "deepseek/deepseek-v4-flash"
canonicalModel: "claude-sonnet-4-6"
costBasis: "list"
served_by_anthropic: false
per_turn_effort_active: false
```

Two consequences that invalidate earlier numbers:
- **Costs recorded so far are inflated.** deepseek token usage was priced at Anthropic list
  rates ($3/$15 per Mtok) instead of deepseek rates ($0.28/$0.42). Real spend is roughly an
  order of magnitude lower than the $0.9/unit figure.
- **`--effort` is inert on that route** (`per_turn_effort_active: false`). The low/medium/high/max
  comparison measured latency and turn-count differences on a route that does not implement
  effort; the ranking is not evidence about effort levels.

These route facts are now recorded automatically: `run_meta.json` gains a `route_capability`
block before the run (declared alias, provider flag, auth source, pricing table, caveat) and a
`route_observed` block after it (served models, `per_turn_effort_active` tally, `cost_basis`,
whether any unit was actually served by Anthropic). Every per-unit prediction carries a `route`
object with the same fields.

Auth reality check: `ANTHROPIC_API_KEY` is unset; `ANTHROPIC_AUTH_TOKEN=PROXY_MANAGED`.
Every route goes through the CC-Switch proxy. Restoring native prompt caching requires a
direct Anthropic key supplied by the operator; it cannot be done from inside this repo.

## 2. Root causes (ranked by leverage)

0. **Constraint: all traffic is proxied.** `ANTHROPIC_API_KEY` is unset and
   `ANTHROPIC_AUTH_TOKEN=PROXY_MANAGED`; every route goes through the CC-Switch proxy at
   `http://127.0.0.1:15721`. The proxy maps the `sonnet` alias to `deepseek/deepseek-v4-flash`
   and bills it at Anthropic list prices while flagging `served_by_anthropic: false`. Prompt
   caching still works through the proxy (see §1), so the plan does not need a direct key —
   but cost and effort reporting must be read from the recorded route facts, not assumed.

1. **Over-large per-turn context, not broken caching.** The original diagnosis ("`cache_control`
   is dropped by the proxy") was wrong. Evidence: after slimming, the same proxy reported
   `cache_read_input_tokens` of 668,672 (radiantcapital) and 349,952 (impermax). Zero
   cache-reads showed up only when each turn carried a 45–65KB source blob, or when the run
   died before turn 2. Fixing context size fixes both latency and cost.
2. **Fat source blobs.** Some Etherscan `getsourcecode` responses are a single concatenated
   blob; `unpack_etherscan_source` writes it as one 45–64KB file. A single `Read` then
   pulls ~1,000+ lines into context in one shot, triggering long extended thinking.
3. **Turn-based prompt does not bound wall-clock.** The model can spend 40s+ per file in
   thinking at `effort=low`; the `--max-turns` cap is irrelevant to elapsed time.
4. **Timeout kills before the JSON envelope.** The Claude CLI emits `usage`/cost only in the
   final result object. Killing on timeout records `$0.00`, so `--budget-usd` is blind and
   real spend is invisible.
5. **Multi-arm concurrency adds latency.** Running B/C/D simultaneously through one proxy
   increases queueing; each arm should be isolated.

## 3. Fix plan (ordered; each step independently verifiable)

### Step 1 — Prompt caching (now known to work; make it measurable)

Caching works through the proxy once context is slim. This step exists only to *prove* it per
run rather than assume it: after Step 2, read `cache_read_input_tokens` per unit and record
`"caching": true` in `run_meta.json` when cache reads are non-zero. A 2-turn startup probe
(warn, don't abort, when turn-2 cache read is 0) is enough — do not gate runs on it.
- If a direct Anthropic key is ever supplied, additionally unset `ANTHROPIC_BASE_URL` /
  `ANTHROPIC_AUTH_TOKEN` and set `ANTHROPIC_API_KEY` so cost is billed rather than estimated.
- `run_meta.json` already records `caching: null` plus the route facts that tell you whether
  to trust the number; fill `caching` from the observed token usage.

### Step 2 — Slim the context the model sees (DONE — primary fix)
- Split concatenated Etherscan blobs into real per-file sources at `// File:` / SPDX
  boundary markers before writing to `src/`. Verified: impermax went from 3 blobs (one
  45KB/1,146 lines) to 54 real `.sol` files under `src/c0/contracts/`.
- For LLM arms (B/C/D), do not copy vendored `lib/`, `node_modules`, `@openzeppelin`,
  `interfaces/`, `mocks/` into `src/`. Keep them only for Arm A (Slither compile).
- Emit a compact `target_summary.md`: contract → functions (signature + line range),
  state variables, and external calls only. Implemented as `write_target_summary`, capped at
  `MAX_SUMMARY_FILES = 12` / `MAX_SUMMARY_BYTES = 24_000`.
- In `target_manifest.json`, rank `core_files` and cap the LLM-facing list
  (`MAX_CORE_FILES = 12`). Ranking is **content-based** (`_solidity_interest_score`: contract
  count, security markers like `delegatecall`/`assembly`/`.call(`/oracle reads, with penalties
  for interface-only and library-only files), because blinded filenames (`Contract_00.sol`)
  defeat name matching.
- **Known defect, not yet fixed:** `write_target_summary` emits contracts in manifest order.
  On `radiantcapital` the thin 2-file proxy (`primary_target`) leads and the real 48-file
  logic (`L2PoolInstance`, `role=proxy_implementation`) sits fourth behind an empty contract
  heading. A role-based sort plus skipping empty contracts would improve summary quality; it
  is *not* a cost fix (~$0.002–0.013 of measured savings).

### Step 3 — Prompt: bound bytes, not turns
- Replace "read 6–8 files" with a hard byte/line budget per file (≤ 400 lines per `Read`,
  offset/limit for larger files). Implemented in `_TURN_GUIDANCE`.
- Require JSON-first termination: "After the last read, emit the JSON; do not re-read."
- **Effort default is now `medium`, not `low`.** Measured on a reasoning prompt over the
  deepseek-backed proxy route: low hit `error_max_turns` at 13 turns in both repeats;
  medium succeeded in 9 turns/36s/$0.180; high succeeded in 11 turns/392s/$0.353; max
  succeeded in both repeats. Cost per *completed* unit: medium < max ≈ high ≪ low.
  Caveat: that route reports `per_turn_effort_active: false`, so these are latency and
  turn-count differences on a route that may not implement effort — do not present them as
  a clean effort comparison. `--effort` now accepts `low|medium|high|max`, default `medium`.

### Step 4 — Progress-based watchdog instead of a fixed wall-clock (DONE)
- Switched to `--output-format stream-json --verbose` and read events incrementally.
- Kills on **idle** timeout (`--idle-timeout-sec`, default 120) with a hard ceiling
  (`--timeout-sec`, default 300), replacing the single `subprocess.run(timeout=...)`.
- Implementation note: the first version iterated `for line in proc.stdout`, which blocks
  forever when the child emits nothing, so the idle timer could never fire. Fixed with a
  reader thread feeding a `queue.Queue` polled at ≤1s granularity.
- Result: every previously timing-out unit now completes — `radiantcapital` `ok` at 355s /
  19 turns, `impermax` `ok` at 573s / 11 turns (previously three timeouts).

### Step 5 — Real cost accounting on timeout (DONE, with pricing caveat)
- Sum `usage` across streamed assistant messages and write an estimated cost even when the
  unit is aborted, so `--budget-usd` reflects real spend.
- Records `cache_creation_input_tokens` / `cache_read_input_tokens` per unit.
- **Pricing is an estimate, not a bill.** `_PRICE_PER_MTOK` prices deepseek at $0.28/$0.42
  per Mtok, but the *reported* `cost_usd` on proxied runs is whatever the proxy returns and
  was previously Anthropic list-rate for a deepseek model. Recompute headline costs from
  `token_usage` × deepseek rates, and state the basis in the paper.
- Route facts are recorded per unit (`route`) and per run (`route_capability`,
  `route_observed` in `run_meta.json`) so served model, `per_turn_effort_active` and
  `cost_basis` are always visible alongside the number.
- **Double-count bug fixed.** Each assistant event reports *session-cumulative* usage, so summing
  across events inflates context; the `result` envelope's `usage` is authoritative. `run_llm_arm`
  now prefers envelope fields, marks `cost_usage_source`, and the medium impermax record moved
  from a stream-sum artifact of $0.2058 to $0.043524 from envelope usage.
- **Stored records repriced.** `benchmarks/recost.py` reprices pre-fix predictions from their
  stored `token_usage`. Eight records repriced $4.1091 → $0.2476 (16.6× lower), each confirmed
  to be a sonnet-list-rate estimate of its own usage before repricing; the superseded figure is
  kept in `cost_usd_as_recorded`. True total spend across all completed Tier 2 LLM records is
  under $0.25.

### Step 6 — Isolate concurrency
- One arm at a time (already `--workers 1`), and do not run two arms against one proxy at
  once. Document the cap in `run_meta.json`.

### Step 7 — Size/cost preflight (throw out impossible units)
- Before spending, estimate per-unit cost from LOC + file count. Units above a cost
  threshold are deferred to a separately budgeted stratum and reported as such in the
  survival funnel — never silently dropped.

## 4. Acceptance criteria

- A 10-unit pilot per arm completes with **≥ 90% `status=ok`** at the chosen timeout.
- `run_meta.json` records `route_capability` (declared route, pricing basis, whether effort
  is honored) and, after the run, `route_observed` (served models, `per_turn_effort_active`
  tally, `cost_basis`, units actually served by Anthropic).
- Every unit records a non-zero `cost_usd` (including aborted units), a `route` object, and
  a reported `cache_read_input_tokens` (expected non-zero once context is slim).
- Headline cost is recomputed from `token_usage` at the *served* model's rates, not copied
  from a proxied `total_cost_usd`.
- Tier 2 full run stays within `--budget-usd` with no `budget_stopped` surprises.

## 5. Recommended execution order

0. Step 5 (cost accounting) + Step 4 (watchdog) — **done**; prerequisite for any long run,
   since these fix the blindness that hid the problem.
1. Step 2 (context slimming) — **done**; the primary fix. Re-measured: all timing-out units
   now complete.
2. Step 3 (byte-bounded prompt) — **done**; effort default moved to `medium`.
3. Compare a full unit at `medium` against the impermax `low` baseline, then
   re-baseline cost at deepseek rates and re-run the 10-unit pilot.

   **Measured.** Both runs `status=ok` on the same unit:

   | Effort | Turns | Duration | Deepseek cost | Crit/High findings |
   |---|---|---|---|---|
   | `low` | 11 | 573s | $0.041015 | 2 |
   | `medium` | 12 | 472s | $0.043524 | 3 |

   Medium was 19% faster and produced one extra High (`reinvest()` has no authorization
   check). The two arms' finding sets differ but overlap on the same-block/sentinel liquidation
   bypass, so this is a per-run variance observation, not evidence that higher effort causes
   deeper coverage: the route reports `per_turn_effort_active: null`, so `--effort` effectiveness
   stays **unverified**. Costs above are repriced at deepseek rates; both runs' stored
   `cost_usd` now reflect that.
4. Step 1 (caching) — verify per run from `cache_read_input_tokens`; not a blocker.
5. Step 6 (isolation) and Step 7 (preflight) before the full Tier 2 run.
6. Only then run Tier 2 in full and freeze results.

## 6. Files to touch

- `benchmarks/run_eval.py` — watchdog, cost accounting, context slimming, route facts.
- `benchmarks/recost.py` — reprice predictions written before the route-fact plumbing.
- `benchmarks/build_corpus.py` — split concatenated Etherscan blobs.
- `test/test_benchmarks.py` — tests for streamed cost sum, idle-timeout kill, blob splitting,
  route facts/capability, and envelope-wins-over-stream-sum cost selection.
