#!/usr/bin/env python3
"""
================================================================================
Deterministic Accuracy Gate & Public-Framing Checker (`gate_check.py`)
================================================================================
Enforces Gates 1-6 over `output/<protocol>/` workspaces:
  --lint (default) : Validates manifest/profile fields, artifact paths, and zero leaked secrets.
  --strict         : Enforces 100% Slither triage, PoC proof for Critical/High findings, and explicit LIMITATION tracking.
  --public-check   : Enforces KYP-style descriptive-only framing on public artifacts (no investment advice or raw keys).
  --run-poc        : Re-executes Foundry `*.t.sol` PoCs via `forge test` and fails on non-zero exit.
================================================================================
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Tuple

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from slither_triage import verify_triage_markdown  # noqa: E402

SECRET_PATTERNS = [
    re.compile(r"alchemy\.com/v2/[A-Za-z0-9_-]{16,}"),
    re.compile(r"infura\.io/v3/[A-Za-z0-9]{16,}"),
    re.compile(r"[?&](?:api[_-]?key|apikey|token)=[A-Za-z0-9_-]{16,}", re.IGNORECASE),
    re.compile(r"API-KEY[\"':\s=]+[A-Za-z0-9_-]{24,}", re.IGNORECASE),
]

ADVISORY_FORBIDDEN_PATTERNS = [
    re.compile(r"\bDo not invest\b", re.IGNORECASE),
    re.compile(r"\bInvestment Decision:\s*REJECT(?:ED)?\b", re.IGNORECASE),
    re.compile(r"\"maxPositionSize(?:Pct)?\"\s*:"),
    re.compile(r"\"investmentDecision\"\s*:"),
    re.compile(r"\"monitoringCadence\"\s*:"),
]


def _resolve_deliverable(workspace_dir: Path, raw_path: str) -> Path:
    p = Path(raw_path)
    if (workspace_dir / p).exists():
        return workspace_dir / p
    # Handle repo-root-relative paths like `output/infinifi/WORKSPACE.md`
    if len(p.parts) >= 2 and p.parts[0] == "output" and p.parts[1] == workspace_dir.name:
        rel = Path(*p.parts[2:])
        if (workspace_dir / rel).exists():
            return workspace_dir / rel
    return workspace_dir / p


def _scan_secrets(workspace_dir: Path, files: List[Path]) -> List[str]:
    errs: List[str] = []
    for fp in files:
        if not fp.is_file():
            continue
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                errs.append(f"Potential unredacted secret/API key in {fp.relative_to(workspace_dir)}")
                break
    return errs


def run_lint(workspace_dir: Path) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []

    manifest_path = workspace_dir / "00_IA_PROFILE.json"
    if not manifest_path.is_file():
        manifest_path = workspace_dir / "00_IA_MANIFEST.json"

    if not manifest_path.is_file():
        errors.append("Missing 00_IA_PROFILE.json or 00_IA_MANIFEST.json")
    else:
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"Invalid JSON in {manifest_path.name}: {exc}")
            data = {}

        if not data.get("protocol"):
            errors.append(f"{manifest_path.name}: missing required 'protocol'")
        if data.get("verified_block") is None and data.get("profile") not in ("design", "pre-deploy"):
            errors.append(f"{manifest_path.name}: missing pinned 'verified_block'")

        for deliv in data.get("deliverables") or []:
            resolved = _resolve_deliverable(workspace_dir, deliv)
            if not resolved.exists():
                errors.append(f"{manifest_path.name}: referenced deliverable missing -> {deliv}")

    text_files = [p for p in workspace_dir.iterdir() if p.is_file() and p.suffix in (".md", ".json", ".html", ".diff", ".sol")]
    errors.extend(_scan_secrets(workspace_dir, text_files))
    return errors, warnings


def run_strict(workspace_dir: Path) -> Tuple[List[str], List[str]]:
    errors, warnings = run_lint(workspace_dir)

    # 1. Slither 100% Triage Check
    triage_md = workspace_dir / "02_RT_SLITHER_TRIAGE.md"
    if triage_md.is_file():
        ok, t_errs = verify_triage_markdown(triage_md)
        if not ok:
            errors.extend([f"Slither triage incomplete: {e}" for e in t_errs])
    else:
        report_txt = ""
        for cand in ("WORKSPACE.md", "00_IA_AUDIT_REPORT.md"):
            if (workspace_dir / cand).is_file():
                report_txt += (workspace_dir / cand).read_text(encoding="utf-8", errors="replace")
        if "LIMITATION:" not in report_txt and "N/A" not in report_txt:
            errors.append("Missing 02_RT_SLITHER_TRIAGE.md without explicit LIMITATION statement.")

    # 2. Required Session Deliverables or explicit LIMITATION
    required_artifacts = [
        "01_RT_CONTRACTS.md",
        "03_TT_FORENSIC_REPORT.md",
        "04_BS_BOUNDARY_SENSITIVITY.md",
        "05_IA_THREAT_MODEL.md",
        "00_IA_AUDIT_REPORT.md",
    ]
    workspace_notes = ""
    for note_file in ("WORKSPACE.md", "00_IA_AUDIT_REPORT.md"):
        np = workspace_dir / note_file
        if np.is_file():
            workspace_notes += np.read_text(encoding="utf-8", errors="replace")

    for req in required_artifacts:
        if not (workspace_dir / req).is_file():
            if f"LIMITATION: {req}" not in workspace_notes and f"LIMITATION ({req})" not in workspace_notes:
                errors.append(f"Missing required artifact {req} (or record 'LIMITATION: {req}' with justification).")

    # 3. Fail-Closed PoC Check if Critical/High findings exist
    audit_report = workspace_dir / "00_IA_AUDIT_REPORT.md"
    if audit_report.is_file():
        txt = audit_report.read_text(encoding="utf-8", errors="replace")
        has_nonzero_crit_high = bool(
            re.search(r"\|\s*(?:Critical|High)\s*\|\s*[1-9]\d*\s*\|", txt, re.IGNORECASE)
        )
        if has_nonzero_crit_high:
            pocs = list(workspace_dir.glob("*.t.sol")) + list((workspace_dir / "test").glob("*.t.sol") if (workspace_dir / "test").is_dir() else [])
            if not pocs:
                errors.append("Fail-Closed violation: Report lists Critical/High > 0 but no *.t.sol PoC artifact found.")
            if not (workspace_dir / "08_PE_VERIFICATION_RECEIPT.md").is_file():
                errors.append("Fail-Closed violation: Report lists Critical/High > 0 but missing 08_PE_VERIFICATION_RECEIPT.md.")

    return errors, warnings


def run_public_check(workspace_dir: Path) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    public_targets = [
        workspace_dir / name
        for name in ("00_IA_PUBLIC_REPORT.md", "00_IA_PROFILE.json", "00_IA_MANIFEST.json", "00_IA_PRESENTATION.html")
        if (workspace_dir / name).is_file()
    ]
    if not public_targets and (workspace_dir / "00_IA_AUDIT_REPORT.md").is_file():
        public_targets.append(workspace_dir / "00_IA_AUDIT_REPORT.md")

    errors.extend(_scan_secrets(workspace_dir, public_targets))
    for fp in public_targets:
        text = fp.read_text(encoding="utf-8", errors="replace")
        for pat in ADVISORY_FORBIDDEN_PATTERNS:
            if pat.search(text):
                errors.append(f"Public-framing violation ({pat.pattern}) in {fp.name}")
    return errors, warnings


def run_pocs(workspace_dir: Path) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    pocs = sorted(set(list(workspace_dir.glob("*.t.sol")) + (list((workspace_dir / "test").glob("*.t.sol")) if (workspace_dir / "test").is_dir() else [])))
    if not pocs:
        warnings.append("No *.t.sol PoC files found to execute.")
        return errors, warnings

    for poc in pocs:
        cmd = ["forge", "test", "--match-path", str(poc), "-vv"]
        res = subprocess.run(cmd, cwd=workspace_dir, capture_output=True, text=True)
        if res.returncode != 0:
            errors.append(f"PoC failed ({poc.name}): {res.stderr.strip() or res.stdout.strip()[-300:]}")
    return errors, warnings


def main():
    parser = argparse.ArgumentParser(description="Invariant Auditor Accuracy Gate & Closure Checker")
    parser.add_argument("workspace", help="Path to output/<protocol>/ directory")
    parser.add_argument("--lint", action="store_true", help="Run baseline lint checks (default)")
    parser.add_argument("--strict", action="store_true", help="Enforce full gate closure, 100%% Slither triage, and PoC receipts")
    parser.add_argument("--public-check", action="store_true", help="Enforce descriptive public-safe framing & secret hygiene")
    parser.add_argument("--run-poc", action="store_true", help="Re-run all *.t.sol PoC tests via forge")
    args = parser.parse_args()

    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        print(f"[FAIL] Workspace directory not found: {ws}", file=sys.stderr)
        sys.exit(1)

    all_errors: List[str] = []
    all_warnings: List[str] = []

    if args.strict:
        e, w = run_strict(ws)
    else:
        e, w = run_lint(ws)
    all_errors.extend(e)
    all_warnings.extend(w)

    if args.public_check:
        e, w = run_public_check(ws)
        all_errors.extend(e)
        all_warnings.extend(w)

    if args.run_poc:
        e, w = run_pocs(ws)
        all_errors.extend(e)
        all_warnings.extend(w)

    for w in all_warnings:
        print(f"[WARN] {w}")
    if all_errors:
        print(f"[FAIL] Gate check failed ({len(all_errors)} error(s)) on {ws.name}:")
        for err in all_errors:
            print(f"  - {err}")
        sys.exit(1)

    print(f"[PASS] Gate check succeeded on {ws.name}.")


if __name__ == "__main__":
    main()
