#!/usr/bin/env python3
"""
Unit & CLI smoke tests for Invariant Auditor bundled scripts and installer.
All Phase 1 unit tests use offline mocks/fixtures (zero live network calls).
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import audit_inspector  # noqa: E402
import audit_tracer  # noqa: E402
import gate_check  # noqa: E402
import slither_triage  # noqa: E402
from intel import env_loader, providers  # noqa: E402

HAS_SYMPY = importlib.util.find_spec("sympy") is not None


class TestAuditInspectorConstants(unittest.TestCase):
    def test_eip1967_and_uups_slots(self):
        self.assertEqual(
            audit_inspector.STORAGE_SLOTS["EIP_1967_IMPL"],
            "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc",
        )
        self.assertEqual(
            audit_inspector.STORAGE_SLOTS["EIP_1967_BEACON"],
            "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50",
        )
        self.assertEqual(
            audit_inspector.STORAGE_SLOTS["EIP_1967_ADMIN"],
            "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103",
        )
        self.assertEqual(
            audit_inspector.STORAGE_SLOTS["UUPS_PROXIABLE"],
            "0xc5f16f0fcc639fa48a6947836d9850f504798523bf8c9a3a87d5876cf622bcf7",
        )

    def test_is_blocked_selector(self):
        self.assertEqual(audit_inspector.SELECTORS["isBlocked"], "0xfbac3951")


class TestEnvLoaderAndIntel(unittest.TestCase):
    def test_redact_secret_url(self):
        self.assertEqual(
            env_loader.redact_secret_url("https://eth-mainnet.g.alchemy.com/v2/AbCdEfGhIjKlMnOpQrStUvWxYz123456"),
            "https://eth-mainnet.g.alchemy.com/v2/<REDACTED>",
        )
        self.assertEqual(
            env_loader.redact_secret_url("https://api.etherscan.io/v2/api?chainid=1&apikey=SECRETTOKEN1234567890"),
            "https://api.etherscan.io/v2/api?chainid=1&apikey=<REDACTED>",
        )

    def test_get_secret_keychain_fallback_and_malformed_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text(
                "etherscan_api=malformed key with spaces!\nETHERSCAN_API_KEY=keychain:etherscan-api-key\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(env_loader, "resolve_keychain", return_value="CLEANKEY123456"):
                    val = env_loader.get_secret(
                        ["ETHERSCAN_API_KEY", "etherscan_api"],
                        keychain_fallback="etherscan-api-key",
                        start_dir=Path(tmp),
                    )
                    self.assertEqual(val, "CLEANKEY123456")

    def test_offline_and_metasleuth_label_parsing(self):
        off = providers.OfflineExploiterProvider()
        hit = off.lookup("0x50275e0b7261559ce1644014d4b78d4aa63be836")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["category"], "EXPLOITER")
        self.assertEqual(hit["risk_weight"], 100)

        sample_ms = {
            "chain_id": 1,
            "address": "0x50275e0b7261559ce1644014d4b78d4aa63be836",
            "main_entity": "Kyber Network Exploiter",
            "main_entity_info": {
                "entity": "Kyber Network Exploiter",
                "categories": None,
                "attributes": [{"name": "EXPLOIT", "code": 4018, "comp_info": ["Kyber Network Exploit"]}],
            },
            "name_tag": "KyberSwap Exploiter",
        }
        parsed = providers.MetaSleuthLabelProvider.parse_label_entry(sample_ms)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["category"], "EXPLOITER")
        self.assertEqual(parsed["risk_weight"], 100)
        self.assertEqual(parsed["provenance"], "metasleuth_v3")


class _MockRPC:
    """Minimal deterministic RPC mock for GovernanceModule, DependencyModule & baseline diff."""

    def __init__(self, codes, calls, storage=None):
        self.codes = {k.lower(): v for k, v in codes.items()}
        self.calls = {(a.lower(), d.lower()): v for (a, d), v in calls.items()}
        self.storage = {(a.lower(), s.lower()): v for (a, s), v in (storage or {}).items()}
        self.rpc_url = "https://eth-mainnet.g.alchemy.com/v2/SUPERSECRET1234567890"

    def get_code(self, address):
        return self.codes.get(address.lower(), "0x")

    def eth_call(self, address, data_hex):
        return self.calls.get((address.lower(), data_hex.lower()))

    def get_storage_at(self, address, slot_hex):
        return self.storage.get((address.lower(), slot_hex.lower()))


class TestInspectorGovernanceAndDeps(unittest.TestCase):
    @staticmethod
    def _pad_addr(addr: str) -> str:
        return "0x" + "0" * 24 + addr.lower().replace("0x", "")

    @staticmethod
    def _pad_uint(val: int) -> str:
        return "0x" + hex(val)[2:].zfill(64)

    def test_recursive_governance_chain_and_cycle(self):
        proxy = "0x1111111111111111111111111111111111111111"
        padmin = "0x2222222222222222222222222222222222222222"
        timelock = "0x3333333333333333333333333333333333333333"
        safe = "0x4444444444444444444444444444444444444444"
        s1 = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        s2 = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

        # ABI-encoded dynamic address[] [s1, s2]
        owners_hex = (
            "0x"
            + hex(32)[2:].zfill(64)
            + hex(2)[2:].zfill(64)
            + s1[2:].zfill(64)
            + s2[2:].zfill(64)
        )

        rpc = _MockRPC(
            codes={proxy: "0x6000", padmin: "0x6000", timelock: "0x6000", safe: "0x6000"},
            calls={
                (padmin, audit_inspector.SELECTORS["owner"]): self._pad_addr(timelock),
                (timelock, audit_inspector.SELECTORS["getMinDelay"]): self._pad_uint(86400),
                (timelock, audit_inspector.SELECTORS["owner"]): self._pad_addr(safe),
                (safe, audit_inspector.SELECTORS["getThreshold"]): self._pad_uint(2),
                (safe, audit_inspector.SELECTORS["getOwners"]): owners_hex,
            },
        )
        gov = audit_inspector.GovernanceModule(rpc)
        res = gov.trace_authority_chain(proxy, {"admin": padmin}, chain_id=1)
        self.assertEqual(res["terminal_type"], "GNOSIS_SAFE")
        self.assertEqual(res["effective_delay_hours"], 24.0)
        self.assertFalse(res["cycle_detected"])
        self.assertIn("Timelock(24.0h) -> Safe(2/2)", res["chain_summary"])

        # Cycle check: A owns B, B owns A
        a = "0x5555555555555555555555555555555555555555"
        b = "0x6666666666666666666666666666666666666666"
        rpc_cycle = _MockRPC(
            codes={a: "0x6000", b: "0x6000"},
            calls={
                (a, audit_inspector.SELECTORS["owner"]): self._pad_addr(b),
                (b, audit_inspector.SELECTORS["owner"]): self._pad_addr(a),
            },
        )
        res_cycle = audit_inspector.GovernanceModule(rpc_cycle).trace_authority_chain(a)
        self.assertTrue(res_cycle["cycle_detected"])

    def test_dependency_verification_and_baseline_diff(self):
        target = "0x1111111111111111111111111111111111111111"
        dead_router = "0x2222222222222222222222222222222222222222"
        live_oracle = "0x3333333333333333333333333333333333333333"

        rpc = _MockRPC(
            codes={target: "0x6000", live_oracle: "0x6000"},
            calls={
                (target, audit_inspector.SELECTORS["oracle"]): self._pad_addr(live_oracle),
                (target, audit_inspector.SELECTORS["router"]): self._pad_addr(dead_router),
                (live_oracle, audit_inspector.SELECTORS["latestRoundData"]): "0x" + "01" * 160,
                (live_oracle, audit_inspector.SELECTORS["decimals"]): self._pad_uint(8),
            },
        )
        deps = audit_inspector.DependencyModule(rpc).inspect(target, {})
        by_name = {d["name"]: d for d in deps}
        self.assertEqual(by_name["oracle"]["status"], "VERIFIED")
        self.assertEqual(by_name["router"]["status"], "MISSING_CODE")

        diff = audit_inspector.diff_against_baseline(
            {"verified_block": 200, "bytecode_size": 100, "proxy": {"implementation": "0x2"}, "governance": {"terminal_controller": "0xB", "effective_delay_hours": 24.0}},
            {"verified_block": 100, "bytecode_size": 100, "proxy": {"implementation": "0x1"}, "governance": {"terminal_controller": "0xA", "effective_delay_hours": 0.0}},
        )
        self.assertTrue(diff["implementation_changed"])
        self.assertTrue(diff["governance_changed"])
        self.assertEqual(len(diff["changes"]), 3)


class TestExploitTraceAnalyzer(unittest.TestCase):
    def test_transfer_delta_and_flashloan_exclusion(self):
        attacker = "0x1111111111111111111111111111111111111111"
        victim = "0x2222222222222222222222222222222222222222"
        lender = "0x3333333333333333333333333333333333333333"
        usdc = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
        pad = lambda a: "0x" + "0" * 24 + a[2:]

        tx_obj = {"from": attacker, "to": victim, "value": "0x0"}
        receipt_obj = {
            "logs": [
                # Flashloan borrow 1000 from lender -> attacker
                {"address": usdc, "topics": [audit_tracer.TRANSFER_TOPIC0, pad(lender), pad(attacker)], "data": hex(1000)},
                # Exploit drain 250 from victim -> attacker
                {"address": usdc, "topics": [audit_tracer.TRANSFER_TOPIC0, pad(victim), pad(attacker)], "data": hex(250)},
                # Flashloan repay 1000 from attacker -> lender
                {"address": usdc, "topics": [audit_tracer.TRANSFER_TOPIC0, pad(attacker), pad(lender)], "data": hex(1000)},
            ]
        }
        deltas = audit_tracer.ExploitTraceAnalyzer.aggregate_transfer_deltas(tx_obj, receipt_obj)
        self.assertEqual(deltas[(lender, usdc)]["net"], 0)
        self.assertEqual(deltas[(attacker, usdc)]["net"], 250)
        self.assertEqual(deltas[(victim, usdc)]["net"], -250)


class TestSlitherTriageAndGateCheck(unittest.TestCase):
    def test_slither_triage_dedup_cve_and_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            src = tmp_p / "src"
            src.mkdir()
            (src / "Vault.sol").write_text("pragma solidity 0.8.15;\ncontract Vault { uint256 x; }\n", encoding="utf-8")

            slither_json = {
                "results": {
                    "detectors": [
                        {
                            "check": "reentrancy-eth",
                            "impact": "High",
                            "confidence": "Medium",
                            "description": "Reentrancy in withdraw()",
                            "elements": [{"source_mapping": {"filename_relative": "Vault.sol", "lines": [2]}}],
                        },
                        {
                            "check": "reentrancy-eth",
                            "impact": "High",
                            "confidence": "Medium",
                            "description": "Duplicate cluster",
                            "elements": [{"source_mapping": {"filename_relative": "Vault.sol", "lines": [2]}}],
                        },
                        {
                            "check": "naming-convention",
                            "impact": "Informational",
                            "confidence": "High",
                            "description": "Ignored low/info",
                            "elements": [{"source_mapping": {"filename_relative": "Vault.sol", "lines": [1]}}],
                        },
                    ]
                }
            }
            cands = slither_triage.extract_candidates(slither_json, source_dir=src)
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0]["id"], "SL-001")

            hints = slither_triage.check_compiler_pragmas(src)
            self.assertTrue(any(h["advisory_id"] == "SOLC-0.8.13-0.8.16" for h in hints))

            md_path = tmp_p / "02_RT_SLITHER_TRIAGE.md"
            md_text = slither_triage.render_triage_markdown(cands, hints)
            md_path.write_text(md_text, encoding="utf-8")
            ok, _ = slither_triage.verify_triage_markdown(md_path)
            self.assertFalse(ok)

            triaged = md_text.replace("`UNTRIAGED`", "`FALSE_POSITIVE`").replace(
                "<TODO: cite causal exploit path or exact CEI/ReentrancyGuard line>",
                "Vault.sol:2 uses nonReentrant guard",
            )
            md_path.write_text(triaged, encoding="utf-8")
            ok2, errs2 = slither_triage.verify_triage_markdown(md_path)
            self.assertTrue(ok2, msg=str(errs2))

    def test_gate_check_strict_and_public_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "00_IA_MANIFEST.json").write_text(
                json.dumps({"protocol": "Demo", "verified_block": 123456, "deliverables": ["00_IA_AUDIT_REPORT.md"]}),
                encoding="utf-8",
            )
            (ws / "00_IA_AUDIT_REPORT.md").write_text("| Critical | 0 |\n| High | 0 |\n", encoding="utf-8")
            (ws / "01_RT_CONTRACTS.md").write_text("# Contracts\n", encoding="utf-8")
            (ws / "02_RT_SLITHER_TRIAGE.md").write_text("Zero High or Medium detectors reported by Slither.\n", encoding="utf-8")
            (ws / "03_TT_FORENSIC_REPORT.md").write_text("# Forensics\n", encoding="utf-8")
            (ws / "04_BS_BOUNDARY_SENSITIVITY.md").write_text("# Boundary\n", encoding="utf-8")
            (ws / "05_IA_THREAT_MODEL.md").write_text("# Threat\n", encoding="utf-8")

            errs, _ = gate_check.run_strict(ws)
            self.assertEqual(errs, [])
            pub_errs, _ = gate_check.run_public_check(ws)
            self.assertEqual(pub_errs, [])

            # Inject leaked key & advisory string
            (ws / "00_IA_PUBLIC_REPORT.md").write_text(
                "Do not invest! RPC: https://eth-mainnet.g.alchemy.com/v2/AbCdEfGhIjKlMnOpQrStUvWx\n",
                encoding="utf-8",
            )
            pub_errs2, _ = gate_check.run_public_check(ws)
            self.assertEqual(len(pub_errs2), 2)


class TestPoCScaffoldCLI(unittest.TestCase):
    def test_privileged_template_and_secret_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = ROOT_DIR / "scripts" / "generate_poc_scaffold.py"
            subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--protocol", "Demo Vault",
                    "--rpc", "https://eth-mainnet.g.alchemy.com/v2/SUPERSECRET1234567890",
                    "--target", "0x1111111111111111111111111111111111111111",
                    "--block", "20000000",
                    "--template", "privileged",
                    "--out-dir", tmp,
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            toml = (Path(tmp) / "foundry.toml").read_text(encoding="utf-8")
            sol = (Path(tmp) / "test" / "PoC_Demo_Vault.t.sol").read_text(encoding="utf-8")
            self.assertNotIn("SUPERSECRET", toml)
            self.assertNotIn("SUPERSECRET", sol)
            self.assertIn("FORK_BLOCK = 20000000", sol)
            self.assertIn("PRIVILEGED_BLAST_RADIUS", sol)


class TestLiquidityRunSimCLI(unittest.TestCase):
    def test_documented_flags_and_json_output(self):
        script = ROOT_DIR / "scripts" / "liquidity_run_sim.py"
        res = subprocess.run(
            [
                sys.executable,
                str(script),
                "--liabilities", "50000000",
                "--cash", "5000000",
                "--shock", "0.25",
                "--delayed-t1", "10000000",
                "--delayed-t2", "35000000",
                "--hours", "48",
                "--weekend",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["physical_liquidity_ratio_pct"], 10.0)
        self.assertTrue(data["synthetic_liquidity_trap"])
        self.assertTrue(data["will_exhaust"])


class TestSymbolicSensitivityCLI(unittest.TestCase):
    @unittest.skipUnless(HAS_SYMPY, "sympy not installed in current Python environment")
    def test_caret_power_formula(self):
        script = ROOT_DIR / "scripts" / "symbolic_sensitivity.py"
        res = subprocess.run(
            [
                sys.executable,
                str(script),
                "--formula", "x * p_up^2 / (p_o^3)",
                "--vars", "p_o", "p_up",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(res.stdout)
        traps = [t["trap"] for t in data["traps_detected"]]
        self.assertIn("HIGH_POWER_DENOMINATOR_SENSITIVITY", traps)
        self.assertEqual(data["sensitivities"]["p_o"]["denominator_degree"], 3)


class TestAuditTracerMarkdown(unittest.TestCase):
    def test_chain_explorer_and_non_cex_handoff(self):
        tracer = audit_tracer.DeployerTracer("0x1111111111111111111111111111111111111111", chain="arbitrum")
        tracer.report_data.update({
            "deployer": "0x2222222222222222222222222222222222222222",
            "creation_tx": "0x" + "a" * 64,
            "aml_score": 45,
            "risk_level": "MEDIUM",
            "kill_switch": False,
            "hop_trail": [{
                "hop": 1,
                "from": "0x3333333333333333333333333333333333333333",
                "to": "0x2222222222222222222222222222222222222222",
                "hash": "0x" + "b" * 64,
                "value": 0.5,
                "timestamp": "2026-01-01T00:00:00Z",
                "entity": "Unlabeled / Private EOA",
                "category": "EOA",
                "risk_weight": 40,
                "provenance": ["offline_exploiter_set"],
            }],
        })
        md = tracer.generate_markdown()
        self.assertIn("https://arbitrum.blockscout.com/tx/", md)
        self.assertNotIn("regulated CEX infrastructure", md)
        self.assertIn("Provider Provenance", md)

    def test_exploiter_hit_is_non_blocking_warning(self):
        fake_intel = mock.MagicMock()
        fake_intel.provider_status.return_value = {"configured": ["offline_exploiter_set"], "not_checked": []}
        fake_intel.etherscan.configured = False
        fake_intel.blockscout.get_address_info.return_value = {"is_contract": False}
        fake_intel.blockscout.get_transactions.return_value = []
        fake_intel.offline.lookup.return_value = {
            "name": "KyberSwap Exploiter",
            "category": "EXPLOITER",
            "risk_weight": 100,
            "provenance": "offline_exploiter_set",
        }
        fake_intel.lookup_labels.return_value = {
            "0x50275e0b7261559ce1644014d4b78d4aa63be836": {
                "name": "KyberSwap Exploiter",
                "category": "EXPLOITER",
                "risk_weight": 100,
                "provenance_list": ["offline_exploiter_set"],
            }
        }
        tracer = audit_tracer.DeployerTracer(
            "0x50275e0b7261559ce1644014d4b78d4aa63be836",
            chain="eth",
            intel=fake_intel,
        )
        res = tracer.run()
        self.assertEqual(res["aml_score"], 100)
        self.assertEqual(res["risk_level"], "CRITICAL")
        self.assertTrue(res["high_risk_warning"])
        self.assertFalse(res["blocking"])
        self.assertFalse(res["kill_switch"])
        md = tracer.generate_markdown()
        self.assertIn("NON-BLOCKING", md)
        self.assertNotIn("Halt audit", md)
        self.assertNotIn("Halt capital allocation", md)

    def test_etherscan_first_overrides_create2_factory_deployer(self):
        fake_intel = mock.MagicMock()
        fake_intel.provider_status.return_value = {"configured": ["offline_exploiter_set", "blockscout_v2", "etherscan_v2"], "not_checked": []}
        fake_intel.etherscan.configured = True
        fake_intel.etherscan.get_contract_creation.return_value = (
            "0x9dc78cf74188f5c62a91a0011e2e1a4b374bb682",
            "0x8b1934d54652bca0ccc6fef5c2de109ba1d62b4bdf8d0499f21735f5f031ed30",
        )
        fake_intel.etherscan.get_transactions.return_value = []
        fake_intel.blockscout.get_address_info.return_value = {
            "is_contract": True,
            "creator_address_hash": "0x4e59b44847b379578588920ca78fbf26c0b4956c",
            "creation_tx_hash": "0x8b1934d54652bca0ccc6fef5c2de109ba1d62b4bdf8d0499f21735f5f031ed30",
        }
        fake_intel.lookup_labels.return_value = {}
        tracer = audit_tracer.DeployerTracer(
            "0x1d71c888961c4600cF0E31F6196b4dA7fE72e4B3",
            chain="eth",
            intel=fake_intel,
        )
        res = tracer.run()
        self.assertEqual(res["deployer"], "0x9dc78cf74188f5c62a91a0011e2e1a4b374bb682")
        self.assertEqual(res["factory_deployer"], "0x4e59b44847b379578588920ca78fbf26c0b4956c")


class TestInstallerSafety(unittest.TestCase):
    def test_install_sh_preserves_existing_directives_and_merges_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for fname in ("CLAUDE.md", "AGENTS.md", "GEMINI.md", "CODEX.md"):
                (tmp_path / fname).write_text("# Existing Team Rules\n", encoding="utf-8")

            res1 = subprocess.run(
                ["bash", str(ROOT_DIR / "install.sh"), "--agent", "claude-workspace"],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Skipping existing", res1.stdout)
            self.assertEqual((tmp_path / "CLAUDE.md").read_text(encoding="utf-8"), "# Existing Team Rules\n")
            self.assertTrue((tmp_path / ".invariant-auditor.md").exists())

            subprocess.run(
                ["bash", str(ROOT_DIR / "install.sh"), "--agent", "claude-workspace", "--merge"],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                check=True,
            )
            merged_once = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
            self.assertIn("# Existing Team Rules", merged_once)
            self.assertIn("<!-- BEGIN INVARIANT-AUDITOR -->", merged_once)

            subprocess.run(
                ["bash", str(ROOT_DIR / "install.sh"), "--agent", "claude-workspace", "--merge"],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                check=True,
            )
            merged_twice = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
            self.assertEqual(merged_once.count("<!-- BEGIN INVARIANT-AUDITOR -->"), 1)
            self.assertEqual(merged_once, merged_twice)


if __name__ == "__main__":
    unittest.main()
