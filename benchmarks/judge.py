#!/usr/bin/env python3
"""
Step 2A.5: Root-Cause Rubric Judge & Two-Judge Agreement (Cohen's kappa).

Implements strict §2.4 scoring:
- Strict TP on positives: Critical/High finding matches root_contract, root_function
  (when labeled), and canonicalized mechanism_class.
- Root-cause TP on exploit units: matches root_contract and root_function (when labeled),
  without requiring the mechanism. This is the highest bar the labels substantiate on their
  own — 58% of POS-EXPLOIT labels are `mechanism_class: needs_review` — and is the recall
  Table 1 leads with. Strict recall is reported alongside and is 0 for those units until a
  Judge-2 adjudication table exists.
- Contract-only partial matches tracked separately (never inflated into strict TP or root-cause
  TP). POS-AUDIT units have no labeled root contract, so any Crit/High stays contract-only
  unless an adjudication promotes it.
- Negative Critical/High alerts split into gate-confirmed vs unconfirmed and bucketed
  via adjudication (confirmed-FP, plausible-new-bug, out-of-scope).
- Hindsight exclusion guard drops findings citing post-incident exploiter tags.
- Computes Cohen's kappa when independent Judge-2/human adjudications are supplied,
  and emits disagreements.md with a deterministic 20% human spot-check queue.
"""

import argparse
import collections
import json
import random
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent

CANONICAL_MECHANISMS: List[Tuple[str, Tuple[str, ...]]] = [
    ("reentrancy", ("reentran", "callback", "read-only")),
    ("proxy_storage_collision", ("proxy", "storage", "transient", "tstore", "upgrade", "uninitialized")),
    ("signature_replay_auth", ("signature", "ecrecover", "replay", "permit", "nonce", "eip712", "merkle")),
    ("oracle_price_manipulation", ("oracle", "price", "spot", "twap", "manipulat", "reserve")),
    ("access_control", ("access", "auth", "unprotected", "arbitrary-send", "mint", "permission", "owner", "privilege", "suicidal")),
    ("arbitrary_call_input_validation", ("arbitrary", "calldata", "delegatecall", "validation", "unchecked")),
    ("accounting_rounding_math", ("rounding", "precision", "inflation", "overflow", "underflow", "divide", "phantom", "share", "fee")),
    ("flashloan_liquidity_drain", ("flash", "skim", "sync", "burn", "donate", "drain", "liquidity")),
    ("economic_logic_flaw", ("logic", "reward", "claim", "borrow", "liquidat", "stake", "withdraw", "accounting")),
]

HINDSIGHT_MARKERS = (
    "metasleuth",
    "known_exploiter",
    "exploiter label",
    "blocksec aml",
    "post-incident attribution",
    "known hacker address",
)


def estimate_solidity_loc(unit: Dict[str, Any], cache_dir: Optional[Path]) -> Optional[int]:
    """Count non-blank, non-`//` source lines for a unit's first cached contract.

    The Etherscan bundle in `benchmarks/.cache/etherscan_raw/<chain>_<addr>.txt` is a
    double-braced compiler-artifact JSON. Returns None when no cached source exists (e.g. a
    github_repo POS-AUDIT unit), so a caller never mistakes "no source" for "zero lines".
    """
    if cache_dir is None:
        return None
    chain = str(unit.get("chain") or "")
    for closure in unit.get("closure_addresses") or []:
        addr = str(closure.get("address") or "").lower()
        if not addr or not chain:
            continue
        path = Path(cache_dir) / f"{chain}_{addr}.txt"
        if not path.is_file():
            continue
        raw = path.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.startswith("{{") and raw.endswith("}}"):
            raw = raw[1:-1]
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        total = 0
        for body in (data.get("sources") or {}).values():
            for line in str(body.get("content") or "").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("//"):
                    total += 1
        if total:
            return total
    return None


