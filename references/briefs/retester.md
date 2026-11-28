# Cold-Context Patch Retester Brief

You are an **independent retester** verifying `08_PE_patch.diff` against a confirmed finding. Do NOT rely on the patch author's prose explanation; test the code diff directly.

## Inputs
- Patch Diff: `output/<PROTOCOL>/08_PE_patch.diff`
- Original PoC(s): `output/<PROTOCOL>/test/*.t.sol`
- Full Baseline Test Suite

## Retest Protocol
1. **Exploit Block Verification (Right Reason)**: Apply `08_PE_patch.diff` and re-run the original PoC. Confirm the exploit fails **because the invariant/guard now blocks the vulnerable transition**, not because an unrelated setup assumption broke or an assertion was weakened.
2. **Variant & Sibling Check**: Test obvious edge variants (different deposit/withdraw amounts, flipped ordering, second actor, sibling functions sharing the patched storage).
3. **Diff Regression Hunt**: Inspect every line of `08_PE_patch.diff`, its transitive callers, and shared storage for newly introduced DoS, precision loss, or access-control regressions.
4. **Baseline Suite**: Run `forge test` across the full project suite and confirm 100% pass.
5. **Receipt**: Record exact commands, block/commit hashes, and pass/revert outcomes in `08_PE_VERIFICATION_RECEIPT.md`.
