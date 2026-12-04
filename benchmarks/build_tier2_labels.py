#!/usr/bin/env python3
"""
Step 2A.3: Stratified 60+60 Tier 2 Manifest & Root-Cause Label Generator.

Samples 60 positives (45 POS-EXPLOIT stratified 15/15/15 across 2024/2025/2026
and proportionally by chain; 15 POS-AUDIT prioritizing paired twin contests) and
60 negatives (10 NEG-TWIN + 10 NEG-HARDENED + 40 NEG-MATCHED across eth/bsc/base/arbitrum)
strictly from unseen (seen_by_authors == false) corpus units using a fixed seed.

Outputs:
- benchmarks/tier2_manifest.json
- benchmarks/labels/<unit_id>.json
- benchmarks/labels/index.json
"""

import argparse
import collections
import datetime
import json
import random
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SEED = 20261128

MECHANISM_RULES: List[Tuple[str, Tuple[str, ...]]] = [
    ("reentrancy", ("reentran", "read-only", "onerc721received", "swapcallback", "flashloancallback")),
    ("proxy_storage_collision", ("storage collision", "transient storage", "tstore", "tload", "delegatecall", "upgrade")),
    ("signature_replay_auth", ("signature", "ecrecover", "replay", "permit", "nonce", "eip712", "merkle")),
    ("oracle_price_manipulation", ("oracle", "price manipulation", "spot price", "twap", "getreserves", "manipulat")),
    ("access_control", ("access control", "unprotected", "onlyowner", "missing check", "unauthorized", "public function", "arbitrary mint", "initializer", "privilege")),
    ("arbitrary_call_input_validation", ("arbitrary call", "calldata", "input validation", "unvalidated", "unchecked parameter")),
    ("accounting_rounding_math", ("rounding", "precision", "first depositor", "inflation", "overflow", "underflow", "phantom", "fee", "sum(shares)")),
    ("flashloan_liquidity_drain", ("skim(", "sync(", "burn(", "donate", "flashloan", "flash loan")),
    ("economic_logic_flaw", ("reward", "claim", "borrow", "liquidat", "stake", "withdraw", "logic")),
]

IGNORED_FN_NAMES = {
    "setup",
    "testexploit",
    "approve",
    "transfer",
    "transferfrom",
    "balanceof",
    "deposit",
    "withdraw",
    "createselectfork",
    "deal",
    "label",
    "expectrevert",
    "prank",
    "roll",
    "warp",
}


def _proportional_counts(bucket_sizes: Dict[str, int], target: int) -> Dict[str, int]:
    total = sum(bucket_sizes.values())
    if total == 0 or target <= 0:
        return {k: 0 for k in bucket_sizes}
    exact = {k: (target * sz / total) for k, sz in bucket_sizes.items()}
    floors = {k: int(v) for k, v in exact.items()}
    rem = target - sum(floors.values())
    # Largest remainder tie-broken deterministically by bucket name
    order = sorted(bucket_sizes.keys(), key=lambda k: (-(exact[k] - floors[k]), k))
    for k in order[:rem]:
        if floors[k] < bucket_sizes[k]:
            floors[k] += 1
    return floors


