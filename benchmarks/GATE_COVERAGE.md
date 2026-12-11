# The Proof Gate Is Structurally Unenforceable on the FP Pool

Status: finding note, 2026-12-11
Branch: `feat/phase2-benchmark-corpus`
Evidence: `summary_full120.json`, `tier2_manifest.json`, both `judgments.json`

---

## Claim

Arm D's fail-closed Foundry gate ("no executable balance-extraction receipt → not
Critical/High") is the mechanism this benchmark credits for the FPR collapse. But the corpus
makes that gate **unverifiable on every negative unit**: no negative has a pinned fork block,
so no negative can ever produce a real-state receipt. Whatever Arm D asserts about a negative
is, by construction, not gate-checked against chain state.

## Evidence

Fork availability, by category (`tier2_manifest.json`):

| Category | fork_block present |
|---|---:|
| POS-EXPLOIT | **45 / 45** |
| POS-AUDIT | 0 / 15 |
| NEG-TWIN | 0 / 10 |
| NEG-MATCHED | 0 / 40 |
| NEG-HARDENED | 0 / 10 |

Every positive the gate is supposed to protect has a fork. Every negative — the entire set the
FPR is computed on — has none.

Consequence in the scored runs:

| | Arm A | Arm D |
|---|---:|---:|
| negatives scored | 60 | 60 |
| negatives with `has_fork` | 0 | 0 |
| negatives claiming `gate_confirmed_hits > 0` | 0 | **7** |
| negatives with `proof_path_unavailable` | 0 | 0 |

Arm D reports 7 negatives where the model marked a finding `gate_confirmed: true`. None of those
7 can be a real fork receipt — there is no fork to run against. They are the model's
self-report, and the harness has no way to falsify them on a negative.

The one negative we chased to ground proves the point and its limit. `matched-dl-lagoon-arbitrum`
had no cached PoC, so the earlier verdict was "held". We built one
(`test/PoC.t.sol`, 2 tests: exploit + negative control) and it **passes**: first-settlement
`_totalAssets + 1 - managementFees` underflows when `managementRate > ~178bps` at current
timestamps. The bug is real. It is also dormant on the deployed vault (`feeRates()=(100,2000)`,
`lastFeeTime` already set), so it is a confirmed FP for *this* deployment. That entire
determination required an out-of-tree PoC harness we wrote by hand — the benchmark's own gate
could not reach it, because the unit ships with `fork_block: null`.

## Why this matters for the paper

It reframes the contribution, honestly:

1. **The FPR number is still valid** — 1/60 (D) vs 37/60 (A) is a real difference in what the
   two arms *emit*. Arm A emits 37 wrong findings; Arm D emits 1.

2. **But "the gate caused it" is not demonstrated by the negatives.** The gate demonstrably
   operates on the 45 POS-EXPLOIT units. On the 60 negatives it is a prompt-level instruction,
   not an executed check. A reviewer who reads the manifest will see `0/60` fork coverage and ask
   exactly this. Better to state it first.

3. **The honest headline is structural, not causal**: the corpus has no negative with pinned
   state, so a fail-closed gate cannot be *validated* on false positives — only *asserted*.
   That is a property of the corpus design, and it is the thing to fix next.

## What would close it

Pick one, in increasing cost:

- **Report it (free).** Add a "Gate coverage" row to Table 1: `fork_block` present on
  `45/45` positives, `0/60` negatives. Label the negative FPR as "gate-asserted, not
  gate-verified". No new runs.
- **Pin a negative subset (moderate).** Give ~10 NEG-MATCHED units a `fork_block` at their
  audit date and re-run Arm D on just those. Then the FPR *is* gate-checked on real state, and
  the 7 self-reported gate hits get falsified or confirmed against chain.
- **Both.** Cheap to do the first now; the second is the reviewer-proof version.

## Non-claims

- This does **not** say Arm D's findings are fabricated. Its 7 gate hits on negatives may be
  genuine defects (lagoon's was). The point is the harness can't tell, and neither can a reader.
- This does **not** invalidate the positive-side gate. 45/45 positives are fork-pinned.
- The lagoon PoC is not a corpus unit fix — it is a one-off local harness at
  `benchmarks/.cache/workspaces/matched-dl-lagoon-arbitrum__D/test/PoC.t.sol` that is not part
  of the committed run (the run predates it).
