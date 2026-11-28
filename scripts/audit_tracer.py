#!/usr/bin/env python3
"""
================================================================================
Universal On-Chain Asset & Deployer Forensic Tracer (`audit_tracer.py`)
================================================================================
Standard: Cryptographic Asset Tracing Standard | SlowMist Forensics | AML 3-Hop Rule
Zero external dependencies (Python 3.8+ standard library only).

Capabilities:
  - Milestone 1.5 (--mode genesis / cluster):
      * Deployer & Implementation Creator Resolution (Etherscan V2 + Blockscout V2)
      * True Multi-Hop Origin Tracing (up to --max-hops, default 3)
      * Exploiter / Sanctions Attribution (Offline Registry, MetaSleuth v3, Chainalysis)
      * Provider Provenance Tracking (never reports clean when unverified)
  - Milestone 4.5 (--mode tx):
      * Pinned-Block Exploit Transaction Decoding & Transfer Log Aggregation
      * Zero-Net Flash-Loan Principal Exclusion
      * Dual-Derived Loss Reconciliation (Event Log Sum vs. Pre/Post balanceOf Snapshot)
================================================================================
"""

import argparse
import json
import os
import sys
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# Ensure sibling `intel/` package resolves regardless of working directory
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from intel.env_loader import get_secret, redact_secret_url  # noqa: E402
from intel.providers import (  # noqa: E402
    BLOCKSCOUT_APIS,
    KNOWN_DIRECTORIES,
    IntelAggregator,
)

EXPLORER_WEB = {
    "eth": "https://eth.blockscout.com",
    "ethereum": "https://eth.blockscout.com",
    "bsc": "https://bscscan.com",
    "arbitrum": "https://arbitrum.blockscout.com",
    "base": "https://base.blockscout.com",
    "polygon": "https://polygon.blockscout.com",
    "optimism": "https://optimism.blockscout.com",
}

EXPLORER_APIS = BLOCKSCOUT_APIS

KNOWN_CREATE2_FACTORIES = {
    "0x4e59b44847b379578588920ca78fbf26c0b4956c",  # ERC-2470 Singleton Factory
    "0x0000000000ffe8b47b3e2130213b802212439497",  # ImmutableCreate2Factory
    "0xba5ed099633d3b313e4d5f7bdc1305d3c28ba5ed",  # CreateX
}

TRANSFER_TOPIC0 = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
BALANCE_OF_SELECTOR = "0x70a08231"
SYMBOL_SELECTOR = "0x95d89b41"
DECIMALS_SELECTOR = "0x313ce567"


