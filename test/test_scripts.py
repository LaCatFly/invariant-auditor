#!/usr/bin/env python3
"""
Unit & CLI smoke tests for Invariant Auditor bundled scripts and installer.
Runs with Python standard library unittest (plus sympy for symbolic_sensitivity).
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HAS_SYMPY = importlib.util.find_spec("sympy") is not None

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import audit_inspector  # noqa: E402
import audit_tracer  # noqa: E402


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
            "inflows": [{
                "hash": "0x" + "b" * 64,
                "from": "0x3333333333333333333333333333333333333333",
                "value": 0.5,
                "timestamp": "2026-01-01T00:00:00Z",
                "entity": "Fresh / Private EOA",
                "category": "EOA",
                "risk_weight": 40,
            }],
        })
        md = tracer.generate_markdown()
        self.assertIn("https://arbitrum.blockscout.com/tx/", md)
        self.assertNotIn("regulated CEX KYC infrastructure", md)


class TestInstallerSafety(unittest.TestCase):
    def test_install_sh_preserves_existing_directives_and_merges_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for fname in ("CLAUDE.md", "AGENTS.md", "GEMINI.md", "CODEX.md"):
                (tmp_path / fname).write_text("# Existing Team Rules\n", encoding="utf-8")

            # 1. Default mode skips overwrite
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

            # 2. --merge appends idempotently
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
