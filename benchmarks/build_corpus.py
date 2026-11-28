#!/usr/bin/env python3
"""
Benchmark Corpus Builder for Invariant Auditor (2024-01-01 -> freeze date).

Constructs a reproducible, blinded benchmark corpus combining:
- POS-EXPLOIT: Verified victim contracts from DeFiHackLabs 2024+ incidents
- POS-AUDIT / NEG-TWIN: 2024+ Code4rena and Sherlock contest repos (+ mitigations)
- NEG-HARDENED: 2024+ pinned releases of battle-tested DeFi/Solidity cores
- NEG-MATCHED: 2024+ live audited production contracts verified via Etherscan V2
- CASE: Descriptive Tier 3 case-study engagements (never pooled into P/R)

Zero external dependencies beyond Python 3 stdlib (+ gh CLI for GitHub API).
"""

import argparse
import collections
import concurrent.futures
import datetime
import http.client
import json
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from intel.providers import CHAIN_IDS, EtherscanV2Provider  # noqa: E402

DEFAULT_DEFIHACKLABS_COMMIT = "a2c51fdbcaa7c684f01c13353b61f3501470b363"
DEFAULT_WINDOW_START = "2024-01-01"
DEFAULT_FREEZE_DATE = "2026-11-28"

CHAIN_ALIASES: Dict[str, str] = {
    "eth": "eth",
    "ethereum": "eth",
    "mainnet": "eth",
    "bsc": "bsc",
    "bnb": "bsc",
    "arb": "arbitrum",
    "arbitrum": "arbitrum",
    "arbitrum_one": "arbitrum",
    "op": "optimism",
    "optimism": "optimism",
    "matic": "polygon",
    "polygon": "polygon",
    "avax": "avalanche",
    "avalanche": "avalanche",
    "base": "base",
    "blast": "blast",
    "linea": "linea",
    "mantle": "mantle",
    "gnosis": "gnosis",
    "xdai": "gnosis",
    "zksync": "zksync",
    "fantom": "fantom",
    "ftm": "fantom",
    "celo": "celo",
    "scroll": "scroll",
    "cronos": "cronos",
    "moonriver": "moonriver",
    "sei": "sei",
    "citrea": "citrea",
}

SUPPORTED_ETHERSCAN_V2_CHAINS = {
    "eth",
    "optimism",
    "cronos",
    "bsc",
    "gnosis",
    "polygon",
    "fantom",
    "zksync",
    "moonriver",
    "mantle",
    "base",
    "arbitrum",
    "celo",
    "avalanche",
    "linea",
    "blast",
    "scroll",
}

EXPLORER_URL_HINTS: List[Tuple[str, str]] = [
    ("etherscan.io", "eth"),
    ("bscscan.com", "bsc"),
    ("basescan.org", "base"),
    ("arbiscan.io", "arbitrum"),
    ("polygonscan.com", "polygon"),
    ("optimistic.etherscan.io", "optimism"),
    ("snowtrace.io", "avalanche"),
    ("subnets.avax.network", "avalanche"),
    ("blastscan.io", "blast"),
    ("lineascan.build", "linea"),
    ("mantlescan.xyz", "mantle"),
    ("gnosisscan.io", "gnosis"),
    ("scrollscan.com", "scroll"),
    ("celoscan.io", "celo"),
    ("ftmscan.com", "fantom"),
    ("blocksec.com/explorer/tx/eth", "eth"),
    ("blocksec.com/explorer/tx/bsc", "bsc"),
    ("blocksec.com/explorer/tx/arb", "arbitrum"),
    ("blocksec.com/explorer/tx/base", "base"),
    ("blocksec.com/explorer/tx/op", "optimism"),
    ("blocksec.com/explorer/tx/polygon", "polygon"),
    ("skylens.certik.com/tx/eth", "eth"),
    ("skylens.certik.com/tx/bsc", "bsc"),
    ("skylens.certik.com/tx/arb", "arbitrum"),
    ("skylens.certik.com/tx/base", "base"),
]

# Infrastructure, Foundry cheatcodes, DEX routers, and major base assets never treated as the vulnerable victim
INFRA_AND_BASE_ASSETS = {
    "0x0000000000000000000000000000000000000000",
    "0x0000000000000000000000000000000000000001",
    "0x000000000000000000000000000000000000dead",
    "0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
    "0x7109709ecfa91a80626ff3989d68f67f5b1dd12d",  # Foundry VM cheatcodes
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",  # WETH mainnet
    "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c",  # WBNB bsc
    "0x4200000000000000000000000000000000000006",  # WETH OP/Base
    "0x82af49447d8a07e3bd95bd0d56f35241523fbab1",  # WETH Arbitrum
    "0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270",  # WMATIC
    "0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7",  # WAVAX
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",  # USDC mainnet
    "0xdac17f958d2ee523a2206206994597c13d831ec7",  # USDT mainnet
    "0x6b175474e89094c44da98b954eedeac495271d0f",  # DAI mainnet
    "0x55d398326f99059ff775485246999027b3197955",  # BSC-USD
    "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d",  # BSC USDC
    "0xe9e7cea3dedca5984780bafc599bd69add087d56",  # BUSD
    "0x4fabb145d64652a948d72533023f6e7a623c7c53",  # BUSD mainnet
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",  # USDC Base
    "0xaf88d065e77c8cc2239327c5edb3a432268e5831",  # USDC Arbitrum
    "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8",  # USDC.e Arbitrum
    "0x2791bca1f2de4661ed88a30c99a7a9449aa84174",  # USDC.e Polygon
    "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",  # USDC Polygon
    "0x7a250d5630b4cf539739df2c5dacb4c659f2488d",  # UniV2 Router
    "0xe592427a0aece92de3edee1f18e0157c05861564",  # UniV3 SwapRouter
    "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45",  # UniV3 SwapRouter02
    "0x3fc91a3afd70395cd496c647d5a6cc9d4b2b7fad",  # Universal Router
    "0x10ed43c718714eb63d5aa57b78b54704e256024e",  # Pancake V2 Router
    "0x13f4ea83d0bd40e75c8222255bc855a974568dd4",  # Pancake V3 SmartRouter
    "0xba12222222228d8ba445958a75a0704d566bf2c8",  # Balancer Vault
    "0x1111111254eeb25477b68fb85ed929f73a960582",  # 1inch V5
    "0x111111125421ca6dc452d289314280a0f8842a65",  # 1inch V6
    "0xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb",  # Morpho Blue singleton (handled separately in NEG-MATCHED)
    "0x87870bca3f3fd6335c3f4ce8392d69350b4fa4e2",  # Aave V3 Pool mainnet
    "0x0000000000000000000000000000000000000000",
}

NEG_HARDENED_REPOS: List[Dict[str, str]] = [
    {"unit_id": "hardened-openzeppelin-v5", "repo": "OpenZeppelin/openzeppelin-contracts", "license": "MIT"},
    {"unit_id": "hardened-solady", "repo": "Vectorized/solady", "license": "MIT"},
    {"unit_id": "hardened-uniswap-v4-core", "repo": "Uniswap/v4-core", "license": "GPL-2.0-or-later"},
    {"unit_id": "hardened-aave-v3-origin", "repo": "aave-dao/aave-v3-origin", "license": "MIT"},
    {"unit_id": "hardened-euler-vault-kit", "repo": "euler-xyz/euler-vault-kit", "license": "GPL-2.0-or-later"},
    {"unit_id": "hardened-safe-smart-account", "repo": "safe-global/safe-smart-account", "license": "LGPL-3.0"},
    {"unit_id": "hardened-metamorpho", "repo": "morpho-org/metamorpho", "license": "GPL-2.0-or-later"},
    {"unit_id": "hardened-lido-core", "repo": "lidofinance/core", "license": "GPL-3.0"},
    {"unit_id": "hardened-erc4337-entrypoint", "repo": "eth-infinitism/account-abstraction", "license": "GPL-3.0"},
    {"unit_id": "hardened-uniswap-universal-router", "repo": "Uniswap/universal-router", "license": "GPL-2.0-or-later"},
]