def _rpc_call(rpc_url: str, method: str, params: list, timeout: int = 15) -> Optional[Any]:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    req = urllib.request.Request(
        rpc_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "InvariantAuditor/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if "error" in data:
                return None
            return data.get("result")
    except Exception:
        return None


def _decode_uint(raw_hex: Optional[str]) -> Optional[int]:
    if not raw_hex or raw_hex == "0x":
        return None
    try:
        return int(raw_hex, 16)
    except ValueError:
        return None


def _decode_string(raw_hex: Optional[str]) -> Optional[str]:
    if not raw_hex or raw_hex == "0x" or len(raw_hex) < 130:
        return None
    try:
        data = bytes.fromhex(raw_hex[2:])
        offset = int.from_bytes(data[0:32], "big")
        length = int.from_bytes(data[offset : offset + 32], "big")
        return data[offset + 32 : offset + 32 + length].decode("utf-8", errors="ignore").strip("\x00")
    except Exception:
        return None


class DeployerTracer:
    """Milestone 1.5: Deployer genesis, 3-hop funder origin, and exploiter attribution."""

    def __init__(
        self,
        target_address: str,
        chain: str = "eth",
        *,
        extra_addresses: Optional[List[str]] = None,
        max_hops: int = 3,
        intel: Optional[IntelAggregator] = None,
    ):
        self.target = target_address
        self.chain = chain.lower()
        self.extra_addresses = [a for a in (extra_addresses or []) if a and a.startswith("0x")]
        self.max_hops = max(1, min(int(max_hops), 5))
        self.intel = intel or IntelAggregator()
        self.report_data: Dict[str, Any] = {
            "target": target_address,
            "chain": self.chain,
            "is_contract": False,
            "proxy_creator": None,
            "impl_creator": None,
            "deployer": None,
            "creation_tx": None,
            "creation_time": None,
            "extra_addresses": self.extra_addresses,
            "genesis_tx": None,
            "genesis_from": None,
            "genesis_val": 0.0,
            "genesis_time": None,
            "genesis_entity": None,
            "inflows": [],
            "hop_trail": [],
            "exploiter_hits": [],
            "cluster_deployments": [],
            "address_labels": {},
            "providers": self.intel.provider_status(),
            "aml_score": 0,
            "risk_level": "LOW",
            "high_risk_warning": False,
            "blocking": False,
            "kill_switch": False,
            "findings": [],
        }

    def _fetch_txs(self, address: str) -> List[Dict[str, Any]]:
        if self.intel.etherscan.configured:
            txs = self.intel.etherscan.get_transactions(address, chain=self.chain, sort="asc", offset=200)
            if txs:
                return txs
        return self.intel.blockscout.get_transactions(address, chain=self.chain, max_pages=6)

    def run(self) -> Dict[str, Any]:
        sys.stderr.write(f"[*] Starting on-chain forensic trace for: {self.target} (Chain: {self.chain})\n")

        # 1. Target Archaeology (Etherscan V2 first to avoid CREATE2 factory masking, Blockscout fallback)
        target_info = self.intel.blockscout.get_address_info(self.target, chain=self.chain) or {}
        self.report_data["is_contract"] = bool(target_info.get("is_contract", False))
        bs_creator = target_info.get("creator_address_hash")
        creation_tx = target_info.get("creation_tx_hash") or target_info.get("creation_transaction_hash")

        creator_addr = None
        if self.intel.etherscan.configured:
            es_creation = self.intel.etherscan.get_contract_creation(self.target, chain=self.chain)
            if es_creation:
                es_creator, es_tx = es_creation
                if es_creator:
                    creator_addr = es_creator
                    creation_tx = es_tx or creation_tx
                    self.report_data["is_contract"] = True

        if not creator_addr:
            creator_addr = bs_creator

        if bs_creator and bs_creator.lower() in KNOWN_CREATE2_FACTORIES:
            self.report_data["factory_deployer"] = bs_creator
            if creator_addr and creator_addr.lower() in KNOWN_CREATE2_FACTORIES:
                self.report_data["findings"].append(
                    f"CREATE2 Factory Masking: Creator resolved to `{creator_addr}` (known CREATE2 singleton factory). Supply Etherscan API key or inspect creation tx `{creation_tx}` to recover original EOA sender."
                )

        impls = target_info.get("implementations") or []
        if impls:
            impl_addr = impls[0].get("address_hash")
            self.report_data["impl_address"] = impl_addr
            if impl_addr:
                impl_creator = None
                if self.intel.etherscan.configured:
                    es_impl = self.intel.etherscan.get_contract_creation(impl_addr, chain=self.chain)
                    if es_impl and es_impl[0]:
                        impl_creator = es_impl[0]
                if not impl_creator:
                    impl_info = self.intel.blockscout.get_address_info(impl_addr, chain=self.chain) or {}
                    impl_creator = impl_info.get("creator_address_hash")
                self.report_data["impl_creator"] = impl_creator

        primary_deployer = creator_addr if creator_addr else self.target
        self.report_data["proxy_creator"] = creator_addr
        self.report_data["deployer"] = primary_deployer
        self.report_data["creation_tx"] = creation_tx

        # 2. Load deployer transactions (ascending when Etherscan is configured)
        all_txs = self._fetch_txs(primary_deployer)

        # 3. Extract inflows & contract deployments
        inflows: List[Dict[str, Any]] = []
        cluster_creations: List[Dict[str, Any]] = []
        for tx in all_txs:
            to_addr = tx.get("to")
            if to_addr and to_addr.lower() == primary_deployer.lower():
                inflows.append(tx)
            created = tx.get("created_contract")
            if to_addr is None or created:
                c_hash = created or "Unknown"
                cluster_creations.append({
                    "tx_hash": tx.get("hash"),
                    "contract": c_hash,
                    "timestamp": tx.get("timestamp"),
                })
                if c_hash.lower() == self.target.lower():
                    self.report_data["creation_tx"] = tx.get("hash") or creation_tx
                    self.report_data["creation_time"] = tx.get("timestamp")

        self.report_data["cluster_deployments"] = cluster_creations[:15]

        # Sort chronological inflows (oldest first)
        inflows_sorted = sorted(
            [inf for inf in inflows if inf.get("timestamp") is not None],
            key=lambda x: str(x.get("timestamp", "")),
        )

        # 4. Multi-hop BFS origin trace up to max_hops (bounded to max 15 nodes)
        hop_edges: List[Dict[str, Any]] = []
        visited_addrs: Set[str] = {primary_deployer.lower()}
        queue: deque = deque()

        for inf in inflows_sorted[:3]:
            src = (inf.get("from") or "").lower()
            if src and src not in visited_addrs:
                edge = {
                    "hop": 1,
                    "from": src,
                    "to": primary_deployer.lower(),
                    "hash": inf.get("hash", ""),
                    "value": (inf.get("value_wei") or 0) / 1e18,
                    "timestamp": inf.get("timestamp"),
                }
                hop_edges.append(edge)
                if src not in KNOWN_DIRECTORIES:
                    visited_addrs.add(src)
                    queue.append((src, 2))

        max_nodes = 15
        while queue and len(visited_addrs) < max_nodes:
            curr_addr, depth = queue.popleft()
            if depth > self.max_hops:
                continue
            # Do not expand known high-fanout hubs or contracts
            quick_off = self.intel.offline.lookup(curr_addr)
            if quick_off or curr_addr in KNOWN_DIRECTORIES:
                continue
            hop_txs = self._fetch_txs(curr_addr)
            hop_inflows = sorted(
                [t for t in hop_txs if (t.get("to") or "").lower() == curr_addr and t.get("timestamp") is not None],
                key=lambda x: str(x.get("timestamp", "")),
            )
            for hinf in hop_inflows[:2]:
                src = (hinf.get("from") or "").lower()
                if not src or src == curr_addr:
                    continue
                hop_edges.append({
                    "hop": depth,
                    "from": src,
                    "to": curr_addr,
                    "hash": hinf.get("hash", ""),
                    "value": (hinf.get("value_wei") or 0) / 1e18,
                    "timestamp": hinf.get("timestamp"),
                })
                if src not in visited_addrs and depth < self.max_hops and len(visited_addrs) < max_nodes:
                    visited_addrs.add(src)
                    queue.append((src, depth + 1))

        # 5. Batch-label all scoped & traced addresses via IntelAggregator
        all_to_label: List[str] = [self.target, primary_deployer]
        if self.report_data.get("impl_creator"):
            all_to_label.append(self.report_data["impl_creator"])
        all_to_label.extend(self.extra_addresses)
        for edge in hop_edges:
            all_to_label.append(edge["from"])
        for inf in inflows_sorted[:10]:
            if inf.get("from"):
                all_to_label.append(inf["from"])

        labels = self.intel.lookup_labels(all_to_label, chain=self.chain)
        self.report_data["address_labels"] = labels

        # Enrich direct inflows
        self.report_data["inflows"] = []
        for inf in inflows_sorted:
            from_h = (inf.get("from") or "").lower()
            ent = labels.get(from_h, {"name": "Unlabeled / Private EOA", "category": "EOA", "risk_weight": 40, "provenance_list": []})
            self.report_data["inflows"].append({
                "hash": inf.get("hash"),
                "from": from_h,
                "value": (inf.get("value_wei") or 0) / 1e18,
                "timestamp": inf.get("timestamp"),
                "entity": ent["name"],
                "category": ent["category"],
                "risk_weight": ent["risk_weight"],
                "provenance": ent.get("provenance_list", []),
            })

        # Enrich hop_trail
        for edge in hop_edges:
            ent = labels.get(edge["from"], {"name": "Unlabeled / Private EOA", "category": "EOA", "risk_weight": 40, "provenance_list": []})
            edge["entity"] = ent["name"]
            edge["category"] = ent["category"]
            edge["risk_weight"] = ent["risk_weight"]
            edge["provenance"] = ent.get("provenance_list", [])
        self.report_data["hop_trail"] = hop_edges

        if self.report_data["inflows"]:
            genesis = self.report_data["inflows"][0]
            self.report_data["genesis_tx"] = genesis["hash"]
            self.report_data["genesis_from"] = genesis["from"]
            self.report_data["genesis_val"] = genesis["value"]
            self.report_data["genesis_time"] = genesis["timestamp"]
            self.report_data["genesis_entity"] = genesis["entity"]

        # Check operational coupling between proxy deployer and implementation deployer
        if self.report_data.get("impl_creator") and self.report_data["impl_creator"].lower() != primary_deployer.lower():
            impl_dep = self.report_data["impl_creator"].lower()
            for tx in all_txs:
                if (tx.get("to") or "").lower() == impl_dep:
                    self.report_data["findings"].append(
                        f"Direct Operational Coupling: Proxy deployer (`{primary_deployer}`) funded implementation deployer (`{impl_dep}`) via `{tx.get('hash')}`."
                    )
                    break

        # 6. Exploiter / Sanctions Attribution + AML Risk Score
        exploiter_hits: List[Dict[str, Any]] = []
        direct_roles: List[Tuple[str, str]] = [("target", self.target.lower()), ("deployer", primary_deployer.lower())]
        if self.report_data.get("impl_creator"):
            direct_roles.append(("impl_creator", self.report_data["impl_creator"].lower()))
        for idx, ex in enumerate(self.extra_addresses, 1):
            direct_roles.append((f"privileged_addr_{idx}", ex.lower()))

        seen_hits: Set[Tuple[str, str]] = set()
        for role, addr in direct_roles:
            lbl = labels.get(addr)
            if lbl and lbl.get("category") in ("EXPLOITER", "SANCTIONED", "PHISHING"):
                if (role, addr) not in seen_hits:
                    seen_hits.add((role, addr))
                    exploiter_hits.append({
                        "scope": f"DIRECT ({role})",
                        "hop": 0,
                        "address": addr,
                        "entity": lbl["name"],
                        "category": lbl["category"],
                        "provenance": lbl.get("provenance_list", []),
                        "tx_hash": None,
                    })

        for edge in hop_edges:
            if edge.get("category") in ("EXPLOITER", "SANCTIONED", "PHISHING"):
                key = (f"hop_{edge['hop']}", edge["from"])
                if key not in seen_hits:
                    seen_hits.add(key)
                    exploiter_hits.append({
                        "scope": f"FUNDER (Hop {edge['hop']})",
                        "hop": edge["hop"],
                        "address": edge["from"],
                        "entity": edge["entity"],
                        "category": edge["category"],
                        "provenance": edge.get("provenance", []),
                        "tx_hash": edge["hash"],
                    })

        self.report_data["exploiter_hits"] = exploiter_hits

        score = 0
        risk_flags: List[str] = []

        has_mixer = any(inf["category"] == "MIXER" for inf in self.report_data["inflows"]) or any(
            edge["category"] == "MIXER" for edge in hop_edges
        )
        has_cex = any(inf["category"] == "CEX" for inf in self.report_data["inflows"])
        has_bridge = any(inf["category"] == "BRIDGE" for inf in self.report_data["inflows"])

        if exploiter_hits:
            score = 100
            for hit in exploiter_hits:
                risk_flags.append(
                    f"🚨 CRITICAL EXPLOITER/SANCTION HIT [{hit['scope']}]: `{hit['address']}` -> {hit['entity']} ({hit['category']}) via {hit['provenance']}"
                )
        elif has_mixer:
            score += 90
            risk_flags.append("🚨 CRITICAL: Deployer or multi-hop funder traced to Privacy Mixer (Tornado/Railgun).")
        elif has_cex:
            score += 10
            risk_flags.append("🟢 POSITIVE: Deployer gas sourced from Tier-1 Centralized Exchange hot wallet.")
        elif has_bridge:
            score += 35
            risk_flags.append("🟡 MEDIUM: Deployer funded via cross-chain bridge; origin chain identity obfuscated.")
        else:
            score += 45
            risk_flags.append("🟡 ELEVATED: Deployer funded by unlabeled / private EOAs (no direct CEX attribution).")

        if not exploiter_hits:
            if len(all_txs) < 5:
                score += 20
                risk_flags.append("🟠 FRESH WALLET: Deployer has < 5 transactions on record.")
            elif len(all_txs) > 100:
                score = max(5, score - 10)
                risk_flags.append("🟢 MATURE WALLET: High transaction longevity (>100 historical txs).")

        if len(cluster_creations) > 10:
            risk_flags.append(f"ℹ️ SERIAL DEPLOYER: Deployer has launched {len(cluster_creations)} contracts on-chain.")

        self.report_data["aml_score"] = min(100, max(0, score))
        if self.report_data["aml_score"] >= 80:
            self.report_data["risk_level"] = "CRITICAL"
            self.report_data["high_risk_warning"] = True
            self.report_data["blocking"] = False
            self.report_data["kill_switch"] = False
        elif self.report_data["aml_score"] >= 50:
            self.report_data["risk_level"] = "HIGH"
        elif self.report_data["aml_score"] >= 25:
            self.report_data["risk_level"] = "MEDIUM"
        else:
            self.report_data["risk_level"] = "LOW"

        self.report_data["risk_flags"] = risk_flags
        return self.report_data

    def generate_markdown(self) -> str:
        d = self.report_data
        status_icon = "🟢" if d["risk_level"] == "LOW" else ("🟡" if d["risk_level"] == "MEDIUM" else "🔴")
        explorer_base = EXPLORER_WEB.get(d.get("chain", "eth"), EXPLORER_WEB["eth"])

        md: List[str] = [
            "# Forensic On-Chain & Deployer Investigation Report",
            "",
            f"> **Target Contract**: `{d['target']}`  ",
            f"> **Chain**: `{d['chain'].upper()}`  ",
            f"> **Primary Deployer EOA**: `{d['deployer']}`  ",
        ]
        if d.get("impl_creator"):
            md.append(f"> **Implementation Deployer**: `{d['impl_creator']}`  ")
        md.extend([
            f"> **Standard**: Cryptographic Asset Tracing Standard | {self.max_hops}-Hop Origin & Exploiter Attribution  ",
            f"> **Report Timestamp**: `{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}`  ",
            "",
            "---",
            "",
            "## 1. Executive Summary & AML Risk Score",
            "",
            "| Metric | Evaluation | Implication |",
            "| :--- | :---: | :--- |",
            f"| **AML Risk Score** | **{d['aml_score']} / 100** | Composite counterparty & origin risk score |",
            f"| **Risk Classification** | **{status_icon} {d['risk_level']}** | Pre-audit threat level |",
            f"| **Genesis Origin** | **{d.get('genesis_entity') or 'Unknown'}** | Earliest observed native gas source |",
            f"| **Exploiter / Sanction Hits** | **{len(d.get('exploiter_hits', []))}** | Direct or multi-hop overlap with known exploiters |",
            f"| **Counterparty Warning Gate** | **{'⚠️ HIGH-RISK WARNING (Non-Blocking)' if d.get('high_risk_warning') else '✅ PASS (Proceed)'}** | Attribution alerts never block technical code review |",
            "",
            "### Core Forensic Summary",
        ])
        for flag in d.get("risk_flags", []):
            md.append(f"- {flag}")
        for find in d.get("findings", []):
            md.append(f"- **Cluster Insight**: {find}")

        prov = d.get("providers", {})
        md.extend([
            "",
            "### Provider Provenance & Coverage",
            f"- **Checked**: {', '.join(prov.get('configured', [])) or 'None'}",
            f"- **NOT CHECKED (Unconfigured)**: {', '.join(prov.get('not_checked', [])) or 'None'}",
            "",
            "---",
            "",
            f"## 2. Deployer Genesis & Multi-Hop Funding Trail (Up to {self.max_hops} Hops)",
            "",
            "| Hop | From Address / Entity | To | Category | Value (Native) | Tx Hash | Provenance |",
            "| :---: | :--- | :--- | :---: | :---: | :---: | :--- |",
        ])

        trails = d.get("hop_trail") or []
        if trails:
            for edge in trails[:15]:
                tx_h = edge.get("hash") or ""
                tx_link = f"[`{tx_h[:10]}...`]({explorer_base}/tx/{tx_h})" if tx_h else "N/A"
                prov_str = ", ".join(edge.get("provenance") or [])
                md.append(
                    f"| **Hop {edge['hop']}** | `{edge['from']}`<br/>*({edge.get('entity', 'Unknown')})* | `{edge['to'][:10]}...` | `{edge.get('category', 'EOA')}` | `{edge.get('value', 0.0):.4f}` | {tx_link} | `{prov_str}` |"
                )
        else:
            md.append(
                f"| **Hop 1** | *No direct incoming transactions observed* | `{str(d.get('deployer'))[:10]}...` | `N/A` | `0.0000` | `{d.get('creation_tx') or 'N/A'}` | `explorer` |"
            )

        if d.get("creation_tx"):
            md.append(
                f"| **Creation** | Deployer `{str(d['deployer'])[:10]}...` | Target | `CONTRACT` | `0.0000` | [`{d['creation_tx'][:10]}...`]({explorer_base}/tx/{d['creation_tx']}) | `on-chain` |"
            )

        md.extend([
            "",
            "---",
            "",
            "## 3. Associated Protocol Cluster & Sibling Deployments",
            "",
            f"The deployer cluster initiated **{len(d.get('cluster_deployments', []))} observed contract deployments**:",
            "",
            "| Timestamp (UTC) | Deployed Contract Address | Deployment Tx Hash |",
            "| :--- | :--- | :--- |",
        ])
        for dep in d.get("cluster_deployments", [])[:8]:
            tx_h = dep.get("tx_hash") or ""
            md.append(
                f"| {dep.get('timestamp')} | [`{dep.get('contract')}`]({explorer_base}/address/{dep.get('contract')}) | [`{tx_h[:14]}...`]({explorer_base}/tx/{tx_h}) |"
            )

        md.extend(["", "---", "", "## 4. Downstream Audit Handoff Directives"])
        has_cex = any(inf.get("category") == "CEX" for inf in d.get("inflows", []))
        if d.get("high_risk_warning"):
            md.append("> [!WARNING]")
            md.append("> **HIGH COUNTERPARTY RISK WARNING (NON-BLOCKING)**: Deployer or funding lineage matched critical exploiter, sanction, or mixer indicators. Record this warning prominently in `WORKSPACE.md` and `00_IA_EXECUTIVE_CONVICTION.md`, and **continue** to Session 2 (Live RPC Storage Archaeology) and Session 3 (Scanner Triage).")
        elif d["risk_level"] == "HIGH":
            md.append("> [!WARNING]")
            md.append(f"> **ELEVATED COUNTERPARTY RISK ({d['aml_score']}/100, NON-BLOCKING)**: Deployer funding is unverified or fresh-wallet. Note in `WORKSPACE.md` and `00_IA_EXECUTIVE_CONVICTION.md`, and continue to Session 2.")
        elif has_cex:
            md.append("> [!NOTE]")
            md.append("> **COUNTERPARTY VERIFIED (LOW RISK)**: Deployer gas trail includes regulated CEX infrastructure and zero exploiter hits across checked providers. Proceed to Session 2 and Session 3.")
        else:
            md.append("> [!NOTE]")
            md.append(f"> **WARNING GATE CLEARED ({d['risk_level']} RISK, {d['aml_score']}/100)**: No exploiter/mixer hits across checked providers, though deployer lacks direct CEX attribution. Proceed to Session 2 and verify governance custody.")
        md.append("")
        return "\n".join(md)


class ExploitTraceAnalyzer:
    """Milestone 4.5: Pinned-block exploit trace decoder & dual-derived loss reconciliation."""

    def __init__(
        self,
        tx_hash: str,
        chain: str = "eth",
        *,
        rpc_url: Optional[str] = None,
        intel: Optional[IntelAggregator] = None,
    ):
        self.tx_hash = tx_hash
        self.chain = chain.lower()
        self.rpc_url = rpc_url or get_secret(["RPC_URL", "ETH_RPC_URL"], allow_url=True) or ""
        self.intel = intel or IntelAggregator()

    @staticmethod
    def aggregate_transfer_deltas(
        tx_obj: Dict[str, Any],
        receipt_obj: Dict[str, Any],
    ) -> Dict[Tuple[str, str], Dict[str, int]]:
        """Compute per-(address, token) inflow, outflow, and net delta from logs + native value."""
        balances: Dict[Tuple[str, str], Dict[str, int]] = {}

        def _add(addr: str, token: str, inflow: int = 0, outflow: int = 0):
            key = (addr.lower(), token.lower())
            if key not in balances:
                balances[key] = {"inflow": 0, "outflow": 0, "net": 0}
            balances[key]["inflow"] += inflow
            balances[key]["outflow"] += outflow
            balances[key]["net"] = balances[key]["inflow"] - balances[key]["outflow"]

        tx_from = (tx_obj.get("from") or "").lower()
        tx_to = (tx_obj.get("to") or "").lower()
        val_wei = _decode_uint(tx_obj.get("value")) or 0
        if val_wei > 0 and tx_from and tx_to:
            _add(tx_from, "NATIVE", outflow=val_wei)
            _add(tx_to, "NATIVE", inflow=val_wei)

        for log in receipt_obj.get("logs") or []:
            topics = log.get("topics") or []
            if not topics or str(topics[0]).lower() != TRANSFER_TOPIC0 or len(topics) < 3:
                continue
            token_addr = (log.get("address") or "").lower()
            from_addr = "0x" + str(topics[1])[-40:].lower()
            to_addr = "0x" + str(topics[2])[-40:].lower()
            amount = _decode_uint(log.get("data")) or 0
            if amount <= 0:
                continue
            if from_addr != "0x" + "0" * 40:
                _add(from_addr, token_addr, outflow=amount)
            if to_addr != "0x" + "0" * 40:
                _add(to_addr, token_addr, inflow=amount)

        return balances

    def _query_balance_snapshot_delta(
        self, token_addr: str, holder: str, block_num: int
    ) -> Optional[int]:
        if not self.rpc_url or token_addr == "native" or block_num <= 0:
            return None
        padded = holder[2:].lower().zfill(64)
        calldata = BALANCE_OF_SELECTOR + padded
        pre = _decode_uint(_rpc_call(self.rpc_url, "eth_call", [{"to": token_addr, "data": calldata}, hex(block_num - 1)]))
        post = _decode_uint(_rpc_call(self.rpc_url, "eth_call", [{"to": token_addr, "data": calldata}, hex(block_num)]))
        if pre is None or post is None:
            return None
        return post - pre

    def run(self) -> Dict[str, Any]:
        if not self.rpc_url:
            raise ValueError("RPC URL required for --mode tx (pass --rpc or configure RPC_URL in .env).")

        tx_obj = _rpc_call(self.rpc_url, "eth_getTransactionByHash", [self.tx_hash])
        receipt_obj = _rpc_call(self.rpc_url, "eth_getTransactionReceipt", [self.tx_hash])
        if not tx_obj or not receipt_obj:
            raise RuntimeError(f"Failed to fetch tx or receipt for {self.tx_hash}")

        block_num = _decode_uint(receipt_obj.get("blockNumber")) or 0
        block_obj = _rpc_call(self.rpc_url, "eth_getBlockByNumber", [hex(block_num), False]) if block_num else {}
        block_hash = (block_obj or {}).get("hash") or receipt_obj.get("blockHash")
        block_ts = _decode_uint((block_obj or {}).get("timestamp"))

        deltas = self.aggregate_transfer_deltas(tx_obj, receipt_obj)

        # Fetch token metadata (symbol, decimals) once per token
        tokens = sorted({tok for (_, tok) in deltas.keys() if tok != "native"})
        token_meta: Dict[str, Dict[str, Any]] = {"native": {"symbol": "ETH", "decimals": 18}}
        for tok in tokens[:20]:
            sym = _decode_string(_rpc_call(self.rpc_url, "eth_call", [{"to": tok, "data": SYMBOL_SELECTOR}, hex(block_num)]))
            dec = _decode_uint(_rpc_call(self.rpc_url, "eth_call", [{"to": tok, "data": DECIMALS_SELECTOR}, hex(block_num)]))
            token_meta[tok] = {"symbol": sym or tok[:10], "decimals": dec if dec is not None else 18}

        # Label all involved addresses
        addrs = sorted({addr for (addr, _) in deltas.keys()} | {(tx_obj.get("from") or "").lower(), (tx_obj.get("to") or "").lower()})
        labels = self.intel.lookup_labels([a for a in addrs if a], chain=self.chain)

        # Build rows & check dual-derived snapshot reconciliation on non-zero net movers
        movers: List[Dict[str, Any]] = []
        flashloan_principals: List[Dict[str, Any]] = []
        for (addr, tok), stats in deltas.items():
            meta = token_meta.get(tok, {"symbol": tok[:10], "decimals": 18})
            dec = meta["decimals"]
            scale = 10 ** dec
            lbl = labels.get(addr, {"name": "Unlabeled", "category": "UNKNOWN", "provenance_list": []})
            row = {
                "address": addr,
                "entity": lbl.get("name"),
                "category": lbl.get("category"),
                "token": tok,
                "symbol": meta["symbol"],
                "decimals": dec,
                "inflow_human": stats["inflow"] / scale,
                "outflow_human": stats["outflow"] / scale,
                "net_delta_raw": stats["net"],
                "net_delta_human": stats["net"] / scale,
                "snapshot_delta_raw": None,
                "reconciliation": "FLASHLOAN_ZERO_NET" if (stats["inflow"] > 0 and stats["net"] == 0) else "LOG_ONLY",
            }
            if row["reconciliation"] == "FLASHLOAN_ZERO_NET":
                flashloan_principals.append(row)
            else:
                movers.append(row)

        # Reconcile top 10 absolute movers via archive balanceOf
        movers.sort(key=lambda r: abs(r["net_delta_human"]), reverse=True)
        for row in movers[:10]:
            if row["token"] == "native":
                continue
            snap = self._query_balance_snapshot_delta(row["token"], row["address"], block_num)
            if snap is None:
                row["reconciliation"] = "ARCHIVE_UNAVAILABLE"
            else:
                row["snapshot_delta_raw"] = snap
                row["reconciliation"] = "MATCH" if snap == row["net_delta_raw"] else f"MISMATCH (snap={snap})"

        gas_used = _decode_uint(receipt_obj.get("gasUsed")) or 0
        status_int = _decode_uint(receipt_obj.get("status"))
        return {
            "mode": "tx",
            "tx_hash": self.tx_hash,
            "chain": self.chain,
            "rpc_endpoint": redact_secret_url(self.rpc_url),
            "block_number": block_num,
            "block_hash": block_hash,
            "timestamp_utc": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(block_ts)) if block_ts else None,
            "status": "SUCCESS" if status_int == 1 else "REVERTED",
            "gas_used": gas_used,
            "from": (tx_obj.get("from") or "").lower(),
            "to": (tx_obj.get("to") or "").lower(),
            "selector": (tx_obj.get("input") or "")[:10],
            "net_movers": movers,
            "flashloan_zero_net_excluded": flashloan_principals,
            "providers": self.intel.provider_status(),
        }

    def generate_markdown(self, data: Dict[str, Any]) -> str:
        explorer_base = EXPLORER_WEB.get(data.get("chain", "eth"), EXPLORER_WEB["eth"])
        md = [
            "# Adversarial Exploit Flow & Trace Reconstruction (`07_TT_EXPLOIT_TRACE`)",
            "",
            f"> **Tx Hash**: [`{data['tx_hash']}`]({explorer_base}/tx/{data['tx_hash']})  ",
            f"> **Chain**: `{data['chain'].upper()}` | **Pinned Block**: `{data['block_number']}` (`{data.get('block_hash')}`)  ",
            f"> **Timestamp**: `{data.get('timestamp_utc') or 'N/A'}` | **Status**: `{data['status']}` | **Gas**: `{data['gas_used']:,}`  ",
            f"> **RPC Endpoint**: `{data['rpc_endpoint']}`  ",
            "",
            "---",
            "",
            "## 1. Entrypoint & Actors",
            f"- **Caller (`tx.from`)**: `{data['from']}`",
            f"- **Target (`tx.to`)**: `{data['to']}`",
            f"- **Entrypoint Selector**: `{data['selector']}`",
            "",
            "## 2. Net Balance Deltas & Dual-Derived Reconciliation",
            "",
            "| Address | Entity / Category | Token | Net Delta (Logs) | Reconciliation (Logs vs. `balanceOf`) |",
            "| :--- | :--- | :---: | :---: | :--- |",
        ]
        for row in data.get("net_movers", [])[:25]:
            md.append(
                f"| `{row['address']}` | {row.get('entity')} (`{row.get('category')}`) | `{row['symbol']}` | `{row['net_delta_human']:+,.6f}` | `{row['reconciliation']}` |"
            )
        if not data.get("net_movers"):
            md.append("| *None* | — | — | `0` | No non-zero asset deltas observed |")

        fl = data.get("flashloan_zero_net_excluded") or []
        if fl:
            md.extend([
                "",
                "## 3. Excluded Zero-Net Flash-Loan Principals",
                "",
                "| Address | Token | Inflow == Outflow | Note |",
                "| :--- | :---: | :---: | :--- |",
            ])
            for row in fl[:15]:
                md.append(f"| `{row['address']}` | `{row['symbol']}` | `{row['inflow_human']:,.6f}` | Excluded from net loss |")

        md.append("")
        return "\n".join(md)