def sample_tier2_units(corpus: Dict[str, Any], seed: int = DEFAULT_SEED) -> List[Dict[str, Any]]:
    """Deterministically sample 60 unseen positives and 60 unseen negatives."""
    units = [u for u in corpus.get("units", []) if not u.get("seen_by_authors", False)]
    by_id = {u["unit_id"]: u for u in units}

    # 1. 45 POS-EXPLOIT: 15 per year (2024, 2025, 2026), proportional across chains
    pos_exploits = [u for u in units if u["category"] == "POS-EXPLOIT"]
    selected_pos_exploit: List[Dict[str, Any]] = []
    for yr_idx, year in enumerate(("2024", "2025", "2026")):
        yr_pool = sorted([u for u in pos_exploits if u["year_stratum"] == year], key=lambda x: x["unit_id"])
        buckets: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        for u in yr_pool:
            ch = u["chain"] if u["chain"] in {"eth", "bsc", "base", "arbitrum"} else "other"
            buckets[ch].append(u)
        counts = _proportional_counts({k: len(v) for k, v in buckets.items()}, 15)
        rng = random.Random(seed + yr_idx * 17)
        for bucket_name in sorted(buckets.keys()):
            items = list(buckets[bucket_name])
            rng.shuffle(items)
            selected_pos_exploit.extend(items[: counts[bucket_name]])

    # 2. 10 NEG-TWIN + their 10 paired POS-AUDIT + 5 extra POS-AUDIT
    neg_twins = sorted([u for u in units if u["category"] == "NEG-TWIN"], key=lambda x: x["unit_id"])
    paired_audit_ids = [u["ground_truth"]["paired_unit_id"] for u in neg_twins]
    selected_pos_audit: List[Dict[str, Any]] = [by_id[pid] for pid in paired_audit_ids if pid in by_id]
    paired_set = {u["unit_id"] for u in selected_pos_audit}

    extra_audit_pool = sorted(
        [u for u in units if u["category"] == "POS-AUDIT" and u["unit_id"] not in paired_set],
        key=lambda x: (-(int(x["year_stratum"])), x["unit_id"]),
    )
    # Include the latest 2026 unseen audit plus seeded draws from 2025/2024
    rng_audit = random.Random(seed + 101)
    aud_2026 = [u for u in extra_audit_pool if u["year_stratum"] == "2026"]
    aud_rest = [u for u in extra_audit_pool if u["year_stratum"] != "2026"]
    rng_audit.shuffle(aud_rest)
    needed_audit = 15 - len(selected_pos_audit)
    selected_pos_audit.extend((aud_2026 + aud_rest)[:needed_audit])

    # 3. 10 NEG-HARDENED
    neg_hardened = sorted([u for u in units if u["category"] == "NEG-HARDENED"], key=lambda x: x["unit_id"])

    # 4. 40 NEG-MATCHED: keep all bsc/base/arbitrum + seeded 17 from eth
    neg_matched = [u for u in units if u["category"] == "NEG-MATCHED"]
    non_eth_matched = sorted([u for u in neg_matched if u["chain"] != "eth"], key=lambda x: x["unit_id"])
    eth_matched = sorted([u for u in neg_matched if u["chain"] == "eth"], key=lambda x: x["unit_id"])
    rng_eth = random.Random(seed + 202)
    rng_eth.shuffle(eth_matched)
    selected_neg_matched = non_eth_matched + eth_matched[: (40 - len(non_eth_matched))]

    # Assign in_pilot (5 positives + 5 negatives = 10 balanced units)
    pilot_ids = set()
    # 3 POS-EXPLOIT (one per year, preferring distinct chains)
    used_pilot_chains = set()
    for year in ("2024", "2025", "2026"):
        cand = [u for u in selected_pos_exploit if u["year_stratum"] == year and u["chain"] not in used_pilot_chains]
        pick = cand[0] if cand else next(u for u in selected_pos_exploit if u["year_stratum"] == year)
        pilot_ids.add(pick["unit_id"])
        used_pilot_chains.add(pick["chain"])
    # 2 paired POS-AUDIT + their 2 NEG-TWIN
    for twin in neg_twins[:2]:
        pilot_ids.add(twin["unit_id"])
        pilot_ids.add(twin["ground_truth"]["paired_unit_id"])
    # 2 NEG-MATCHED (1 eth + 1 non-eth)
    pilot_ids.add(next(u["unit_id"] for u in selected_neg_matched if u["chain"] == "eth"))
    pilot_ids.add(next(u["unit_id"] for u in selected_neg_matched if u["chain"] != "eth"))
    # 1 NEG-HARDENED
    pilot_ids.add(neg_hardened[0]["unit_id"])

    # Assign in_portability_subset (exact 20 units = 10+ / 10-, strict superset of pilot)
    port_ids = set(pilot_ids)
    # Top up POS-EXPLOIT from 3 -> 7 (at least 2 from each year 2024/2025/2026)
    for year in ("2024", "2025", "2026"):
        yr_items = [u for u in selected_pos_exploit if u["year_stratum"] == year and u["unit_id"] not in port_ids]
        port_ids.add(yr_items[0]["unit_id"])
    extra_exp = [u for u in selected_pos_exploit if u["unit_id"] not in port_ids]
    port_ids.add(extra_exp[0]["unit_id"])  # now 7 POS-EXPLOIT
    # Top up POS-AUDIT + NEG-TWIN from 2 -> 3 pairs (now 10 positives total: 7 + 3)
    port_ids.add(neg_twins[2]["unit_id"])
    port_ids.add(neg_twins[2]["ground_truth"]["paired_unit_id"])
    # Top up NEG-MATCHED from 2 -> 5 across chains (arbitrum, base, bsc, eth)
    port_chains_covered = {
        u["chain"] for u in selected_neg_matched if u["unit_id"] in port_ids
    }
    for ch in ("bsc", "arbitrum", "base", "eth"):
        if sum(1 for u in selected_neg_matched if u["unit_id"] in port_ids) >= 5:
            break
        if ch not in port_chains_covered:
            cand = next((u for u in selected_neg_matched if u["chain"] == ch and u["unit_id"] not in port_ids), None)
            if cand:
                port_ids.add(cand["unit_id"])
                port_chains_covered.add(ch)
    for u in selected_neg_matched:
        if sum(1 for x in selected_neg_matched if x["unit_id"] in port_ids) >= 5:
            break
        if u["unit_id"] not in port_ids:
            port_ids.add(u["unit_id"])
    # Top up NEG-HARDENED from 1 -> 2 (now 10 negatives total: 3 + 5 + 2)
    port_ids.add(neg_hardened[1]["unit_id"])

    all_selected = selected_pos_exploit + selected_pos_audit + neg_twins + selected_neg_matched + neg_hardened
    enriched: List[Dict[str, Any]] = []
    for u in all_selected:
        copy_u = dict(u)
        copy_u["tier"] = "tier2"
        copy_u["in_pilot"] = copy_u["unit_id"] in pilot_ids
        copy_u["in_portability_subset"] = copy_u["unit_id"] in port_ids
        enriched.append(copy_u)
    return enriched