NEG_MATCHED_PROTOCOLS: List[Dict[str, Any]] = [
    {
        "unit_id": "matched-morpho-blue-eth",
        "name": "MorphoBlue",
        "chain": "eth",
        "address": "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb",
        "date": "2024-01-03",
        "archetype": "lending",
        "url": "https://etherscan.io/address/0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb",
    },
    {
        "unit_id": "matched-uniswap-v4-poolmanager-eth",
        "name": "UniswapV4PoolManager",
        "chain": "eth",
        "address": "0x000000000004444c5dc75cB358380D2e3dE08A90",
        "date": "2025-01-31",
        "archetype": "dex_hooks",
        "url": "https://etherscan.io/address/0x000000000004444c5dc75cB358380D2e3dE08A90",
    },
    {
        "unit_id": "matched-euler-v2-evc-eth",
        "name": "EthereumVaultConnector",
        "chain": "eth",
        "address": "0x0C9a3dd6b8F28529d72d7f9cE918D493519EE383",
        "date": "2024-08-29",
        "archetype": "lending",
        "url": "https://etherscan.io/address/0x0C9a3dd6b8F28529d72d7f9cE918D493519EE383",
    },
    {
        "unit_id": "matched-spark-susds-eth",
        "name": "SparkSavingsUSDS",
        "chain": "eth",
        "address": "0xa3931d71877C0E7a3148CB7Eb4463524FEc27fbD",
        "date": "2024-09-18",
        "archetype": "erc4626_vault",
        "url": "https://etherscan.io/address/0xa3931d71877C0E7a3148CB7Eb4463524FEc27fbD",
    },
    {
        "unit_id": "matched-fluid-liquidity-eth",
        "name": "FluidLiquidityLayer",
        "chain": "eth",
        "address": "0x52Aa899454998Be5b000Ad077a46Bbe360F4e497",
        "date": "2024-02-20",
        "archetype": "lending_liquidity",
        "url": "https://etherscan.io/address/0x52Aa899454998Be5b000Ad077a46Bbe360F4e497",
    },
    {
        "unit_id": "matched-etherfi-liquiditypool-eth",
        "name": "EtherFiLiquidityPool",
        "chain": "eth",
        "address": "0x308861A430be4cce5502d0A12724771Fc6DaF216",
        "date": "2024-01-15",
        "archetype": "restaking",
        "url": "https://etherscan.io/address/0x308861A430be4cce5502d0A12724771Fc6DaF216",
    },
    {
        "unit_id": "matched-ethena-susde-eth",
        "name": "EthenaStakedUSDe",
        "chain": "eth",
        "address": "0x9D39A5DE30e57443BfF2A8307A4256c8797A3497",
        "date": "2024-02-19",
        "archetype": "erc4626_vault",
        "url": "https://etherscan.io/address/0x9D39A5DE30e57443BfF2A8307A4256c8797A3497",
    },
    {
        "unit_id": "matched-pendle-router-v4-eth",
        "name": "PendleRouterV4",
        "chain": "eth",
        "address": "0x888888888889758F76e7103c6CbF23ABbF58F946",
        "date": "2024-04-01",
        "archetype": "yield_router",
        "url": "https://etherscan.io/address/0x888888888889758F76e7103c6CbF23ABbF58F946",
    },
    {
        "unit_id": "matched-aerodrome-router-base",
        "name": "AerodromeRouter",
        "chain": "base",
        "address": "0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43",
        "date": "2024-01-01",
        "archetype": "dex",
        "url": "https://basescan.org/address/0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43",
    },
    {
        "unit_id": "matched-uniswap-v4-poolmanager-base",
        "name": "UniswapV4PoolManagerBase",
        "chain": "base",
        "address": "0x498581fF718922c3f8e6A244956aF099B2652b2b",
        "date": "2025-01-31",
        "archetype": "dex_hooks",
        "url": "https://basescan.org/address/0x498581fF718922c3f8e6A244956aF099B2652b2b",
    },
]

TIER3_CASES: List[Dict[str, str]] = [
    {"slug": "gmx-v2", "chain": "arbitrum", "date": "2026-09"},
    {"slug": "shift-defi", "chain": "eth", "date": "2026-10"},
    {"slug": "infinifi", "chain": "eth", "date": "2026-10"},
    {"slug": "forest-road-vault", "chain": "eth", "date": "2026-10"},
    {"slug": "reale-ngi-plus", "chain": "eth", "date": "2026-10"},
    {"slug": "hastra-auto", "chain": "solana", "date": "2026-10"},
    {"slug": "40acres", "chain": "base", "date": "2026-09"},
]


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-._")
    return s or "unit"


RPC_URL_HINTS: List[Tuple[str, str]] = [
    ("hyperliquid", "hyperevm"),
    ("hyperevm", "hyperevm"),
    ("bsc", "bsc"),
    ("binance", "bsc"),
    ("polygon", "polygon"),
    ("matic", "polygon"),
    ("arbitrum", "arbitrum"),
    ("arb1", "arbitrum"),
    ("arb-", "arbitrum"),
    ("optimism", "optimism"),
    ("op-mainnet", "optimism"),
    ("base-mainnet", "base"),
    ("base.", "base"),
    ("/base", "base"),
    ("avalanche", "avalanche"),
    ("avax", "avalanche"),
    ("linea", "linea"),
    ("blast", "blast"),
    ("mantle", "mantle"),
    ("gnosis", "gnosis"),
    ("scroll", "scroll"),
    ("fantom", "fantom"),
    ("ftm", "fantom"),
    ("zksync", "zksync"),
    ("celo", "celo"),
    ("ethereum", "eth"),
    ("eth-", "eth"),
    ("eth.", "eth"),
    ("/eth", "eth"),
]