def main():
    parser = argparse.ArgumentParser(description="Universal On-Chain Asset & Deployer Forensic Tracer")
    parser.add_argument("target", nargs="?", help="Target contract address or deployer EOA (or tx hash in --mode tx)")
    parser.add_argument("--chain", default="eth", help="Target chain (eth, bsc, arbitrum, base, polygon, optimism)")
    parser.add_argument("--mode", default="genesis", choices=["genesis", "cluster", "tx"], help="Tracing mode")
    parser.add_argument("--tx", help="Transaction hash for --mode tx (Milestone 4.5)")
    parser.add_argument("--rpc", help="RPC URL for --mode tx (defaults to RPC_URL from .env)")
    parser.add_argument("--extra-addresses", help="Comma-separated admin/owner/operator addresses to screen")
    parser.add_argument("--max-hops", type=int, default=3, help="Max funding origin hops to traverse (default: 3)")
    parser.add_argument("--output", help="Path to write markdown output")
    parser.add_argument("--json", action="store_true", help="Output raw JSON to stdout")
    args = parser.parse_args()

    if args.mode == "tx":
        tx_hash = args.tx or args.target
        if not tx_hash:
            parser.error("--mode tx requires --tx <TX_HASH> or positional tx hash.")
        analyzer = ExploitTraceAnalyzer(tx_hash, chain=args.chain, rpc_url=args.rpc)
        data = analyzer.run()
        if args.json:
            print(json.dumps(data, indent=2))
            return
        md_content = analyzer.generate_markdown(data)
    else:
        if not args.target:
            parser.error("target address is required for genesis/cluster mode.")
        extras = [x.strip() for x in (args.extra_addresses or "").split(",") if x.strip()]
        tracer = DeployerTracer(
            args.target,
            chain=args.chain,
            extra_addresses=extras,
            max_hops=args.max_hops,
        )
        data = tracer.run()
        if args.json:
            print(json.dumps(data, indent=2))
            return
        md_content = tracer.generate_markdown()

    if args.output:
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(md_content)
        print(f"[✓] Successfully wrote forensic report to: {args.output}")
    else:
        print("\n" + md_content)


if __name__ == "__main__":
    main()