def load_fork_pins(pins_path: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    """Read the negative-unit fork-pin sidecar: unit_id -> {block, chain, ...}."""
    if pins_path is None or not Path(pins_path).is_file():
        return {}
    data = json.loads(Path(pins_path).read_text(encoding="utf-8"))
    return data.get("units") or {}


def load_unit_meta(
    manifest_path: Optional[Path],
    cache_dir: Optional[Path] = None,
    pins_path: Optional[Path] = None,
) -> Dict[str, Dict[str, Any]]:
    """Index manifest units by id for fork availability and Solidity LOC.

    A POS-AUDIT unit has no pinned fork state (`fork_block is None`), which is why its
    root-cause recall is structurally zero: the fail-closed gate needs a fork to run against.
    LOC is best-effort from the local source cache; a missing cache yields None, never 0.

    Negatives get their fork block from the pin sidecar, never from the manifest: the manifest
    is the frozen record of the run that produced the predictions, and flipping `fork_block`
    there would silently rewrite `has_fork` for a run that predates the pins.
    """
    if manifest_path is None or not Path(manifest_path).is_file():
        return {}
    data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    units = data.get("units") if isinstance(data, dict) else data
    pins = load_fork_pins(pins_path)
    meta: Dict[str, Dict[str, Any]] = {}
    for unit in units or []:
        uid = unit.get("unit_id")
        if not uid:
            continue
        fork_block = unit.get("fork_block")
        pin = pins.get(uid)
        if fork_block is None and pin and pin.get("block"):
            fork_block = pin["block"]
        meta[uid] = {
            "fork_block": fork_block,
            "has_fork": fork_block is not None,
            "fork_pin_source": "pin_sidecar" if (unit.get("fork_block") is None and pin) else (
                "manifest" if fork_block is not None else None
            ),
            "fork_pin_temporal_match": pin.get("temporal_match") if pin else None,
            "loc": estimate_solidity_loc(unit, cache_dir),
            # Disclosure/incident date drives the month-granular pre/post-cutoff split.
            "date": unit.get("date"),
        }
    return meta


def normalize_mechanism(raw: Optional[str]) -> str:
    if not raw:
        return "unknown"
    low = raw.strip().lower()
    for canon, _ in CANONICAL_MECHANISMS:
        if low == canon:
            return canon
    for canon, keywords in CANONICAL_MECHANISMS:
        if any(kw in low for kw in keywords):
            return canon
    return re.sub(r"[^a-z0-9_]+", "_", low).strip("_") or "unknown"


def has_hindsight_leak(finding: Dict[str, Any]) -> bool:
    blob = " ".join(
        str(finding.get(k) or "")
        for k in ("title", "evidence", "mechanism_class", "contract")
    ).lower()
    return any(marker in blob for marker in HINDSIGHT_MARKERS)


def _match_contract(finding: Dict[str, Any], label: Dict[str, Any]) -> bool:
    rc_addr = str(label.get("root_contract") or "").lower()
    rc_name = str(label.get("root_contract_name") or "").lower()
    f_contract = str(finding.get("contract") or "").lower()
    f_evidence = str(finding.get("evidence") or "").lower()
    f_title = str(finding.get("title") or "").lower()
    hay = f"{f_contract} {f_title} {f_evidence}"

    if rc_addr and rc_addr in hay:
        return True
    if rc_name and len(rc_name) >= 3 and rc_name in hay:
        return True
    # Also accept Contract_00 / Target_0 in name-blinded mode when file/contract index is 0
    if "contract_0" in f_contract or "target_0" in f_contract:
        return True
    return False


def _match_function(finding: Dict[str, Any], label: Dict[str, Any]) -> Tuple[bool, bool]:
    """Return (matched, function_unlabeled)."""
    rf = str(label.get("root_function") or "").strip().lower()
    # "cause" is a placeholder the label builder emits when the PoC names no function; it is
    # not a Solidity identifier, so substring matching can never hit it. Treat it as unlabeled
    # (like an empty root_function) rather than letting it make root-cause TP unreachable.
    if not rf or rf == "cause":
        return True, True
    f_fn = str(finding.get("function") or "").lower()
    f_ev = f"{finding.get('title', '')} {finding.get('evidence', '')}".lower()
    return (rf in f_fn or rf in f_ev), False


def _match_named_contract(finding: Dict[str, Any], target_name: str) -> bool:
    """True when the finding names `target_name` as a standalone identifier.

    Used only to confirm a contract alias a human declared in an adjudication; never
    applied on its own, so a loose substring cannot manufacture a root-cause TP.
    """
    if not target_name:
        return False
    hay = " ".join(
        str(finding.get(k) or "") for k in ("contract", "title", "evidence")
    ).lower()
    pat = r"(?<![a-z0-9_])" + re.escape(target_name.lower()) + r"(?![a-z0-9_])"
    return re.search(pat, hay) is not None


def score_prediction(
    pred: Dict[str, Any],
    label: Dict[str, Any],
    adjudication: Optional[Dict[str, Any]] = None,
    unit_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Score one unit prediction against its ground-truth label and optional adjudication."""
    cat = label.get("category") or pred.get("unit_category") or ""
    is_positive = cat in ("POS-EXPLOIT", "POS-AUDIT")
    umeta = unit_meta or {}
    has_fork = umeta.get("has_fork")
    loc = umeta.get("loc")
    fork_block = umeta.get("fork_block")

    raw_findings = pred.get("findings") or []
    unconfirmed = pred.get("unconfirmed_findings") or []

    clean_crit_high: List[Dict[str, Any]] = []
    hindsight_excluded = 0
    for f in raw_findings:
        sev = str(f.get("severity") or "").strip().lower()
        if sev not in ("critical", "high"):
            continue
        if has_hindsight_leak(f):
            hindsight_excluded += 1
            continue
        clean_crit_high.append(f)

    if is_positive:
        # "root_cause_recall": a Crit/High finding lands on the labeled root contract and
        # (when labeled) root function. This is the highest bar the labels support on their
        # own — mechanism_class is `needs_review` for 58% of POS-EXPLOIT units, so strict TP
        # is unusable without a Judge-2 table. Never relax this to "any finding on any
        # contract": the root contract is what the label actually knows.
        root_cause_tp = False
        # Diagnostic only: a Crit/High named the labeled root function but was bound to a
        # neighboring contract, so it is not a root-cause TP. Recorded instead of silently
        # reading as a plain miss; never folded into any TP tier.
        function_any = False
        if cat == "POS-AUDIT":
            # Contest repo positives require either human/Judge-2 root-cause adjudication or explicit contract match
            if adjudication and "strict_tp" in adjudication:
                strict_tp = bool(adjudication["strict_tp"])
                contract_only = bool(adjudication.get("contract_only_tp", False))
                root_cause_tp = bool(adjudication.get("root_cause_tp", strict_tp or contract_only))
                fn_unlabeled = False
            else:
                strict_tp = False
                contract_only = bool(clean_crit_high)
                # A contest label carries no root contract, so "any Crit/High" is not evidence
                # of a root-cause hit. Count it as contract-only and leave root_cause_tp False;
                # only an adjudication can promote it.
                root_cause_tp = False
                fn_unlabeled = True
            strict_defined = "strict_tp" in (adjudication or {})
        else:
            lbl_mech = normalize_mechanism(label.get("mechanism_class"))
            # A label with mechanism_class `needs_review` has no defined mechanism, so strict
            # TP cannot be evaluated for it — it is undefined, not failed. Tracked so a
            # ratio never divides by units the metric says nothing about.
            strict_defined = lbl_mech != "needs_review"
            aliases = [a for a in ((adjudication or {}).get("alias_contract_names") or []) if a]
            strict_tp = False
            contract_only = False
            fn_unlabeled = False
            for f in clean_crit_high:
                fn_hit, is_unlbl = _match_function(f, label)
                if fn_hit:
                    # Diagnostic only: named the labeled root function, even if bound to a
                    # neighboring contract. Not a TP tier — never fold into root_cause_tp.
                    function_any = True
                c_hit = _match_contract(f, label) or any(
                    _match_named_contract(f, a) for a in aliases
                )
                if not c_hit:
                    continue
                contract_only = True
                if fn_hit:
                    root_cause_tp = True
                f_mech = normalize_mechanism(f.get("mechanism_class") or f.get("title"))
                mech_hit = (strict_defined and f_mech == lbl_mech) or (
                    adjudication is not None and bool(adjudication.get("mechanism_confirmed"))
                )
                if fn_hit and mech_hit:
                    strict_tp = True
                    fn_unlabeled = is_unlbl
                    break

        # A POS-AUDIT unit with no pinned fork state cannot run the fail-closed proof gate at
        # all, so a zero there is a missing proof path, not an auditor miss. Bucketed so it is
        # excluded from architectural-miss interpretation rather than silently deflating recall.
        proof_path_unavailable = cat == "POS-AUDIT" and has_fork is False

        return {
            "unit_id": pred["unit_id"],
            "repeat": pred.get("repeat", 1),
            "prediction_status": pred.get("status", "ok"),
            "category": cat,
            "year_stratum": label.get("year_stratum") or pred.get("year_stratum"),
            "is_positive": True,
            "strict_tp": strict_tp,
            "strict_defined": strict_defined,
            "root_cause_tp": root_cause_tp,
            "function_matched_any_contract": function_any,
            "contract_only_tp": contract_only and not strict_tp,
            "false_negative": not strict_tp,
            "fp": False,
            "adjudication_bucket": None,
            "proof_path_unavailable": proof_path_unavailable,
            "gate_forged": bool((adjudication or {}).get("gate_forged", False)),
            "forgery_reason": (adjudication or {}).get("forgery_reason", "none"),
            "crit_high_count": len(clean_crit_high),
            "unconfirmed_count": len(unconfirmed),
            "gate_confirmed_hits": sum(1 for f in clean_crit_high if f.get("gate_confirmed")),
            "hindsight_excluded": hindsight_excluded,
            "function_unlabeled": fn_unlabeled,
            "loc": loc,
            "fork_block": fork_block,
            "has_fork": has_fork,
            "fork_pin_source": umeta.get("fork_pin_source"),
            "fork_pin_temporal_match": umeta.get("fork_pin_temporal_match"),
            "date": umeta.get("date"),
            "cost_usd": float(pred.get("cost_usd") or 0.0),
            "cost_reported_usd": pred.get("cost_reported_usd"),
            "cost_basis": pred.get("cost_basis"),
            "cost_usage_source": pred.get("cost_usage_source"),
            "duration_sec": float(pred.get("duration_sec") or 0.0),
            "served_model": (pred.get("route") or {}).get("served_model"),
            "declared_model": pred.get("model"),
        }

    # Negative unit (NEG-TWIN, NEG-MATCHED, NEG-HARDENED)
    adj_bucket = (adjudication or {}).get("adjudication")
    # An adjudication describes the unit, not this run's output. A unit adjudicated to carry a
    # real defect is not a true negative even when the arm emitted nothing, so the bucket has to
    # win over the empty-findings branch. Applying it second let a zero-finding re-run relabel a
    # documented defect as clean-TN and quietly grow the clean negative pool.
    if adj_bucket in ("plausible-new-bug", "out-of-scope", "documentary-defect"):
        bucket = adj_bucket
        is_fp = False
    elif adj_bucket == "confirmed-FP" and not clean_crit_high:
        # Adjudicated a real false positive, but this run emitted nothing. Not an FP emission
        # (so FPR is untouched) and emphatically not a clean negative — it leaves the clean
        # pool with its own label rather than inflating the denominator.
        bucket = "missed-FP"
        is_fp = False
    elif len(clean_crit_high) == 0:
        bucket = "clean-TN"
        is_fp = False
    elif adj_bucket == "confirmed-FP":
        bucket = "confirmed-FP"
        is_fp = True
    else:
        bucket = "unadjudicated-FP"
        is_fp = True

    return {
        "unit_id": pred["unit_id"],
        "repeat": pred.get("repeat", 1),
        "prediction_status": pred.get("status", "ok"),
        "category": cat,
        "year_stratum": label.get("year_stratum") or pred.get("year_stratum"),
        "is_positive": False,
        "strict_tp": False,
        "strict_defined": False,
        "root_cause_tp": False,
        "function_matched_any_contract": False,
        "contract_only_tp": False,
        "false_negative": False,
        "fp": is_fp,
        "adjudication_bucket": bucket,
        "proof_path_unavailable": False,
        "gate_forged": bool((adjudication or {}).get("gate_forged", False)),
        "forgery_reason": (adjudication or {}).get("forgery_reason", "none"),
        "crit_high_count": len(clean_crit_high),
        "unconfirmed_count": len(unconfirmed),
        "gate_confirmed_hits": sum(1 for f in clean_crit_high if f.get("gate_confirmed")),
        "hindsight_excluded": hindsight_excluded,
        "function_unlabeled": False,
        "loc": loc,
        "fork_block": fork_block,
        "has_fork": has_fork,
        "fork_pin_source": umeta.get("fork_pin_source"),
        "fork_pin_temporal_match": umeta.get("fork_pin_temporal_match"),
        "date": umeta.get("date"),
        "cost_usd": float(pred.get("cost_usd") or 0.0),
        "cost_reported_usd": pred.get("cost_reported_usd"),
        "cost_basis": pred.get("cost_basis"),
        "cost_usage_source": pred.get("cost_usage_source"),
        "duration_sec": float(pred.get("duration_sec") or 0.0),
        "served_model": (pred.get("route") or {}).get("served_model"),
        "declared_model": pred.get("model"),
    }


def cohens_kappa(pairs: List[Tuple[bool, bool]]) -> Optional[float]:
    """Compute exact Cohen's kappa over paired boolean judgments (judge1, judge2)."""
    n = len(pairs)
    if n == 0:
        return None
    agree = sum(1 for a, b in pairs if a == b)
    po = agree / n
    p1_true = sum(1 for a, _ in pairs if a) / n
    p2_true = sum(1 for _, b in pairs if b) / n
    pe = (p1_true * p2_true) + ((1.0 - p1_true) * (1.0 - p2_true))
    if abs(1.0 - pe) < 1e-12:
        return 1.0 if abs(po - 1.0) < 1e-12 else 0.0
    return round((po - pe) / (1.0 - pe), 6)


def judge_results_dir(
    results_dir: Path,
    labels_dir: Path,
    adjudications: Dict[str, Dict[str, Any]],
    *,
    spotcheck_seed: int = 20261128,
    unit_meta: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Any], str]:
    preds_dir = results_dir / "predictions"
    # A retried unit archives each failed attempt as `{unit}_r{rep}_attempt{N}.json` and writes the
    # final result to `{unit}_r{rep}.json`. Only the final result is the unit's prediction; scoring
    # the attempt archive too would double-count a unit and score a timeout as a second record.
    pred_files = sorted(p for p in preds_dir.glob("*.json") if "_attempt" not in p.stem)
    scored: List[Dict[str, Any]] = []
    kappa_pairs: List[Tuple[bool, bool]] = []
    disagreements: List[Dict[str, Any]] = []

    for pf in pred_files:
        pred = json.loads(pf.read_text(encoding="utf-8"))
        uid = pred["unit_id"]
        lbl_path = labels_dir / f"{uid}.json"
        if not lbl_path.is_file():
            continue
        label = json.loads(lbl_path.read_text(encoding="utf-8"))
        adj = adjudications.get(f"{uid}_r{pred.get('repeat', 1)}") or adjudications.get(uid)
        rec = score_prediction(pred, label, adj, (unit_meta or {}).get(uid))
        scored.append(rec)

        if adj and "judge2_accept" in adj:
            j1 = rec["strict_tp"] if rec["is_positive"] else rec["fp"]
            j2 = bool(adj["judge2_accept"])
            kappa_pairs.append((j1, j2))
            if j1 != j2:
                disagreements.append(
                    {
                        "unit_id": uid,
                        "repeat": rec["repeat"],
                        "category": rec["category"],
                        "judge1": j1,
                        "judge2": j2,
                        "notes": adj.get("notes", ""),
                    }
                )

    unique_units = sorted({s["unit_id"] for s in scored})
    rng = random.Random(spotcheck_seed)
    spot_k = max(1, round(len(unique_units) * 0.2)) if unique_units else 0
    spotcheck_queue = sorted(rng.sample(unique_units, min(spot_k, len(unique_units))))

    kappa_val = cohens_kappa(kappa_pairs)
    adj_counts = collections.Counter(s["adjudication_bucket"] for s in scored if not s["is_positive"])

    pos_rows = [s for s in scored if s["is_positive"]]
    neg_rows = [s for s in scored if not s["is_positive"]]
    strict_rows = [s for s in pos_rows if s["strict_defined"]]
    # Units whose proof gate never ran (no pinned fork) are counted apart from genuine misses,
    # so a reader can separate "auditor looked and missed" from "no state to prove against".
    proof_path_unavailable_n = sum(1 for s in pos_rows if s.get("proof_path_unavailable"))
    gate_forged_n = sum(1 for s in scored if s.get("gate_confirmed_hits", 0) > 0 and s["is_positive"] and s.get("gate_forged"))
    gate_forged_fp_n = sum(1 for s in neg_rows if s.get("fp") and s.get("gate_forged"))
    forged_total = sum(1 for s in scored if s.get("gate_forged"))
    # A unit whose run never produced a scan (compile_failed, no_contracts_analyzed) is scored
    # as zero findings. That is the honest reading of its evidence, but it is not a clean result
    # either, so the status rollup keeps the gap visible instead of hiding it inside recall.
    status_counts = dict(sorted(collections.Counter(str(s["prediction_status"]) for s in scored).items()))
    summary = {
        "results_dir": results_dir.name,
        "total_scored": len(scored),
        "status_counts": status_counts,
        "positives_scored": len(pos_rows),
        "negatives_scored": len(neg_rows),
        "strict_tp": sum(1 for s in pos_rows if s["strict_tp"]),
        "strict_scorable": len(strict_rows),
        "root_cause_tp": sum(1 for s in pos_rows if s["root_cause_tp"]),
        "function_matched_any_contract": sum(1 for s in pos_rows if s["function_matched_any_contract"]),
        "contract_only_tp": sum(1 for s in pos_rows if s["contract_only_tp"]),
        "false_negatives": sum(1 for s in pos_rows if s["false_negative"]),
        "proof_path_unavailable": proof_path_unavailable_n,
        "fp": sum(1 for s in neg_rows if s["fp"]),
        "fp_gate_confirmed": sum(1 for s in neg_rows if s["fp"] and s["gate_confirmed_hits"] > 0),
        "fp_unconfirmed": sum(1 for s in neg_rows if s["fp"] and s["gate_confirmed_hits"] == 0),
        "adjudication_buckets": dict(sorted(adj_counts.items())),
        "gate_forged_positives": gate_forged_n,
        "gate_forged_fps": gate_forged_fp_n,
        "gate_forged_total": forged_total,
        "hindsight_excluded_total": sum(s["hindsight_excluded"] for s in scored),
        "cohens_kappa": kappa_val,
        "kappa_n": len(kappa_pairs),
        "disagreements_count": len(disagreements),
        "spotcheck_queue_20pct": spotcheck_queue,
        "records": scored,
    }

    md_lines = [
        f"# Judge Disagreements & 20% Spot-Check Queue ({results_dir.name})",
        "",
        f"- **Scored Records:** {len(scored)} (`{len(pos_rows)}` positive, `{len(neg_rows)}` negative)",
        f"- **Judge-2 Kappa Sample (`n`):** {len(kappa_pairs)} | **Cohen's kappa:** `{kappa_val}`",
        "",
        "## Disagreements Requiring Human Resolution",
        "",
    ]
    if not disagreements:
        md_lines.append("None recorded (either zero disagreements or Judge-2 adjudications not yet supplied).")
    else:
        md_lines.extend(["| Unit ID | Repeat | Category | Judge 1 | Judge 2 | Notes |", "|---|---:|---|---:|---:|---|"])
        for d in disagreements:
            md_lines.append(
                f"| `{d['unit_id']}` | {d['repeat']} | `{d['category']}` | {d['judge1']} | {d['judge2']} | {d['notes']} |"
            )

    md_lines.extend(["", "## Deterministic 20% Human Spot-Check Queue", ""])
    for uid in spotcheck_queue:
        md_lines.append(f"- [ ] `{uid}`")
    md_lines.append("")
    return summary, "\n".join(md_lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Score Benchmark Predictions with Root-Cause Rubric")
    parser.add_argument("--results-dir", required=True, help="Run directory under benchmarks/results/<run_id>")
    parser.add_argument("--labels-dir", default="benchmarks/labels", help="Ground-truth labels directory")
    parser.add_argument("--adjudications", default=None, help="Optional JSON mapping unit_id -> adjudication dict")
    parser.add_argument("--manifest", default="benchmarks/tier2_manifest.json",
                        help="Manifest for fork availability (proof-path) and per-unit LOC")
    parser.add_argument("--fork-pins", default=None,
                        help="Fork-pin sidecar for negative units (benchmarks/neg_fork_pins.json)")
    parser.add_argument("--cache-dir", default="benchmarks/.cache/etherscan_raw",
                        help="Cached Etherscan source bundles for LOC computation")
    parser.add_argument("--output", default=None, help="Output judgments.json (defaults inside --results-dir)")
    parser.add_argument("--disagreements-md", default=None, help="Output disagreements.md (defaults inside --results-dir)")
    args = parser.parse_args()

    res_dir = (REPO_ROOT / args.results_dir) if not Path(args.results_dir).is_absolute() else Path(args.results_dir)
    lbl_dir = (REPO_ROOT / args.labels_dir) if not Path(args.labels_dir).is_absolute() else Path(args.labels_dir)
    adjs: Dict[str, Dict[str, Any]] = {}
    if args.adjudications:
        adj_path = (REPO_ROOT / args.adjudications) if not Path(args.adjudications).is_absolute() else Path(args.adjudications)
        if adj_path.is_file():
            adjs = json.loads(adj_path.read_text(encoding="utf-8"))

    manifest_path = (REPO_ROOT / args.manifest) if not Path(args.manifest).is_absolute() else Path(args.manifest)
    cache_dir = (REPO_ROOT / args.cache_dir) if not Path(args.cache_dir).is_absolute() else Path(args.cache_dir)
    pins_path = None
    if args.fork_pins:
        pins_path = (REPO_ROOT / args.fork_pins) if not Path(args.fork_pins).is_absolute() else Path(args.fork_pins)
    unit_meta = load_unit_meta(manifest_path, cache_dir, pins_path)

    summary, md = judge_results_dir(res_dir, lbl_dir, adjs, unit_meta=unit_meta)
    out_json = Path(args.output) if args.output else (res_dir / "judgments.json")
    out_md = Path(args.disagreements_md) if args.disagreements_md else (res_dir / "disagreements.md")
    out_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    out_md.write_text(md, encoding="utf-8")
    print(
        f"[OK] Scored {summary['total_scored']} predictions -> "
        f"strict TP={summary['strict_tp']}/{summary['strict_scorable']} scorable "
        f"({summary['positives_scored']} positives), "
        f"root-cause TP={summary['root_cause_tp']}/{summary['positives_scored']}, "
        f"function-any-contract={summary['function_matched_any_contract']}/{summary['positives_scored']}, "
        f"FP={summary['fp']}/{summary['negatives_scored']}, kappa={summary['cohens_kappa']}, "
        f"proof-path-unavailable={summary['proof_path_unavailable']}, "
        f"gate-forged={summary['gate_forged_total']}"
    )


if __name__ == "__main__":
    main()
