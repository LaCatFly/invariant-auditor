#!/usr/bin/env python3
"""Resolve fork-block pins for negative units, with BSC archive support and pacing.

Reads `benchmarks/neg_fork_pins.json`, retries every unit the previous pass left unresolved,
and re-derives `temporal_match` for pins whose `pin_basis` was `first_deployment` because the
earlier pass could not reach the audit-date block. Writes back in place; `--dry-run` reports only.

Pin semantics, unchanged:
  `date_block`    first block whose timestamp <= audit date (binary search from head)
  `deploy_block`  first block at which a closure address returns non-empty eth_getCode
  `block`         the pin: `date_block` when the contract had code there, else `deploy_block`
  `temporal_match` true iff the pin IS `date_block` (state contemporaneous with the audit)

The previous pass recorded BSC as unreachable on the strength of 403/429 replies. blastapi
serves BSC state back past block 42_243_781 (2024-05); the failures were rate limits, not a
missing archive. Pacing plus a second endpoint is what this script adds.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "intel"))

BSC_ENDPOINTS = [
    "https://api.zan.top/bsc-mainnet",
    "https://bsc-mainnet.public.blastapi.io",
]

# blastapi answers 403 to a bare urllib request and 200 with any browser UA. zan is tried first
# because it needs no UA at all; blastapi is the fallback when zan rate-limits.
USER_AGENT = "Mozilla/5.0 (compatible; invariant-auditor-pin-resolver/1.0)"

ALCHEMY_HOSTS = {
    "eth": "eth-mainnet",
    "arbitrum": "arb-mainnet",
    "base": "base-mainnet",
    "polygon": "polygon-mainnet",
    "optimism": "opt-mainnet",
}


def _rpc_urls() -> Dict[str, List[str]]:
    urls: Dict[str, List[str]] = {"bsc": list(BSC_ENDPOINTS)}
    try:
        from env_loader import parse_dotenv_file  # type: ignore

        values = parse_dotenv_file(REPO_ROOT / ".env")
        import re

        base = values.get("RPC_URL", "")
        m = re.match(r"https?://[^/]*(?:alchemy|infura)[^/]*/[^/]*/+([A-Za-z0-9_-]{16,})", base)
        if m:
            key = m.group(1)
            for chain, host in ALCHEMY_HOSTS.items():
                urls.setdefault(chain, []).append(f"https://{host}.g.alchemy.com/v2/{key}")
    except Exception:
        pass
    return urls


def _post(url: str, payload: Dict[str, Any], timeout: float = 20.0) -> Optional[Dict[str, Any]]:
    import urllib.error
    import urllib.request

    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json", "User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except Exception:
        return None


def _call(
    urls: List[str], method: str, params: List[Any], retries: int = 6, pause: float = 3.0
) -> Tuple[Optional[Any], str]:
    """Return (result, error). Rotates endpoints and backs off on 429 / transient."""
    last = "no endpoint"
    for attempt in range(retries):
        for url in urls:
            out = _post(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            if out is None:
                last = f"{url}: transport"
                continue
            if "result" in out:
                return out["result"], ""
            err = out.get("error") or {}
            msg = str(err.get("message", err))
            last = f"{url}: {msg}"
            if "429" in msg or "compute units" in msg or "usage limit" in msg:
                time.sleep(pause * (attempt + 1))
                continue
            if "header not found" in msg or "missing trie node" in msg:
                return None, "no-archive"
            if "API key" in msg or "authenticate" in msg or "subscription" in msg:
                continue
            return None, msg
        time.sleep(pause)
    return None, last


def _block_at_or_before(urls: List[str], target_ts: int) -> Optional[int]:
    head, err = _call(urls, "eth_blockNumber", [])
    if head is None:
        return None
    hi = int(head, 16)
    lo = 0
    best = None
    while lo <= hi:
        mid = (lo + hi) // 2
        blk, _ = _call(urls, "eth_getBlockByNumber", [hex(mid), False])
        if not blk:
            hi = mid - 1
            continue
        ts = int(blk["timestamp"], 16)
        if ts <= target_ts:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
        time.sleep(0.35)
    return best


def _has_code(urls: List[str], addr: str, block: int) -> bool:
    code, _ = _call(urls, "eth_getCode", [addr, hex(block)])
    return isinstance(code, str) and len(code) > 2


def _first_code_block(urls: List[str], addr: str, lo: int, hi: int) -> Optional[int]:
    """First block in [lo, hi] where addr has code. Binary search assuming monotone deploy."""
    if not _has_code(urls, addr, hi):
        return None
    if _has_code(urls, addr, lo):
        return lo
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if _has_code(urls, addr, mid):
            hi = mid
        else:
            lo = mid
        time.sleep(0.35)
    return hi


def resolve_unit(unit_id: str, rec: Dict[str, Any], manifest: Dict[str, Any]) -> Dict[str, Any]:
    chain = rec["chain"]
    urls = _rpc_urls().get(chain) or []
    if not urls:
        return {"status": "no-rpc", "detail": f"no endpoint for {chain}"}

    addrs = [
        a["address"]
        for a in manifest.get("closure_addresses", [])
        if a.get("address")
    ]
    if not addrs:
        return {"status": "no-address", "detail": "closure_addresses empty"}

    audit_ts = int(time.mktime(time.strptime(rec["audit_date"], "%Y-%m-%d")))
    date_block = _block_at_or_before(urls, audit_ts)
    if date_block is None:
        return {"status": "no-date-block", "detail": "binary search failed (archive too shallow)"}

    live = [a for a in addrs if _has_code(urls, a, date_block)]
    if live:
        return {
            "status": "temporal",
            "block": date_block,
            "closure_address_with_code": live[0],
            "temporal_match": True,
            "deploy_block": rec.get("deploy_block"),
            "pin_basis": "audit_date",
        }

    head, _ = _call(urls, "eth_blockNumber", [])
    hi = int(head, 16) if head else date_block
    deploy_block = None
    for a in addrs:
        deploy_block = _first_code_block(urls, a, 0, hi)
        if deploy_block is not None:
            return {
                "status": "post-deploy",
                "block": deploy_block,
                "closure_address_with_code": a,
                "temporal_match": False,
                "deploy_block": deploy_block,
                "pin_basis": "first_deployment",
            }
    return {"status": "no-code", "detail": "no closure address has code at any probed block"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pins", default=str(REPO_ROOT / "benchmarks" / "neg_fork_pins.json"))
    ap.add_argument("--manifest", default=str(REPO_ROOT / "benchmarks" / "tier2_manifest.json"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    pins_path = Path(args.pins)
    pins = json.loads(pins_path.read_text(encoding="utf-8"))
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    by_id = {u["unit_id"]: u for u in manifest["units"]}

    todo: List[Tuple[str, Dict[str, Any]]] = []
    for entry in pins.get("unresolved") or []:
        todo.append((entry["unit_id"], {"chain": entry["chain"], "audit_date": entry["audit_date"]}))
    for uid, rec in (pins.get("units") or {}).items():
        if rec.get("pin_basis") == "first_deployment":
            todo.append((uid, rec))

    print(f"probing {len(todo)} units")
    fixed, still = [], []
    for uid, rec in todo:
        unit = by_id.get(uid)
        if not unit:
            print(f"  {uid}: MISSING from manifest")
            continue
        out = resolve_unit(uid, rec, unit)
        print(f"  {uid}: {out['status']} {out.get('block') or out.get('detail','')}")
        if out["status"] in ("temporal", "post-deploy"):
            pins.setdefault("units", {})[uid] = {
                "chain": rec["chain"],
                "audit_date": rec["audit_date"],
                "block": out["block"],
                "closure_address_with_code": out["closure_address_with_code"],
                "temporal_match": out["temporal_match"],
                "deploy_block": out["deploy_block"],
                "pin_basis": out["pin_basis"],
            }
            fixed.append(uid)
        else:
            still.append({"unit_id": uid, "chain": rec["chain"], "audit_date": rec["audit_date"], "reason": out.get("detail") or out["status"]})
        time.sleep(0.5)

    units = pins.get("units") or {}
    temporal = sum(1 for v in units.values() if v.get("temporal_match"))
    pins["counts"] = {
        "neg_matched_total": 40,
        "resolved": len(units),
        "temporal_match": temporal,
        "post_audit_only": len(units) - temporal,
        "unresolved": len(still),
    }
    pins["unresolved"] = still

    print(f"\nresolved {len(fixed)} | still unresolved {len(still)}")
    print(json.dumps(pins["counts"], indent=1))
    if not args.dry_run:
        pins_path.write_text(json.dumps(pins, indent=1) + "\n", encoding="utf-8")
        print(f"wrote {pins_path}")
    else:
        print("[DRY RUN] not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