def normalize_chain(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    cleaned = raw.strip().strip("\"'").lower()
    if cleaned in CHAIN_ALIASES:
        return CHAIN_ALIASES[cleaned]
    if "hyperliquid" in cleaned or "hyperevm" in cleaned:
        return "hyperevm"
    if cleaned.startswith("http"):
        for hint, norm in EXPLORER_URL_HINTS:
            if hint in cleaned:
                return norm
        for hint, norm in RPC_URL_HINTS:
            if hint in cleaned:
                return norm
        return "custom-rpc"
    return cleaned if cleaned else None


def _eval_int_expr(expr: str, sym_table: Dict[str, str], depth: int = 0) -> Optional[int]:
    if depth > 4:
        return None
    s = expr.strip()
    if not s:
        return None
    # Strip trailing inline comment or type suffixes
    s = re.sub(r"//.*$", "", s).strip()
    # Direct integer literal with underscores
    if re.fullmatch(r"\d[\d_]*", s):
        return int(s.replace("_", ""))
    # Binary +/- expression: e.g., 19_029_290 - 1 or ATTACK_BLOCK - 1
    m = re.fullmatch(r"([A-Za-z0-9_]+)\s*([+-])\s*(\d[\d_]*|[A-Za-z0-9_]+)", s)
    if m:
        left = _eval_int_expr(m.group(1), sym_table, depth + 1)
        right = _eval_int_expr(m.group(3), sym_table, depth + 1)
        if left is not None and right is not None:
            return left + right if m.group(2) == "+" else max(0, left - right)
    # Single identifier lookup
    if s in sym_table:
        return _eval_int_expr(sym_table[s], sym_table, depth + 1)
    return None


def parse_poc_file(sol_path: Path, rel_path: str) -> Dict[str, Any]:
    """Extract chain, fork_block, attack_tx, and victim contract candidates from a DeFiHackLabs PoC."""
    text = sol_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    # Date from relative directory e.g. 2024-01/...
    ym_match = re.match(r"^(202[456])-(\d{2})/", rel_path)
    date_str = f"{ym_match.group(1)}-{ym_match.group(2)}" if ym_match else "2024-01"
    year_stratum = ym_match.group(1) if ym_match else "2024"

    # Build simple constant/variable symbol table for fork block & chain resolution
    sym_table: Dict[str, str] = {}
    for m in re.finditer(
        r"\b(?:uint256|uint|string)\s+(?:(?:public|internal|private|constant|immutable)\s+)*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^;]+);",
        text,
    ):
        sym_table[m.group(1)] = m.group(2).strip().strip("\"'")

    # Parse createSelectFork / createFork
    chain: Optional[str] = None
    fork_block: Optional[int] = None
    fork_matches = list(
        re.finditer(r"create(?:Select)?Fork\s*\(\s*([^,)]+)(?:\s*,\s*([^)]+))?\)", text)
    )
    for fm in fork_matches:
        raw_chain_arg = fm.group(1).strip()
        if raw_chain_arg.startswith(('"', "'")):
            chain = normalize_chain(raw_chain_arg)
        else:
            env_m = re.search(r'vm\.envString\s*\(\s*["\']([^"\']+)["\']\s*\)', raw_chain_arg)
            if env_m:
                chain = normalize_chain(env_m.group(1))
            elif raw_chain_arg in sym_table:
                chain = normalize_chain(sym_table[raw_chain_arg])
        if fm.group(2):
            val = _eval_int_expr(fm.group(2), sym_table)
            if val and val > 0:
                fork_block = val
        if chain and fork_block:
            break

    # Fallback chain inference from symbol names or explorer URLs in comments
    if not chain or chain == "custom-rpc":
        resolved_hint: Optional[str] = None
        for hint, norm in EXPLORER_URL_HINTS:
            if hint in text.lower():
                resolved_hint = norm
                break
        if resolved_hint:
            chain = resolved_hint

    # Fallback fork_block from FORK_BLOCK / ATTACK_BLOCK constants
    if fork_block is None:
        for key in ("FORK_BLOCK", "forkBlock", "ATTACK_BLOCK", "attackBlock"):
            if key in sym_table:
                val = _eval_int_expr(sym_table[key], sym_table)
                if val and val > 0:
                    fork_block = max(0, val - 1) if "attack" in key.lower() else val
                    break

    # Extract attack tx hash (64-hex on tx/explorer lines or bytes32 constant)
    attack_tx: Optional[str] = None
    for line in lines[:80]:
        low = line.lower()
        if any(k in low for k in ("tx", "transaction", "blocksec.com/explorer/tx", "phalcon", "skylens", "/tx/")):
            tx_m = re.search(r"0x[0-9a-fA-F]{64}", line)
            if tx_m:
                attack_tx = tx_m.group(0).lower()
                break
    if not attack_tx:
        b32_m = re.search(r"\bbytes32\b[^;]*=\s*(0x[0-9a-fA-F]{64})\s*;", text)
        if b32_m:
            attack_tx = b32_m.group(1).lower()

    # Extract attacker addresses explicitly so we exclude them
    attacker_addrs = set()
    for line in lines[:80]:
        low = line.lower()
        if re.search(r"(attacker|attack\s*contract|exploiter|hacker|flashloan\s*receiver|mev\s*bot)", low):
            for addr in re.findall(r"0x[0-9a-fA-F]{40}", line):
                attacker_addrs.add(addr.lower())

    def _valid_candidate(addr: str) -> bool:
        a = addr.lower()
        return a not in INFRA_AND_BASE_ASSETS and a not in attacker_addrs

    # Priority 1: explicit vulnerable/victim comment headers
    p1_addrs: List[str] = []
    p2_addrs: List[str] = []
    for line in lines[:100]:
        low = line.lower()
        if re.search(r"(attacker|attack\s*contract|exploiter|hacker|flashloan\s*receiver)", low):
            continue
        found = [a for a in re.findall(r"0x[0-9a-fA-F]{40}", line) if _valid_candidate(a)]
        if not found:
            continue
        if re.search(r"\b(vuln|vulnerable|victim|target)\b", low):
            p1_addrs.extend(found)
        elif re.search(r"\b(contract|pool|vault|token|pair|router|bridge|lending|staking)\b", low) and "analysis" not in low:
            p2_addrs.extend(found)

    # Priority 3: contract-level typed/address declarations in Solidity body
    p3_addrs: List[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("//") or stripped.startswith("*"):
            continue
        if re.search(r"\b(attacker|hacker|exploiter|cheatcodes|cheats)\b", stripped, re.IGNORECASE):
            continue
        for addr in re.findall(r"0x[0-9a-fA-F]{40}", stripped):
            if _valid_candidate(addr):
                p3_addrs.append(addr)

    ordered: List[str] = []
    seen = set()
    for addr in p1_addrs + p2_addrs + p3_addrs:
        low = addr.lower()
        if low not in seen:
            seen.add(low)
            ordered.append(addr)

    return {
        "rel_path": rel_path,
        "date": date_str,
        "year_stratum": year_stratum,
        "chain": chain,
        "fork_block": fork_block,
        "attack_tx": attack_tx,
        "candidate_addresses": ordered[:3],
    }


def load_author_reference_corpus(repo_root: Path) -> Dict[str, str]:
    """Load relative repo files to check for prior author exposure (`seen_by_authors`)."""
    texts: Dict[str, str] = {}
    candidates = [repo_root / "SKILL.md", repo_root / "CLAUDE.md"]
    for sub in ("references", "recon-triage", "transaction-tracer", "boundary-sensitivity", "poc-engine"):
        d = repo_root / sub
        if d.is_dir():
            candidates.extend(sorted(d.glob("*.md")))
    for path in candidates:
        if path.is_file():
            rel = str(path.relative_to(repo_root)).replace("\\", "/")
            texts[rel] = path.read_text(encoding="utf-8", errors="replace").lower()
    out_dir = repo_root / "output"
    if out_dir.is_dir():
        for child in sorted(out_dir.iterdir()):
            if child.is_dir():
                texts[f"output/{child.name}"] = child.name.lower()
    return texts


def check_seen_by_authors(
    unit_slug: str,
    addresses: List[str],
    author_texts: Dict[str, str],
) -> Tuple[bool, List[str]]:
    """Detect whether protocol slug or addresses appear in repo skills, references, or local outputs."""
    clean_slug = re.sub(r"(_exp\d*|_exploit\d*)$", "", unit_slug.lower())
    clean_slug = re.sub(r"[^a-z0-9]+", "", clean_slug)
    evidence: List[str] = []
    low_addrs = [a.lower() for a in addresses if a]

    for rel, content in author_texts.items():
        if any(addr in content for addr in low_addrs):
            evidence.append(rel)
            continue
        if len(clean_slug) >= 5 and re.search(rf"(?<![a-z0-9]){re.escape(clean_slug)}(?![a-z0-9])", content):
            evidence.append(rel)

    dedup = sorted(set(evidence))
    return bool(dedup), dedup


def ensure_defihacklabs(repo_dir: Path, commit: str, do_clone: bool) -> str:
    """Ensure DeFiHackLabs exists locally and return checked-out commit hash."""
    if not (repo_dir / ".git").exists():
        if not do_clone:
            raise FileNotFoundError(
                f"DeFiHackLabs directory missing at {repo_dir}. Pass --clone-defihacklabs or --defihacklabs-dir."
            )
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--quiet", "https://github.com/SunWeb3Sec/DeFiHackLabs.git", str(repo_dir)],
            check=True,
        )
    if do_clone and commit:
        subprocess.run(["git", "-C", str(repo_dir), "checkout", "--quiet", commit], check=True)
    res = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def gh_api_json(endpoint: str) -> Any:
    res = subprocess.run(["gh", "api", endpoint], capture_output=True, text=True)
    if res.returncode != 0:
        return None
    try:
        return json.loads(res.stdout)
    except Exception:
        return None


def fetch_org_repos(org: str, cutoff_date: str = "2023-11-01") -> List[Dict[str, Any]]:
    repos: List[Dict[str, Any]] = []
    for page in range(1, 30):
        data = gh_api_json(f"orgs/{org}/repos?per_page=100&sort=created&direction=desc&page={page}")
        if not isinstance(data, list) or not data:
            break
        oldest_in_page = "9999-99-99"
        for r in data:
            created = str(r.get("created_at") or "")[:10]
            if created and created < oldest_in_page:
                oldest_in_page = created
            repos.append(
                {
                    "name": r.get("name"),
                    "full_name": r.get("full_name"),
                    "html_url": r.get("html_url"),
                    "created_at": r.get("created_at"),
                    "pushed_at": r.get("pushed_at"),
                    "default_branch": r.get("default_branch"),
                    "license": (r.get("license") or {}).get("spdx_id") or "UNSPECIFIED",
                }
            )
        if len(data) < 100 or oldest_in_page < cutoff_date:
            break
    return repos


class RateLimiter:
    """Thread-safe minimum-interval rate limiter."""

    def __init__(self, rps: float = 4.0):
        self.min_interval = 1.0 / max(0.2, rps)
        self._lock = threading.Lock()
        self._next_time = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next_time:
                delay = self._next_time - now
                self._next_time += self.min_interval
            else:
                delay = 0.0
                self._next_time = now + self.min_interval
        if delay > 0:
            time.sleep(delay)


_THREAD_LOCAL = threading.local()


def _get_tls_conn() -> http.client.HTTPSConnection:
    conn = getattr(_THREAD_LOCAL, "etherscan_conn", None)
    if conn is None:
        conn = http.client.HTTPSConnection("api.etherscan.io", timeout=15)
        _THREAD_LOCAL.etherscan_conn = conn
    return conn


def _reset_tls_conn() -> None:
    conn = getattr(_THREAD_LOCAL, "etherscan_conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
    _THREAD_LOCAL.etherscan_conn = None


def get_source_code_keepalive(
    api_key: str,
    chain: str,
    address: str,
    rate_limiter: RateLimiter,
    *,
    max_retries: int = 3,
) -> Optional[Dict[str, Any]]:
    """Query Etherscan V2 getsourcecode over a thread-local HTTP keep-alive connection."""
    chain_id = CHAIN_IDS.get(chain.lower(), 1)
    if chain_id < 0 or not api_key:
        return None
    query = urllib.parse.urlencode(
        {
            "chainid": chain_id,
            "module": "contract",
            "action": "getsourcecode",
            "address": address,
            "apikey": api_key,
        }
    )
    path = f"/v2/api?{query}"
    headers = {
        "User-Agent": "InvariantAuditor/1.0",
        "Accept": "application/json",
        "Connection": "keep-alive",
    }

    for attempt in range(max_retries):
        rate_limiter.wait()
        try:
            conn = _get_tls_conn()
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw_body = resp.read().decode("utf-8", errors="replace")
            if resp.status >= 500 or resp.status == 429:
                _reset_tls_conn()
                time.sleep(0.45 * (attempt + 1))
                continue
            payload = json.loads(raw_body)
        except Exception:
            _reset_tls_conn()
            if attempt + 1 < max_retries:
                time.sleep(0.4 * (attempt + 1))
                continue
            return None

        if not isinstance(payload, dict):
            return None
        if str(payload.get("status")) == "1" or payload.get("message") == "OK":
            res = payload.get("result")
            if not isinstance(res, list) or not res:
                return None
            item = res[0] if isinstance(res[0], dict) else {}
            src = str(item.get("SourceCode") or "")
            abi = str(item.get("ABI") or "")
            verified = bool(src.strip()) and abi.strip().lower() != "contract source code not verified"
            impl_raw = str(item.get("Implementation") or "").strip()
            impl = (
                impl_raw
                if re.fullmatch(r"0x[0-9a-fA-F]{40}", impl_raw) and int(impl_raw, 16) != 0
                else None
            )
            is_proxy = str(item.get("Proxy") or "0") == "1" or impl is not None
            return {
                "address": address,
                "chain": chain.lower(),
                "verified": verified,
                "contract_name": str(item.get("ContractName") or ""),
                "compiler": str(item.get("CompilerVersion") or ""),
                "proxy": is_proxy,
                "implementation": impl,
                "source_len": len(src),
                "raw_source": src,
                "abi_status": abi if not verified else "verified",
            }

        err_text = f"{payload.get('message', '')} {payload.get('result', '')}".lower()
        if any(tok in err_text for tok in ("rate limit", "max calls per sec", "busy", "timeout")):
            if attempt + 1 < max_retries:
                time.sleep(0.55 * (attempt + 1))
                continue
        return None
    return None


class SourceCache:
    """Thread-safe disk-backed cache for Etherscan V2 getsourcecode lookups."""

    def __init__(self, cache_dir: Path):
        self.meta_path = cache_dir / "etherscan_sources.json"
        self.raw_dir = cache_dir / "etherscan_raw"
        self.cache_dir = cache_dir
        self.meta: Dict[str, Dict[str, Any]] = {}
        self.live_calls = 0
        self._lock = threading.Lock()
        if self.meta_path.is_file():
            try:
                self.meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
            except Exception:
                self.meta = {}

    def save(self) -> None:
        with self._lock:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self.meta_path.write_text(json.dumps(self.meta, indent=2) + "\n", encoding="utf-8")

    def _store_result(self, chain: str, address: str, res: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        key = f"{chain.lower()}:{address.lower()}"
        if res is None:
            record = {
                "address": address,
                "chain": chain.lower(),
                "verified": False,
                "contract_name": "",
                "compiler": "",
                "proxy": False,
                "implementation": None,
                "source_len": 0,
                "abi_status": "api_none_or_error",
            }
        else:
            res_copy = dict(res)
            raw_source = res_copy.pop("raw_source", "")
            if res_copy.get("verified") and raw_source:
                self.raw_dir.mkdir(parents=True, exist_ok=True)
                (self.raw_dir / f"{chain.lower()}_{address.lower()}.txt").write_text(
                    raw_source, encoding="utf-8"
                )
            record = res_copy
        with self._lock:
            self.meta[key] = record
            self.live_calls += 1
        return record

    def prefetch_many(
        self,
        pairs: List[Tuple[str, str]],
        provider: EtherscanV2Provider,
        *,
        workers: int = 4,
        rps: float = 4.0,
    ) -> None:
        """Fetch all uncached (chain, address) pairs concurrently with rate limiting."""
        if not provider.configured or not pairs:
            return
        dedup: Dict[str, Tuple[str, str]] = {}
        for chain, addr in pairs:
            key = f"{chain.lower()}:{addr.lower()}"
            if key not in self.meta and key not in dedup:
                dedup[key] = (chain.lower(), addr)
        todo = list(dedup.values())
        if not todo:
            return

        limiter = RateLimiter(rps=rps)
        verified_cnt = 0
        err_cnt = 0
        done_cnt = 0
        print(
            f"[prefetch] querying {len(todo)} uncached addresses ({workers} workers, {rps:.1f} req/s)...",
            file=sys.stderr,
            flush=True,
        )

        def _worker(item: Tuple[str, str]) -> Tuple[str, str, Optional[Dict[str, Any]]]:
            ch, ad = item
            res = get_source_code_keepalive(str(provider.api_key), ch, ad, limiter)
            return ch, ad, res

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for ch, ad, res in pool.map(_worker, todo):
                rec = self._store_result(ch, ad, res)
                done_cnt += 1
                if rec.get("verified"):
                    verified_cnt += 1
                elif rec.get("abi_status") == "api_none_or_error":
                    err_cnt += 1
                if done_cnt % 50 == 0 or done_cnt == len(todo):
                    self.save()
                    print(
                        f"[prefetch] {done_cnt}/{len(todo)} done | verified={verified_cnt} | errors={err_cnt}",
                        file=sys.stderr,
                        flush=True,
                    )

    def get(
        self,
        provider: EtherscanV2Provider,
        chain: str,
        address: str,
        *,
        allow_network: bool = True,
    ) -> Optional[Dict[str, Any]]:
        key = f"{chain.lower()}:{address.lower()}"
        with self._lock:
            if key in self.meta:
                return self.meta[key]
        if not allow_network or not provider.configured:
            return None
        res = provider.get_source_code(address, chain=chain)
        time.sleep(0.22)
        record = self._store_result(chain, address, res)
        if self.live_calls % 25 == 0:
            self.save()
        return record


def collect_github_contests(
    cache_dir: Path,
    *,
    freeze_date: str,
    skip_github: bool,
    author_texts: Dict[str, str],
    fetched_at: str,
) -> Tuple[List[Dict[str, Any]], int]:
    """Collect 2024+ Code4rena & Sherlock contests and paired mitigation twins."""
    if skip_github:
        return [], 0

    gh_cache_path = cache_dir / "github_repos.json"
    if gh_cache_path.is_file():
        gh_data = json.loads(gh_cache_path.read_text(encoding="utf-8"))
    else:
        c4_repos = fetch_org_repos("code-423n4")
        sh_repos = fetch_org_repos("sherlock-audit")
        gh_data = {"code-423n4": c4_repos, "sherlock-audit": sh_repos}
        cache_dir.mkdir(parents=True, exist_ok=True)
        gh_cache_path.write_text(json.dumps(gh_data, indent=2) + "\n", encoding="utf-8")

    units: List[Dict[str, Any]] = []
    scanned = 0
    freeze_ym = freeze_date[:7]

    # Code4rena indexing
    c4_list = gh_data.get("code-423n4") or []
    scanned += len(c4_list)
    c4_by_name = {r["name"]: r for r in c4_list if r.get("name")}

    # Index clean mitigation repos by protocol slug (prefer final round without -findings)
    mit_by_slug: Dict[str, List[Dict[str, Any]]] = {}
    for m_name, m_meta in sorted(c4_by_name.items()):
        mm = re.match(r"^(202[456])-(\d{2})-(.+?)-mitigation(?:-round\d+)?$", m_name)
        if not mm:
            continue
        if f"{m_name}-findings" in c4_by_name:
            continue  # Skip intermediate rounds that still had findings
        mit_ym = f"{mm.group(1)}-{mm.group(2)}"
        if mit_ym > freeze_ym:
            continue
        mit_by_slug.setdefault(mm.group(3), []).append(m_meta)

    for name, repo_meta in sorted(c4_by_name.items()):
        m = re.match(r"^(202[456])-(\d{2})-(.+)$", name)
        if not m:
            continue
        ym = f"{m.group(1)}-{m.group(2)}"
        if ym > freeze_ym:
            continue
        if any(name.endswith(s) or "-mitigation" in name for s in ("-findings", "-validation", "-judging")):
            continue
        slug_part = m.group(3)
        has_findings = f"{name}-findings" in c4_by_name or f"{name}-validation" in c4_by_name
        matched_mits = mit_by_slug.get(slug_part, [])
        if not has_findings and not matched_mits:
            continue
        seen, ev = check_seen_by_authors(slug_part, [], author_texts)
        pos_id = f"c4-{slugify(name)}"
        units.append(
            {
                "unit_id": pos_id,
                "category": "POS-AUDIT",
                "tier": "tier1",
                "chain": "evm-repo",
                "date": ym,
                "year_stratum": m.group(1),
                "fork_block": None,
                "closure_addresses": [],
                "contract_count": 0,
                "source": {
                    "kind": "github_repo",
                    "repo": repo_meta.get("full_name"),
                    "commit": repo_meta.get("default_branch") or "main",
                    "tag": None,
                    "verified": True,
                    "poc_relpath": None,
                },
                "ground_truth": {
                    "label_status": "judged_high_crit",
                    "root_contract": None,
                    "root_function": None,
                    "mechanism_class": None,
                    "proof_class": None,
                    "attack_tx": None,
                    "paired_unit_id": None,
                },
                "seen_by_authors": seen,
                "seen_evidence": ev,
                "provenance": {
                    "source_name": "code4rena",
                    "source_url": str(repo_meta.get("html_url") or ""),
                    "fetched_at": fetched_at,
                    "license": str(repo_meta.get("license") or "UNSPECIFIED"),
                },
            }
        )

        # Pair latest mitigation repo matching this contest slug (date >= contest date)
        later_mits = [mt for mt in matched_mits if mt["name"][:7] >= ym]
        if later_mits:
            mit_meta = sorted(later_mits, key=lambda x: x["name"])[-1]
            mit_m = re.match(r"^(202[456])-(\d{2})-", mit_meta["name"])
            mit_ym = f"{mit_m.group(1)}-{mit_m.group(2)}" if mit_m else ym
            mit_by_slug.pop(slug_part, None)  # Pair once to avoid duplicate unit_id if protocol ran 2 contests
            units.append(
                {
                    "unit_id": f"c4-twin-{slugify(mit_meta['name'])}",
                    "category": "NEG-TWIN",
                    "tier": "tier1",
                    "chain": "evm-repo",
                    "date": mit_ym,
                    "year_stratum": mit_ym[:4],
                    "fork_block": None,
                    "closure_addresses": [],
                    "contract_count": 0,
                    "source": {
                        "kind": "github_repo",
                        "repo": mit_meta.get("full_name"),
                        "commit": mit_meta.get("default_branch") or "main",
                        "tag": None,
                        "verified": True,
                        "poc_relpath": None,
                    },
                    "ground_truth": {
                        "label_status": "no_known_crit_high_at_freeze",
                        "root_contract": None,
                        "root_function": None,
                        "mechanism_class": None,
                        "proof_class": None,
                        "attack_tx": None,
                        "paired_unit_id": pos_id,
                    },
                    "seen_by_authors": seen,
                    "seen_evidence": ev,
                    "provenance": {
                        "source_name": "code4rena-mitigation",
                        "source_url": str(mit_meta.get("html_url") or ""),
                        "fetched_at": fetched_at,
                        "license": str(mit_meta.get("license") or "UNSPECIFIED"),
                    },
                }
            )

    # Sherlock indexing
    sh_list = gh_data.get("sherlock-audit") or []
    scanned += len(sh_list)
    sh_by_name = {r["name"]: r for r in sh_list if r.get("name")}
    for name, repo_meta in sorted(sh_by_name.items()):
        m = re.match(r"^(202[456])-(\d{2})-(.+)$", name)
        if not m or name.endswith("-judging"):
            continue
        ym = f"{m.group(1)}-{m.group(2)}"
        if ym > freeze_ym or f"{name}-judging" not in sh_by_name:
            continue
        seen, ev = check_seen_by_authors(m.group(3), [], author_texts)
        units.append(
            {
                "unit_id": f"sherlock-{slugify(name)}",
                "category": "POS-AUDIT",
                "tier": "tier1",
                "chain": "evm-repo",
                "date": ym,
                "year_stratum": m.group(1),
                "fork_block": None,
                "closure_addresses": [],
                "contract_count": 0,
                "source": {
                    "kind": "github_repo",
                    "repo": repo_meta.get("full_name"),
                    "commit": repo_meta.get("default_branch") or "main",
                    "tag": None,
                    "verified": True,
                    "poc_relpath": None,
                },
                "ground_truth": {
                    "label_status": "judged_high_crit",
                    "root_contract": None,
                    "root_function": None,
                    "mechanism_class": None,
                    "proof_class": None,
                    "attack_tx": None,
                    "paired_unit_id": None,
                },
                "seen_by_authors": seen,
                "seen_evidence": ev,
                "provenance": {
                    "source_name": "sherlock",
                    "source_url": str(repo_meta.get("html_url") or ""),
                    "fetched_at": fetched_at,
                    "license": str(repo_meta.get("license") or "UNSPECIFIED"),
                },
            }
        )

    return units, scanned


def collect_neg_hardened(
    cache_dir: Path,
    *,
    window_start: str,
    freeze_date: str,
    skip_github: bool,
    fetched_at: str,
) -> List[Dict[str, Any]]:
    if skip_github:
        return []
    hard_cache = cache_dir / "github_hardened.json"
    releases: Dict[str, Any] = {}
    if hard_cache.is_file():
        try:
            releases = json.loads(hard_cache.read_text(encoding="utf-8"))
        except Exception:
            releases = {}

    updated = False
    for spec in NEG_HARDENED_REPOS:
        if spec["unit_id"] in releases:
            continue
        rel = gh_api_json(f"repos/{spec['repo']}/releases/latest")
        if not (isinstance(rel, dict) and rel.get("tag_name")):
            # Fallback to newest tag/release if latest is prerelease or empty
            rel_list = gh_api_json(f"repos/{spec['repo']}/releases?per_page=1")
            rel = rel_list[0] if isinstance(rel_list, list) and rel_list else None
        if isinstance(rel, dict) and rel.get("tag_name"):
            releases[spec["unit_id"]] = {
                "tag": rel["tag_name"],
                "published_at": str(rel.get("published_at") or "")[:10],
                "html_url": rel.get("html_url") or f"https://github.com/{spec['repo']}",
            }
            updated = True
    if updated or not hard_cache.is_file():
        cache_dir.mkdir(parents=True, exist_ok=True)
        hard_cache.write_text(json.dumps(releases, indent=2) + "\n", encoding="utf-8")

    units: List[Dict[str, Any]] = []
    for spec in NEG_HARDENED_REPOS:
        rel = releases.get(spec["unit_id"])
        if not rel:
            continue
        pub_date = rel.get("published_at") or ""
        if not (window_start <= pub_date <= freeze_date):
            continue
        units.append(
            {
                "unit_id": spec["unit_id"],
                "category": "NEG-HARDENED",
                "tier": "tier1",
                "chain": "evm-repo",
                "date": pub_date,
                "year_stratum": pub_date[:4],
                "fork_block": None,
                "closure_addresses": [],
                "contract_count": 0,
                "source": {
                    "kind": "github_repo",
                    "repo": spec["repo"],
                    "commit": None,
                    "tag": rel["tag"],
                    "verified": True,
                    "poc_relpath": None,
                },
                "ground_truth": {
                    "label_status": "no_known_crit_high_at_freeze",
                    "root_contract": None,
                    "root_function": None,
                    "mechanism_class": None,
                    "proof_class": None,
                    "attack_tx": None,
                    "paired_unit_id": None,
                },
                "seen_by_authors": False,
                "seen_evidence": [],
                "provenance": {
                    "source_name": "github-release",
                    "source_url": rel["html_url"],
                    "fetched_at": fetched_at,
                    "license": spec["license"],
                },
            }
        )
    return units


SAFE_WALLET_NAMES = {"gnosissafeproxy", "safeproxy", "gnosissafe", "safe", "transparentupgradeableproxy"}

DEFILLAMA_EXCLUDED_CATEGORIES = {"cex", "chain", "bridge aggregator", "payments"}

DEFILLAMA_CHAIN_TARGETS: List[Tuple[str, str, List[str], int]] = [
    ("arbitrum", "Arbitrum", ["arbitrum"], 60),
    ("base", "Base", ["base"], 60),
    ("bsc", "Binance", ["bsc"], 55),
    ("eth", "Ethereum", ["ethereum", "eth"], 55),
]

NEG_MATCHED_CHAIN_QUOTAS: Dict[str, int] = {
    "eth": 18,
    "bsc": 15,
    "arbitrum": 10,
    "base": 10,
}


def _http_get_text(url: str, timeout: int = 20) -> Optional[str]:
    req = urllib.request.Request(url, headers={"User-Agent": "InvariantAuditor/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def _extract_balanced_block(text: str, open_idx: int) -> str:
    open_ch = text[open_idx]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    for i in range(open_idx, len(text)):
        ch = text[i]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[open_idx : i + 1]
    return ""


def extract_adapter_chain_addresses(js_text: str, llama_js_keys: List[str], limit: int = 2) -> List[str]:
    """Extract candidate non-infra contract addresses for target chain keys from a DefiLlama adapter JS file."""
    cleaned = re.sub(r"/\*.*?\*/", "", js_text, flags=re.S)
    cleaned = re.sub(r"(?<!:)//[^\n]*", "", cleaned)
    cleaned = re.sub(r"(?is)\b(?:blacklist\w*|excluded\w*|tokensAndOwners)\s*[:=]\s*\[[^\]]*\]", "", cleaned)
    cleaned = re.sub(r"(?is)\b(?:blacklist\w*|excluded\w*)\s*[:=]\s*\{[^}]*\}", "", cleaned)

    keys_pat = "|".join(re.escape(k) for k in llama_js_keys)
    blocks: List[str] = []
    for m in re.finditer(rf"(?m)(?:^|[\s,\{{])(?:{keys_pat})\s*:\s*([\{{\[])", cleaned):
        open_idx = m.start(1)
        blk = _extract_balanced_block(cleaned, open_idx)
        if blk:
            blocks.append(blk)

    raw_addrs: List[str] = []
    for blk in blocks:
        raw_addrs.extend(re.findall(r"0x[0-9a-fA-F]{40}", blk))

    # Fallback: single-chain adapter where contract addresses are declared as top-level consts
    if not raw_addrs:
        chain_mentions = re.findall(r"\b(ethereum|eth|bsc|base|arbitrum|polygon|optimism|avax|avalanche)\s*:", cleaned)
        if chain_mentions and set(chain_mentions).issubset(set(llama_js_keys)):
            raw_addrs.extend(re.findall(r"0x[0-9a-fA-F]{40}", cleaned))

    out: List[str] = []
    seen = set()
    for addr in raw_addrs:
        low = addr.lower()
        if low in INFRA_AND_BASE_ASSETS or low in seen:
            continue
        seen.add(low)
        out.append(addr)
        if len(out) >= limit:
            break
    return out


def fetch_defillama_candidates(
    cache_dir: Path,
    *,
    window_start: str,
    freeze_date: str,
    excluded_slugs: set,
    skip_defillama: bool,
) -> List[Dict[str, Any]]:
    """Systematically collect 2024+ audited clean protocol candidates from DeFiLlama + DefiLlama-Adapters."""
    if skip_defillama:
        return []

    cache_dir.mkdir(parents=True, exist_ok=True)
    protos_path = cache_dir / "defillama_protocols.json"
    hacks_path = cache_dir / "defillama_hacks.json"
    adapters_dir = cache_dir / "defillama_adapters"

    if protos_path.is_file():
        protos = json.loads(protos_path.read_text(encoding="utf-8"))
    else:
        raw = _http_get_text("https://api.llama.fi/protocols", timeout=30)
        if not raw:
            return []
        protos = json.loads(raw)
        protos_path.write_text(raw, encoding="utf-8")

    if hacks_path.is_file():
        hacks = json.loads(hacks_path.read_text(encoding="utf-8"))
    else:
        raw_h = _http_get_text("https://api.llama.fi/hacks", timeout=30)
        if not raw_h:
            return []
        hacks = json.loads(raw_h)
        hacks_path.write_text(raw_h, encoding="utf-8")

    hacked_tokens = set()
    for h in hacks:
        nm = str(h.get("name") or "").strip().lower()
        if nm:
            hacked_tokens.add(nm)
            hacked_tokens.add(slugify(nm))

    start_ts = int(datetime.datetime.strptime(window_start, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp())
    freeze_ts = int(datetime.datetime.strptime(freeze_date, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp())
    max_listed_ts = freeze_ts - 180 * 86400  # At least 6 months live before freeze date

    # Select top audited clean 2024+ protocols per chain, deduplicating by protocol slug across chains
    used_slugs = set(excluded_slugs)
    selected_meta: List[Tuple[str, List[str], Dict[str, Any]]] = []

    for canon_chain, llama_chain, js_keys, fetch_limit in DEFILLAMA_CHAIN_TARGETS:
        pool: List[Dict[str, Any]] = []
        for p in protos:
            slug = str(p.get("slug") or "").lower()
            name = str(p.get("name") or "").lower()
            if not slug or slug in used_slugs:
                continue
            if name in hacked_tokens or slug in hacked_tokens or slugify(name) in hacked_tokens:
                continue
            if canon_chain not in [CHAIN_ALIASES.get(c.lower(), c.lower()) for c in (p.get("chains") or [])] and llama_chain not in (p.get("chains") or []):
                continue
            listed_at = p.get("listedAt") or 0
            if not (start_ts <= listed_at <= max_listed_ts):
                continue
            if str(p.get("audits") or "0") in ("0", "", "None", "null"):
                continue
            cat = str(p.get("category") or "").lower()
            if cat in DEFILLAMA_EXCLUDED_CATEGORIES:
                continue
            tvl = float(p.get("tvl") or 0)
            min_tvl = 5_000_000 if canon_chain == "eth" else 1_000_000
            if tvl < min_tvl:
                continue
            mod = str(p.get("module") or "").strip()
            if not mod or "dummy" in mod.lower():
                continue
            pool.append(p)

        pool.sort(key=lambda x: -(float((x.get("chainTvls") or {}).get(llama_chain) or x.get("tvl") or 0)))
        picked = 0
        for p in pool:
            slug = str(p.get("slug") or "").lower()
            if slug in used_slugs:
                continue
            used_slugs.add(slug)
            selected_meta.append((canon_chain, js_keys, p))
            picked += 1
            if picked >= fetch_limit:
                break

    # Concurrently fetch missing DefiLlama-Adapters JS files
    adapters_dir.mkdir(parents=True, exist_ok=True)
    missing_mods: List[Tuple[str, Path]] = []
    seen_mods = set()
    for _cc, _jk, p in selected_meta:
        mod = str(p.get("module") or "").lstrip("/")
        safe_name = mod.replace("/", "__")
        target = adapters_dir / safe_name
        if not target.is_file() and mod not in seen_mods:
            seen_mods.add(mod)
            missing_mods.append((mod, target))

    if missing_mods:
        print(f"[defillama] fetching {len(missing_mods)} protocol adapters...", file=sys.stderr, flush=True)

        def _fetch_mod(item: Tuple[str, Path]) -> None:
            mod, dest = item
            txt = _http_get_text(f"https://raw.githubusercontent.com/DefiLlama/DefiLlama-Adapters/main/projects/{mod}", timeout=15)
            if txt is not None:
                dest.write_text(txt, encoding="utf-8")

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool_exec:
            list(pool_exec.map(_fetch_mod, missing_mods))

    candidates: List[Dict[str, Any]] = []
    for canon_chain, js_keys, p in selected_meta:
        mod = str(p.get("module") or "").lstrip("/")
        dest = adapters_dir / mod.replace("/", "__")
        if not dest.is_file():
            continue
        js_txt = dest.read_text(encoding="utf-8", errors="replace")
        addrs = extract_adapter_chain_addresses(js_txt, js_keys, limit=2)
        if not addrs:
            continue
        listed_date = datetime.datetime.fromtimestamp(int(p["listedAt"]), tz=datetime.timezone.utc).strftime("%Y-%m-%d")
        slug = slugify(str(p.get("slug") or p.get("name") or "protocol"))
        candidates.append(
            {
                "unit_id": f"matched-dl-{slug}-{canon_chain}",
                "name": str(p.get("name") or slug),
                "slug": slug,
                "chain": canon_chain,
                "addresses": addrs,
                "date": listed_date,
                "archetype": str(p.get("category") or "defi").lower(),
                "url": str(p.get("url") or f"https://defillama.com/protocol/{slug}"),
                "source_name": "defillama+etherscan_v2",
            }
        )
    return candidates


def collect_neg_matched(
    provider: EtherscanV2Provider,
    source_cache: SourceCache,
    *,
    defillama_candidates: List[Dict[str, Any]],
    pos_exploit_addrs: set,
    verify_sources: bool,
    author_texts: Dict[str, str],
    fetched_at: str,
) -> List[Dict[str, Any]]:
    """Collect verified, clean 2024+ NEG-MATCHED units across curated + DeFiLlama candidates."""
    units: List[Dict[str, Any]] = []
    chain_counts: collections.Counter = collections.Counter()
    used_addrs = set(pos_exploit_addrs)

    def _try_add(
        unit_id: str,
        name: str,
        chain: str,
        addrs: List[str],
        date_str: str,
        url: str,
        source_name: str,
        enforce_non_safe_and_len: bool,
    ) -> None:
        if chain_counts[chain] >= NEG_MATCHED_CHAIN_QUOTAS.get(chain, 12):
            return
        for addr in addrs:
            low = addr.lower()
            if low in used_addrs:
                continue
            info = source_cache.get(provider, chain, addr, allow_network=verify_sources)
            if not info or not info.get("verified"):
                continue

            cname_low = str(info.get("contract_name") or "").lower()
            impl_raw = info.get("implementation")
            impl = impl_raw if impl_raw and impl_raw.lower() != low else None
            impl_info = (
                source_cache.get(provider, chain, impl, allow_network=verify_sources)
                if impl
                else None
            )
            eff_len = max(
                int(info.get("source_len") or 0),
                int((impl_info or {}).get("source_len") or 0),
            )
            if enforce_non_safe_and_len:
                if cname_low in SAFE_WALLET_NAMES and not impl_info:
                    continue
                if eff_len < 1500:
                    continue

            closure = [
                {
                    "address": addr,
                    "name": info.get("contract_name") or name,
                    "role": "primary_contract",
                    "verified": True,
                    "compiler": info.get("compiler") or "",
                    "proxy_implementation": impl,
                }
            ]
            if impl and impl_info:
                closure.append(
                    {
                        "address": impl,
                        "name": impl_info.get("contract_name") or "Implementation",
                        "role": "proxy_implementation",
                        "verified": bool(impl_info.get("verified")),
                        "compiler": impl_info.get("compiler") or "",
                        "proxy_implementation": impl_info.get("implementation"),
                    }
                )
            for c in closure:
                used_addrs.add(c["address"].lower())

            seen, ev = check_seen_by_authors(name, [c["address"] for c in closure], author_texts)
            chain_counts[chain] += 1
            units.append(
                {
                    "unit_id": unit_id,
                    "category": "NEG-MATCHED",
                    "tier": "tier1",
                    "chain": chain,
                    "date": date_str,
                    "year_stratum": date_str[:4],
                    "fork_block": None,
                    "closure_addresses": closure,
                    "contract_count": len(closure),
                    "source": {
                        "kind": "onchain_verified",
                        "repo": None,
                        "commit": None,
                        "tag": None,
                        "verified": True,
                        "poc_relpath": None,
                    },
                    "ground_truth": {
                        "label_status": "no_known_crit_high_at_freeze",
                        "root_contract": None,
                        "root_function": None,
                        "mechanism_class": None,
                        "proof_class": None,
                        "attack_tx": None,
                        "paired_unit_id": None,
                    },
                    "seen_by_authors": seen,
                    "seen_evidence": ev,
                    "provenance": {
                        "source_name": source_name,
                        "source_url": url,
                        "fetched_at": fetched_at,
                        "license": "onchain-verified-source",
                    },
                }
            )
            return

    for spec in NEG_MATCHED_PROTOCOLS:
        _try_add(
            spec["unit_id"],
            spec["name"],
            spec["chain"],
            [spec["address"]],
            spec["date"],
            spec["url"],
            "etherscan_v2",
            enforce_non_safe_and_len=False,
        )

    for cand in defillama_candidates:
        _try_add(
            cand["unit_id"],
            cand["name"],
            cand["chain"],
            cand["addresses"],
            cand["date"],
            cand["url"],
            cand["source_name"],
            enforce_non_safe_and_len=True,
        )

    return units


def collect_tier3_cases(fetched_at: str) -> List[Dict[str, Any]]:
    units: List[Dict[str, Any]] = []
    for c in TIER3_CASES:
        slug = c["slug"]
        units.append(
            {
                "unit_id": f"case-{slug}",
                "category": "CASE",
                "tier": "tier3",
                "chain": c["chain"],
                "date": c["date"],
                "year_stratum": c["date"][:4],
                "fork_block": None,
                "closure_addresses": [],
                "contract_count": 0,
                "source": {
                    "kind": "case_workspace",
                    "repo": None,
                    "commit": None,
                    "tag": None,
                    "verified": True,
                    "poc_relpath": f"output/{slug}",
                },
                "ground_truth": {
                    "label_status": "case_study",
                    "root_contract": None,
                    "root_function": None,
                    "mechanism_class": None,
                    "proof_class": None,
                    "attack_tx": None,
                    "paired_unit_id": None,
                },
                "seen_by_authors": True,
                "seen_evidence": [f"output/{slug}"],
                "provenance": {
                    "source_name": "invariant-auditor-case-study",
                    "source_url": f"output/{slug}",
                    "fetched_at": fetched_at,
                    "license": "internal-case-study",
                },
            }
        )
    return units


def render_funnel_md(corpus: Dict[str, Any]) -> str:
    f = corpus["funnel"]
    lines = [
        "# Benchmark Corpus Survival Funnel (2024-01-01 to Freeze)",
        "",
        f"- **Window:** `{corpus['window_start']}` → `{corpus['freeze_date']}`",
        f"- **DeFiHackLabs Commit:** `{corpus['defihacklabs_commit']}`",
        f"- **Generated At:** `{corpus.get('generated_at', '')}`",
        "",
        "## POS-EXPLOIT (DeFiHackLabs 2024+) Survival Funnel",
        "",
        "| Stage | Count | Share of Total |",
        "|---|---:|---:|",
    ]
    total = max(1, f["defihacklabs_2024_plus_total"])
    stages = [
        ("Raw 2024+ Solidity PoC files", f["defihacklabs_2024_plus_total"]),
        ("Parsed fork block & normalized chain", f["parsed_fork_and_chain"]),
        ("Supported Etherscan V2 EVM chain", f["supported_etherscan_v2_chain"]),
        ("Non-infra target address extracted", f["target_address_extracted"]),
        ("Verified victim source confirmed (Eligible)", f["verified_source_confirmed"]),
    ]
    for label, count in stages:
        lines.append(f"| {label} | {count} | {count * 100.0 / total:.1f}% |")

    lines.extend(["", "### Excluded by Reason", "", "| Reason | Count |", "|---|---:|"])
    for reason, cnt in sorted(f["excluded_by_reason"].items()):
        lines.append(f"| `{reason}` | {cnt} |")

    lines.extend(["", "## Corpus Summary by Category", "", "| Category | Eligible Units |", "|---|---:|"])
    cat_counts = collections.Counter(u["category"] for u in corpus["units"])
    for cat in ("POS-EXPLOIT", "POS-AUDIT", "NEG-TWIN", "NEG-MATCHED", "NEG-HARDENED", "CASE"):
        lines.append(f"| `{cat}` | {cat_counts.get(cat, 0)} |")

    neg_total = sum(cat_counts.get(c, 0) for c in ("NEG-TWIN", "NEG-MATCHED", "NEG-HARDENED"))
    lines.extend(
        [
            "",
            f"- **Total Negative Pool (`NEG-TWIN + NEG-MATCHED + NEG-HARDENED`):** **{neg_total}**",
        ]
    )

    neg_matched_chains = collections.Counter(
        u["chain"] for u in corpus["units"] if u["category"] == "NEG-MATCHED"
    )
    if neg_matched_chains:
        lines.extend(["", "### NEG-MATCHED by Chain", "", "| Chain | Units |", "|---|---:|"])
        for ch, cnt in sorted(neg_matched_chains.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"| `{ch}` | {cnt} |")

    seen_pos = sum(1 for u in corpus["units"] if u["category"] == "POS-EXPLOIT" and u["seen_by_authors"])
    unseen_pos = sum(1 for u in corpus["units"] if u["category"] == "POS-EXPLOIT" and not u["seen_by_authors"])
    lines.extend(
        [
            "",
            "## Eligible POS-EXPLOIT Breakdown",
            "",
            f"- `seen_by_authors == false`: **{unseen_pos}**",
            f"- `seen_by_authors == true`: **{seen_pos}**",
            "",
            "### By Year",
            "",
            "| Year | Eligible POS-EXPLOIT |",
            "|---|---:|",
        ]
    )
    for yr, cnt in sorted(f["by_year"].items()):
        lines.append(f"| {yr} | {cnt} |")

    lines.extend(["", "### By Chain", "", "| Chain | Eligible POS-EXPLOIT |", "|---|---:|"])
    for ch, cnt in sorted(f["by_chain"].items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"| `{ch}` | {cnt} |")
    lines.append("")
    return "\n".join(lines)


def build_corpus(args: argparse.Namespace) -> Dict[str, Any]:
    cache_dir = (REPO_ROOT / args.cache_dir) if not Path(args.cache_dir).is_absolute() else Path(args.cache_dir)
    dhl_dir = (
        (REPO_ROOT / args.defihacklabs_dir)
        if not Path(args.defihacklabs_dir).is_absolute()
        else Path(args.defihacklabs_dir)
    )
    commit_sha = ensure_defihacklabs(dhl_dir, args.defihacklabs_commit, args.clone_defihacklabs)

    fetched_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    author_texts = load_author_reference_corpus(REPO_ROOT)
    provider = EtherscanV2Provider()
    source_cache = SourceCache(cache_dir)

    test_root = dhl_dir / "src" / "test"
    sol_files = sorted(test_root.glob("202[456]-*/*.sol"))
    if args.max_exploits is not None:
        sol_files = sol_files[: args.max_exploits]

    parsed_rows: List[Tuple[int, Path, str, Dict[str, Any]]] = []
    for idx, sol_path in enumerate(sol_files, 1):
        rel = str(sol_path.relative_to(dhl_dir)).replace("\\", "/")
        rel_from_test = str(sol_path.relative_to(test_root)).replace("\\", "/")
        parsed = parse_poc_file(sol_path, rel_from_test)
        parsed_rows.append((idx, sol_path, rel, parsed))

    excluded_slugs = {
        slugify(c["slug"]) for c in TIER3_CASES
    } | {
        slugify(spec["name"]) for spec in NEG_MATCHED_PROTOCOLS
    } | {
        "morpho-blue", "uniswap-v4", "euler-v2", "spark-liquidity-layer", "ethena-usde",
        "ethena", "ether.fi", "etherfi", "pendle", "aerodrome", "infinifi", "gmx", "shift",
    }
    for _idx, sol_path, _rel, _parsed in parsed_rows:
        stem = re.sub(r"(_exp\d*|_exploit\d*)$", "", sol_path.stem.lower())
        excluded_slugs.add(slugify(stem))

    defillama_candidates = fetch_defillama_candidates(
        cache_dir,
        window_start=args.window_start,
        freeze_date=args.freeze_date,
        excluded_slugs=excluded_slugs,
        skip_defillama=getattr(args, "skip_defillama", False),
    )

    if args.verify_sources and provider.configured:
        workers = getattr(args, "workers", 4)
        rps = getattr(args, "rps", 4.0)
        # Resolve missing fork_block from attack_tx receipt (~15 PoCs use createSelectFork(chain, txHash))
        for _idx, _sp, _rel, parsed in parsed_rows:
            if (
                args.window_start[:7] <= parsed["date"] <= args.freeze_date[:7]
                and parsed["chain"] in SUPPORTED_ETHERSCAN_V2_CHAINS
                and parsed["fork_block"] is None
                and parsed["attack_tx"]
            ):
                receipt = provider.get_tx_receipt(parsed["attack_tx"], chain=parsed["chain"])
                time.sleep(0.22)
                if receipt and receipt.get("blockNumber"):
                    try:
                        blk = int(str(receipt["blockNumber"]), 16)
                        if blk > 0:
                            parsed["fork_block"] = blk - 1
                    except Exception:
                        pass

        pass1_pairs: List[Tuple[str, str]] = []
        for _idx, _sp, _rel, parsed in parsed_rows:
            if (
                args.window_start[:7] <= parsed["date"] <= args.freeze_date[:7]
                and parsed["chain"] in SUPPORTED_ETHERSCAN_V2_CHAINS
                and parsed["fork_block"] is not None
            ):
                for addr in parsed["candidate_addresses"]:
                    pass1_pairs.append((parsed["chain"], addr))
        for spec in NEG_MATCHED_PROTOCOLS:
            pass1_pairs.append((spec["chain"], spec["address"]))
        for cand in defillama_candidates:
            for addr in cand["addresses"]:
                pass1_pairs.append((cand["chain"], addr))
        source_cache.prefetch_many(pass1_pairs, provider, workers=workers, rps=rps)

        pass2_pairs: List[Tuple[str, str]] = []
        for ch, addr in pass1_pairs:
            info = source_cache.meta.get(f"{ch.lower()}:{addr.lower()}")
            if info and info.get("implementation"):
                pass2_pairs.append((ch, info["implementation"]))
        source_cache.prefetch_many(pass2_pairs, provider, workers=workers, rps=rps)

    excluded: collections.Counter = collections.Counter()
    parsed_fork_and_chain = 0
    supported_chain = 0
    target_extracted = 0
    verified_confirmed = 0
    by_year: collections.Counter = collections.Counter()
    by_chain: collections.Counter = collections.Counter()

    pos_exploit_units: List[Dict[str, Any]] = []
    used_ids: collections.Counter = collections.Counter()

    for idx, sol_path, rel, parsed in parsed_rows:
        # Window filter using YYYY-MM vs freeze_date YYYY-MM
        if parsed["date"] < args.window_start[:7] or parsed["date"] > args.freeze_date[:7]:
            excluded["outside_window"] += 1
            continue

        if not parsed["chain"] or parsed["fork_block"] is None:
            excluded["missing_fork_or_chain"] += 1
            continue
        parsed_fork_and_chain += 1

        chain = parsed["chain"]
        if chain not in SUPPORTED_ETHERSCAN_V2_CHAINS:
            excluded["unsupported_etherscan_v2_chain"] += 1
            continue
        supported_chain += 1

        candidates = parsed["candidate_addresses"]
        if not candidates:
            excluded["no_target_address_extracted"] += 1
            continue
        target_extracted += 1

        closure: List[Dict[str, Any]] = []
        seen_closure_addrs = set()
        for c_idx, addr in enumerate(candidates):
            info = source_cache.get(provider, chain, addr, allow_network=args.verify_sources)
            if not info:
                continue
            low = addr.lower()
            if low not in seen_closure_addrs:
                seen_closure_addrs.add(low)
                closure.append(
                    {
                        "address": addr,
                        "name": info.get("contract_name") or f"Target{c_idx + 1}",
                        "role": "primary_target" if c_idx == 0 else "related_contract",
                        "verified": bool(info.get("verified")),
                        "compiler": info.get("compiler") or "",
                        "proxy_implementation": info.get("implementation"),
                    }
                )
            impl = info.get("implementation")
            if impl and impl.lower() not in seen_closure_addrs:
                impl_info = source_cache.get(provider, chain, impl, allow_network=args.verify_sources)
                if impl_info:
                    seen_closure_addrs.add(impl.lower())
                    closure.append(
                        {
                            "address": impl,
                            "name": impl_info.get("contract_name") or "ProxyImplementation",
                            "role": "proxy_implementation",
                            "verified": bool(impl_info.get("verified")),
                            "compiler": impl_info.get("compiler") or "",
                            "proxy_implementation": impl_info.get("implementation"),
                        }
                    )

        verified_entries = [c for c in closure if c["verified"]]
        if not verified_entries:
            excluded["unverified_source_or_lookup_failed"] += 1
            continue

        verified_confirmed += 1
        by_year[parsed["year_stratum"]] += 1
        by_chain[chain] += 1

        stem_slug = slugify(f"{parsed['date']}-{sol_path.stem}")
        used_ids[stem_slug] += 1
        unit_id = stem_slug if used_ids[stem_slug] == 1 else f"{stem_slug}-{used_ids[stem_slug]}"
        seen_flag, seen_ev = check_seen_by_authors(sol_path.stem, [c["address"] for c in closure], author_texts)

        pos_exploit_units.append(
            {
                "unit_id": unit_id,
                "category": "POS-EXPLOIT",
                "tier": "tier1",
                "chain": chain,
                "date": parsed["date"],
                "year_stratum": parsed["year_stratum"],
                "fork_block": parsed["fork_block"],
                "closure_addresses": closure,
                "contract_count": len(closure),
                "source": {
                    "kind": "onchain_verified",
                    "repo": "SunWeb3Sec/DeFiHackLabs",
                    "commit": commit_sha,
                    "tag": None,
                    "verified": True,
                    "poc_relpath": rel,
                },
                "ground_truth": {
                    "label_status": "verified_exploit",
                    "root_contract": verified_entries[0]["address"],
                    "root_function": None,
                    "mechanism_class": None,
                    "proof_class": None,
                    "attack_tx": parsed["attack_tx"],
                    "paired_unit_id": None,
                },
                "seen_by_authors": seen_flag,
                "seen_evidence": seen_ev,
                "provenance": {
                    "source_name": "defihacklabs",
                    "source_url": f"https://github.com/SunWeb3Sec/DeFiHackLabs/blob/{commit_sha}/{rel}",
                    "fetched_at": fetched_at,
                    "license": "DeFiHackLabs-reference",
                },
            }
        )
        if args.verify_sources and idx % 50 == 0:
            print(
                f"[progress] {idx}/{len(sol_files)} scanned | verified={verified_confirmed} | live_api_calls={source_cache.live_calls}",
                file=sys.stderr,
                flush=True,
            )

    gh_units, contest_repos_scanned = collect_github_contests(
        cache_dir,
        freeze_date=args.freeze_date,
        skip_github=args.skip_github,
        author_texts=author_texts,
        fetched_at=fetched_at,
    )
    hardened_units = collect_neg_hardened(
        cache_dir,
        window_start=args.window_start,
        freeze_date=args.freeze_date,
        skip_github=args.skip_github,
        fetched_at=fetched_at,
    )
    pos_exploit_addrs = {
        c["address"].lower()
        for u in pos_exploit_units
        for c in u.get("closure_addresses") or []
    }
    matched_units = collect_neg_matched(
        provider,
        source_cache,
        defillama_candidates=defillama_candidates,
        pos_exploit_addrs=pos_exploit_addrs,
        verify_sources=args.verify_sources,
        author_texts=author_texts,
        fetched_at=fetched_at,
    )
    case_units = collect_tier3_cases(fetched_at)

    source_cache.save()

    all_units = pos_exploit_units + gh_units + matched_units + hardened_units + case_units
    pos_audit_cnt = sum(1 for u in gh_units if u["category"] == "POS-AUDIT")
    neg_twin_cnt = sum(1 for u in gh_units if u["category"] == "NEG-TWIN")

    corpus: Dict[str, Any] = {
        "schema_version": "1.0.0",
        "window_start": args.window_start,
        "freeze_date": args.freeze_date,
        "generated_at": fetched_at,
        "defihacklabs_commit": commit_sha,
        "funnel": {
            "defihacklabs_2024_plus_total": len(sol_files),
            "parsed_fork_and_chain": parsed_fork_and_chain,
            "supported_etherscan_v2_chain": supported_chain,
            "target_address_extracted": target_extracted,
            "verified_source_confirmed": verified_confirmed,
            "excluded_by_reason": dict(sorted(excluded.items())),
            "by_year": dict(sorted(by_year.items())),
            "by_chain": dict(sorted(by_chain.items())),
            "contest_repos_scanned": contest_repos_scanned,
            "pos_audit_count": pos_audit_cnt,
            "neg_twin_count": neg_twin_cnt,
            "neg_matched_count": len(matched_units),
            "neg_hardened_count": len(hardened_units),
            "case_count": len(case_units),
        },
        "units": all_units,
    }
    return corpus


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Invariant Auditor 2024+ Benchmark Corpus")
    parser.add_argument("--defihacklabs-dir", default="benchmarks/.cache/defihacklabs", help="Path to DeFiHackLabs clone")
    parser.add_argument("--defihacklabs-commit", default=DEFAULT_DEFIHACKLABS_COMMIT, help="Pinned DeFiHackLabs commit SHA")
    parser.add_argument("--clone-defihacklabs", action="store_true", help="Clone/checkout pinned DeFiHackLabs if missing")
    parser.add_argument("--window-start", default=DEFAULT_WINDOW_START, help="Measurement window start (YYYY-MM-DD)")
    parser.add_argument("--freeze-date", default=DEFAULT_FREEZE_DATE, help="Measurement freeze date (YYYY-MM-DD)")
    parser.add_argument("--cache-dir", default="benchmarks/.cache", help="Gitignored cache directory")
    parser.add_argument("--output", default="benchmarks/corpus.json", help="Output corpus JSON path")
    parser.add_argument("--funnel-md", default="benchmarks/FUNNEL.md", help="Output survival funnel Markdown path")
    parser.add_argument("--verify-sources", action="store_true", help="Query Etherscan V2 getsourcecode for verification")
    parser.add_argument("--skip-github", action="store_true", help="Skip GitHub API contest/hardened collection")
    parser.add_argument("--skip-defillama", action="store_true", help="Skip DeFiLlama NEG-MATCHED expansion")
    parser.add_argument("--max-exploits", type=int, default=None, help="Optional cap on DeFiHackLabs PoCs for testing")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent worker threads for Etherscan prefetch (default: 4)")
    parser.add_argument("--rps", type=float, default=4.0, help="Max Etherscan requests per second (default: 4.0)")
    args = parser.parse_args()

    corpus = build_corpus(args)
    out_path = (REPO_ROOT / args.output) if not Path(args.output).is_absolute() else Path(args.output)
    funnel_path = (REPO_ROOT / args.funnel_md) if not Path(args.funnel_md).is_absolute() else Path(args.funnel_md)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    funnel_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(corpus, indent=2) + "\n", encoding="utf-8")
    funnel_path.write_text(render_funnel_md(corpus), encoding="utf-8")

    f = corpus["funnel"]
    print(
        f"[OK] Wrote {out_path.relative_to(REPO_ROOT)} ({len(corpus['units'])} total units) & {funnel_path.relative_to(REPO_ROOT)}"
    )
    print(
        f"[FUNNEL] 2024+ total={f['defihacklabs_2024_plus_total']} -> fork/chain={f['parsed_fork_and_chain']} "
        f"-> supported_v2={f['supported_etherscan_v2_chain']} -> target={f['target_address_extracted']} "
        f"-> verified={f['verified_source_confirmed']} | excluded={f['excluded_by_reason']}"
    )
    print(
        f"[OTHER] POS-AUDIT={f['pos_audit_count']}, NEG-TWIN={f['neg_twin_count']}, "
        f"NEG-MATCHED={f['neg_matched_count']}, NEG-HARDENED={f['neg_hardened_count']}, CASE={f['case_count']}"
    )


if __name__ == "__main__":
    main()