def classify_mechanism(text: str) -> str:
    low = text.lower()
    for mech, keywords in MECHANISM_RULES:
        if any(kw in low for kw in keywords):
            return mech
    return "needs_review"


def classify_proof_class(text: str) -> str:
    low = text.lower()
    if any(k in low for k in ("freeze", "dos", "denial of service", "locked permanently", "stuck")):
        return "LIVENESS_FREEZE"
    if any(k in low for k in ("insolv", "undercollateral", "backing <")):
        return "SOLVENCY_OR_INVARIANT_BREAK"
    if any(k in low for k in ("admin key", "compromised owner", "privileged", "private key leak")):
        return "PRIVILEGED_BLAST_RADIUS"
    return "PROFIT_EXTRACTION"


def _sanitize_excerpt(lines: List[str]) -> str:
    joined = " ".join(line.strip().lstrip("/").lstrip("*").strip() for line in lines)
    joined = re.sub(r"/(Users|home)/[^\s]+", "<PATH>", joined)
    joined = re.sub(r"\s+", " ", joined).strip()
    return joined[:400]


def extract_root_function(poc_text: str, comment_lines: List[str]) -> Optional[str]:
    # Priority 1: explicit function reference in root-cause / reason comments
    for line in comment_lines:
        if re.search(r"(?i)(root\s*cause|reason|vuln|bug|flaw|exploit|via)", line):
            for fn in re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]{2,})\s*\(", line):
                if fn.lower() not in IGNORED_FN_NAMES:
                    return fn
    # Priority 2: interface declarations of victim contract methods
    in_iface = False
    for line in poc_text.splitlines():
        st = line.strip()
        if st.startswith("interface ") and not any(x in st for x in ("IERC20", "IWETH", "IUniswap", "IPancake", "CheatCodes")):
            in_iface = True
            continue
        if in_iface:
            if st == "}":
                in_iface = False
                continue
            m = re.match(r"function\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", st)
            if m and m.group(1).lower() not in IGNORED_FN_NAMES:
                return m.group(1)
    return None


def load_readme_index(dhl_dir: Optional[Path]) -> Dict[str, str]:
    """Index DeFiHackLabs README.md TOC/section summaries by (YYYYMM, normalized_name) and filename."""
    index: Dict[str, str] = {}
    if not dhl_dir:
        return index
    readme = dhl_dir / "README.md"
    if not readme.is_file():
        return index
    text = readme.read_text(encoding="utf-8", errors="replace")
    # 1. TOC entries: [20261124 BiswapPoolV3](#20261124-biswappoolv3---...)
    for m in re.finditer(r"\[(\d{8})\s+([^\]]+)\]\(#([^)]+)\)", text):
        ym = f"{m.group(1)[:4]}-{m.group(1)[4:6]}"
        slug = re.sub(r"[^a-z0-9]+", "", m.group(2).lower())
        desc = m.group(3).replace("-", " ")
        index[f"{ym}:{slug}"] = desc
    # 2. Section links referencing .sol paths directly
    for m in re.finditer(r"(202[456]-\d{2}/[A-Za-z0-9_.-]+\.sol)", text):
        start = max(0, m.start() - 1200)
        end = min(len(text), m.end() + 400)
        index[f"file:{m.group(1)}"] = text[start:end]
    return index


def build_label_record(
    unit: Dict[str, Any],
    dhl_dir: Optional[Path],
    readme_index: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    gt = unit["ground_truth"]
    cat = unit["category"]
    uid = unit["unit_id"]

    if cat in ("NEG-TWIN", "NEG-MATCHED", "NEG-HARDENED"):
        return {
            "unit_id": uid,
            "category": cat,
            "chain": unit["chain"],
            "year_stratum": unit["year_stratum"],
            "label_status": "no_known_crit_high_at_freeze",
            "root_contract": None,
            "root_contract_name": None,
            "root_function": None,
            "mechanism_class": None,
            "proof_class": None,
            "raw_excerpt": None,
            "human_spotcheck_status": "not_required",
        }

    if cat == "POS-AUDIT":
        return {
            "unit_id": uid,
            "category": cat,
            "chain": unit["chain"],
            "year_stratum": unit["year_stratum"],
            "label_status": "judged_high_crit",
            "root_contract": None,
            "root_contract_name": None,
            "root_function": None,
            "mechanism_class": "contest_judged_finding",
            "proof_class": "PROFIT_EXTRACTION",
            "raw_excerpt": f"Judged findings repo: {unit['provenance'].get('source_url', '')}",
            "human_spotcheck_status": "pending",
        }

    # POS-EXPLOIT
    closure = unit.get("closure_addresses") or []
    verified_primary = next((c for c in closure if c.get("verified")), None)
    root_addr = gt.get("root_contract") or (verified_primary["address"] if verified_primary else None)
    root_name = verified_primary["name"] if verified_primary else None

    comment_lines: List[str] = []
    poc_text = ""
    poc_rel = (unit.get("source") or {}).get("poc_relpath")
    readme_snippet = ""
    if poc_rel and readme_index:
        short_rel = poc_rel.replace("src/test/", "")
        readme_snippet = readme_index.get(f"file:{short_rel}", "")
        if not readme_snippet:
            stem = Path(poc_rel).stem
            clean_stem = re.sub(r"(_exp\d*|_exploit\d*)$", "", stem, flags=re.I)
            slug_key = re.sub(r"[^a-z0-9]+", "", clean_stem.lower())
            readme_snippet = readme_index.get(f"{unit['date']}:{slug_key}", "")

    if dhl_dir and poc_rel:
        poc_path = dhl_dir / poc_rel
        if poc_path.is_file():
            poc_text = poc_path.read_text(encoding="utf-8", errors="replace")
            for ln in poc_text.splitlines()[:80]:
                if re.search(r"(?i)(root\s*cause|reason|description|analysis|post-mortem|total\s*lost|vuln|keyinfo)", ln):
                    comment_lines.append(ln)

    combined_text = "\n".join(comment_lines) + "\n" + readme_snippet + "\n" + uid
    mechanism = classify_mechanism(combined_text)
    proof_cls = classify_proof_class(combined_text)
    root_fn = extract_root_function(poc_text, comment_lines) if poc_text else None
    raw_src_lines = comment_lines[:3] + ([readme_snippet[:240]] if readme_snippet else [])
    excerpt = _sanitize_excerpt(raw_src_lines) if raw_src_lines else f"PoC: {poc_rel}"

    return {
        "unit_id": uid,
        "category": cat,
        "chain": unit["chain"],
        "year_stratum": unit["year_stratum"],
        "label_status": "verified_exploit",
        "root_contract": root_addr,
        "root_contract_name": root_name,
        "root_function": root_fn,
        "mechanism_class": mechanism,
        "proof_class": proof_cls,
        "raw_excerpt": excerpt,
        "human_spotcheck_status": "pending",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Tier 2 60+60 Stratified Manifest & Ground-Truth Labels")
    parser.add_argument("--corpus", default="benchmarks/corpus.json", help="Input corpus.json path")
    parser.add_argument("--defihacklabs-dir", default="benchmarks/.cache/defihacklabs", help="Local DeFiHackLabs checkout")
    parser.add_argument("--manifest-out", default="benchmarks/tier2_manifest.json", help="Output Tier 2 manifest JSON")
    parser.add_argument("--labels-dir", default="benchmarks/labels", help="Output directory for root-cause label JSONs")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Deterministic RNG seed")
    args = parser.parse_args()

    corpus_path = (REPO_ROOT / args.corpus) if not Path(args.corpus).is_absolute() else Path(args.corpus)
    dhl_dir = (REPO_ROOT / args.defihacklabs_dir) if not Path(args.defihacklabs_dir).is_absolute() else Path(args.defihacklabs_dir)
    manifest_path = (REPO_ROOT / args.manifest_out) if not Path(args.manifest_out).is_absolute() else Path(args.manifest_out)
    labels_dir = (REPO_ROOT / args.labels_dir) if not Path(args.labels_dir).is_absolute() else Path(args.labels_dir)

    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    selected_units = sample_tier2_units(corpus, seed=args.seed)

    labels_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale label files if re-generating
    for old_f in labels_dir.glob("*.json"):
        old_f.unlink()

    dhl_use = dhl_dir if dhl_dir.is_dir() else None
    readme_index = load_readme_index(dhl_use)
    index_records: List[Dict[str, Any]] = []
    for u in selected_units:
        lbl = build_label_record(u, dhl_use, readme_index=readme_index)
        (labels_dir / f"{u['unit_id']}.json").write_text(json.dumps(lbl, indent=2) + "\n", encoding="utf-8")
        index_records.append(lbl)
        # Enrich manifest ground_truth fields without exposing raw PoC files
        u["ground_truth"] = {
            **u["ground_truth"],
            "root_contract": lbl["root_contract"] or u["ground_truth"].get("root_contract"),
            "root_function": lbl["root_function"],
            "mechanism_class": lbl["mechanism_class"],
            "proof_class": lbl["proof_class"],
        }

    (labels_dir / "index.json").write_text(json.dumps(index_records, indent=2) + "\n", encoding="utf-8")

    cat_counts = collections.Counter(u["category"] for u in selected_units)
    pilot_cnt = sum(1 for u in selected_units if u.get("in_pilot"))
    port_cnt = sum(1 for u in selected_units if u.get("in_portability_subset"))
    manifest = {
        "schema_version": "1.0.0",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seed": args.seed,
        "window_start": corpus["window_start"],
        "freeze_date": corpus["freeze_date"],
        "counts": {
            "total": len(selected_units),
            "positives": sum(cat_counts[c] for c in ("POS-EXPLOIT", "POS-AUDIT")),
            "negatives": sum(cat_counts[c] for c in ("NEG-TWIN", "NEG-MATCHED", "NEG-HARDENED")),
            "pilot": pilot_cnt,
            "portability_subset": port_cnt,
            "by_category": dict(sorted(cat_counts.items())),
        },
        "units": selected_units,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(
        f"[OK] Wrote {manifest_path.relative_to(REPO_ROOT)} ({manifest['counts']['positives']}+ / "
        f"{manifest['counts']['negatives']}-, pilot={pilot_cnt}, portability={port_cnt}) and {len(index_records)} labels in "
        f"{labels_dir.relative_to(REPO_ROOT)}"
    )


if __name__ == "__main__":
    main()
