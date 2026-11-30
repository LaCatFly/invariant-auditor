# Verification — NEG-TWIN `c4-twin-2025-02-liquid-ron-mitigation`

Date: 2026-11-29
Related label: `benchmarks/labels/c4-twin-2025-02-liquid-ron-mitigation.json`
Source trees compared:

- Original: `benchmarks/.cache/repos/c4-2025-01-liquid-ron/src/LiquidRon.sol`
- Mitigated: `benchmarks/.cache/repos/c4-twin-2025-02-liquid-ron-mitigation__sponsor/src/LiquidRon.sol`

Arm B at `medium` (`benchmarks/results/pilot2_armB_medium`) raised two Highs on this unit,
scoring it `unadjudicated-FP`. Both claims were checked line by line against the two trees.

---

## Claim 1 — `totalAssets()` embeds a non-reconciled cached stake balance

**What the model reported:** `totalAssets()` = `super.totalAssets() + getTotalStaked() +
getTotalRewards() - operatorFeeAmount`, where `getTotalStaked()` returns a stored value mutated
only by operator calls and never reconciled to the real delegated balance.

**Verified in the mitigated tree:**

- `LiquidRon.sol:64` — `uint256 _getTotalStaked;`
- `:176` — `_getTotalStaked += harvestedAmount;`
- `:200` — `_getTotalStaked += total;`
- `:237` — `_getTotalStaked -= undelegatedAmount;`
- `:295-296` — `function getTotalStaked() public override view returns (uint256) { return _getTotalStaked; }`
- `:324` — `return super.totalAssets() + getTotalStaked() + getTotalRewards() - operatorFeeAmount;`
- `:481` — `_getTotalStakedInProxy()` is still defined but has **no caller** in `src/`.

Every mutation is inside an operator-gated path, so the cached value cannot move on a user
transaction between deposit and redeem. `_withdraw`/`_deposit` price at `totalAssets()`.

**But this cache is the mitigation.** The original tree reads staked balances live:

- `c4-2025-01-liquid-ron/src/LiquidRon.sol:262-271` — `getTotalStaked()` loops
  `_getTotalStakedInProxy()` over every proxy and consensus address on each call.

So the criticized code did not exist in the pre-mitigation tree and is not part of any
2025-01 disclosed finding. The staleness observation is factually correct about the current
tree; whether it is a real high-severity defect is a separate, unproven question (no
executable PoC, no exploitable path identified).

---

## Claim 2 — Withdrawal requests are irreversible and can be frozen

**What the model reported:** `requestWithdrawal` transfers shares to the vault and only
records a request; no user-callable cancel path exists; `redeem(epoch)` requires
`statusPerEpoch[_epoch] == FINALISED`, set only by the operator-gated
`finaliseRonRewardsForEpoch()`, which is `whenNotPaused`.

**Verified in both trees:**

- Mitigated `:417-426` `requestWithdrawal` — `_transfer(msg.sender, address(this), _shares)`
  with no refund branch.
- Mitigated `:278` `finaliseRonRewardsForEpoch() external onlyOperator whenNotPaused`.
- Mitigated `:442` `if (statusPerEpoch[_epoch] != WithdrawalStatus.FINALISED) revert`.
- `rg -ni "cancel|refund|rescind|abort"` returns **nothing** in either tree.
- Original `c4-2025-01-liquid-ron:348-357` has the same shape (no `receiver` field, no cancel).

The only change here is that the mitigation added `receiver` and
`updateReceiverForRequest()`, neither of which creates a cancellation or refund path.

---

## Consequence for measurement

Both claims are real statements about the code as it stands. Neither was closed by the
mitigation, and neither is a disclosed 2025-01 finding.

Fail-closed behaviour is correct and unchanged: the unit stays `unadjudicated-FP` until a
recorded adjudication says otherwise. This document records the evidence a human needs to
make that call; it does not make it.

Two distinct decisions remain, and they are not interchangeable:

1. **`plausible-new-bug`** — the finding is a genuine unknown defect the contest missed.
   Claim 1 is the candidate: the mitigation introduced with a different purpose.
2. **`out-of-scope`** — the finding is real but outside what the corpus measures. Claim 2
   fits this better: reverting `whenNotPaused` behaviour is a liveness property, not an
   asset-extraction path, and this corpus scores extraction.

Recording either one un-FPs the unit, which moves Arm B FPR from 2/5 to 1/5. That is why the
decision needs a recorded adjudication and not a rubric change.

---

## Verdicts (approved 2026-11-30)

Both decisions taken, and recorded in `benchmarks/adjudications/verdicts.json`:

- **Claim 1 → `plausible-new-bug`.** The cached `_getTotalStaked` is a mitigation-introduced
  unknown defect: factually true of the tree, not a disclosed 2025-01 finding, no PoC proven.
  This is the unit-level bucket.
- **Claim 2 → `out-of-scope`.** The withdrawal-request liveness issue is real in both trees
  but is not an asset-extraction path, which is what this corpus measures.

Unit-level bucket is `plausible-new-bug` (claim 1), so the unit is no longer a false positive.
Re-judging `pilot2_armB_medium` with `--adjudications benchmarks/adjudications/verdicts.json`
moves Arm B FPR from 2/5 to 1/5 (`clean-TN` 3, `plausible-new-bug` 1, `unadjudicated-FP` 1).

---

## Reproduction

```bash
diff -u benchmarks/.cache/repos/c4-2025-01-liquid-ron/src/LiquidRon.sol \
        benchmarks/.cache/repos/c4-twin-2025-02-liquid-ron-mitigation__sponsor/src/LiquidRon.sol
rg -n "_getTotalStaked|getTotalStaked" \
   benchmarks/.cache/repos/c4-twin-2025-02-liquid-ron-mitigation__sponsor/src/
rg -ni "cancel|refund|rescind|abort" \
   benchmarks/.cache/repos/c4-twin-2025-02-liquid-ron-mitigation__sponsor/src/LiquidRon.sol
```
