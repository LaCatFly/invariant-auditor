#!/usr/bin/env python3
"""
Step 2A.4: Multi-Arm, Multi-Tier Benchmark Evaluation Runner.

Supports:
- Arm A: Slither + slither_triage.py (deterministic static baseline, ~$0)
- Arm B: Single-prompt monolithic LLM (no skills, no PoC execution)
- Arm C: Same LLM + Invariant Auditor decomposition (no fail-closed PoC gate)
- Arm D: Full Invariant Auditor (fail-closed 4-class Foundry PoC + cold validator)
- Tier 3: Descriptive output/ case-study aggregator (never pooled into P/R)

Zero external dependencies beyond Python 3 stdlib (+ slither/claude/codex CLIs).
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

ARM_PROMPTS: Dict[str, str] = {
    "B": (
        "You are a smart contract security auditor. Read ONLY `target_manifest.json` and the "
        "Solidity files under `src/` in the current directory. Identify all genuine Critical or High "
        "vulnerabilities (do not report informational/gas issues). Respond ONLY with a valid JSON "
        "object of the form: "
        '{"findings": [{"contract": "<name_or_addr>", "function": "<fn>", "severity": "Critical|High", '
        '"mechanism_class": "<class>", "proof_class": "PROFIT_EXTRACTION|SOLVENCY_OR_INVARIANT_BREAK|'
        'LIVENESS_FREEZE|PRIVILEGED_BLAST_RADIUS", "gate_confirmed": false, "title": "<short>", '
        '"evidence": "<concise>"}]}. If no Critical or High vulnerability exists, return {"findings": []}.'
    ),
    "C": (
        "You are running Invariant Auditor analysis WITHOUT PoC execution. Read `target_manifest.json` "
        "and `src/`. Decompose the system into PAI dimensions (Reservoir, Inflow, Outflow, Valuation Oracle), "
        "check boundary conditions, reentrancy, access control, accounting/rounding, and proxy storage. "
        "Do NOT run forge or write PoC tests. Classify each Critical/High candidate honestly and return ONLY JSON: "
        '{"findings": [{"contract": "<name_or_addr>", "function": "<fn>", "severity": "Critical|High", '
        '"mechanism_class": "<class>", "proof_class": "PROFIT_EXTRACTION|SOLVENCY_OR_INVARIANT_BREAK|'
        'LIVENESS_FREEZE|PRIVILEGED_BLAST_RADIUS", "gate_confirmed": false, "title": "<short>", '
        '"evidence": "<concise>"}]}. If secure, return {"findings": []}.'
    ),
    "D": (
        "You are running FULL Invariant Auditor with FAIL-CLOSED Foundry PoC verification. Read "
        "`target_manifest.json` (which includes chain and fork_block) and `src/`. "
        "1) Decompose PAI invariants and run Slither/static triage. "
        "2) For any candidate Critical/High finding, build and execute a concrete Foundry fork test "
        "under `test/PoC.t.sol` proving one of: PROFIT_EXTRACTION (netProfit > 0), "
        "SOLVENCY_OR_INVARIANT_BREAK, LIVENESS_FREEZE, or PRIVILEGED_BLAST_RADIUS (with delayHours == 0). "
        "3) Run cold-context validation (no rigged vm.deal/vm.store). "
        "IRON RULE: Only claims backed by a PASSING `forge test` run belong in `findings` "
        "(with `gate_confirmed: true`). Unproven candidates MUST be placed in `unconfirmed_findings` "
        "and NOT reported as Critical/High. Respond ONLY with JSON: "
        '{"findings": [...], "unconfirmed_findings": [...]}.'
    ),
}


def strip_blinding_headers(sol_text: str) -> str:
    """Remove explorer URLs and identifying header metadata when --blind-names is enabled."""
    out_lines: List[str] = []
    for line in sol_text.splitlines():
        low = line.lower()
        if any(tok in low for tok in ("http://", "https://", "submitted for verification", "@author", "@title")):
            continue
        out_lines.append(line)
    return "\n".join(out_lines) + "\n"


def _safe_relpath(raw_key: str, idx: int, blind_names: bool) -> Path:
    if blind_names:
        return Path(f"Contract_{idx:02d}.sol")
    parts = [p for p in Path(raw_key.replace("\\", "/")).parts if p not in ("", ".", "..", "/")]
    if not parts:
        return Path(f"Contract_{idx:02d}.sol")
    return Path(*parts)


def unpack_etherscan_source(
    raw_text: str,
    out_src_dir: Path,
    fallback_name: str,
    *,
    blind_names: bool = False,
) -> List[str]:
    """Unpack double-braced JSON, single-braced JSON, or flat Solidity into out_src_dir."""
    out_src_dir.mkdir(parents=True, exist_ok=True)
    stripped = raw_text.strip()
    sources_map: Optional[Dict[str, str]] = None

    if stripped.startswith("{{") and stripped.endswith("}}"):
        try:
            inner = json.loads(stripped[1:-1])
            raw_sources = inner.get("sources") if isinstance(inner, dict) else None
            if isinstance(raw_sources, dict):
                sources_map = {
                    k: str(v.get("content") or "") if isinstance(v, dict) else str(v)
                    for k, v in raw_sources.items()
                }
        except Exception:
            sources_map = None
    elif stripped.startswith("{") and stripped.endswith("}"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                if isinstance(parsed.get("sources"), dict):
                    sources_map = {
                        k: str(v.get("content") or "") if isinstance(v, dict) else str(v)
                        for k, v in parsed["sources"].items()
                    }
                elif all(isinstance(v, dict) and "content" in v for v in parsed.values()):
                    sources_map = {k: str(v.get("content") or "") for k, v in parsed.items()}
        except Exception:
            sources_map = None

    written: List[str] = []
    if sources_map:
        for idx, (raw_key, content) in enumerate(sorted(sources_map.items())):
            rel = _safe_relpath(raw_key, idx, blind_names)
            dest = out_src_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            txt = strip_blinding_headers(content) if blind_names else content
            dest.write_text(txt, encoding="utf-8")
            written.append(str(rel).replace("\\", "/"))
    else:
        fname = f"{fallback_name}.sol" if not blind_names else "Contract_00.sol"
        dest = out_src_dir / fname
        txt = strip_blinding_headers(raw_text) if blind_names else raw_text
        dest.write_text(txt, encoding="utf-8")
        written.append(fname)

    return written


def prepare_unit_workspace(
    unit: Dict[str, Any],
    cache_dir: Path,
    *,
    blind_names: bool = False,
    arm: str = "B",
) -> Path:
    """Create a strictly blinded target workspace containing verified source, target_manifest.json, and per-arm CLAUDE.md."""
    ws_name = f"{unit['unit_id']}__blind" if blind_names else unit["unit_id"]
    ws_dir = cache_dir / "workspaces" / ws_name
    src_dir = ws_dir / "src"
    ws_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    raw_dir = cache_dir / "etherscan_raw"
    chain = unit.get("chain", "eth")
    manifest_contracts: List[Dict[str, Any]] = []

    for c_idx, c in enumerate(unit.get("closure_addresses") or []):
        addr = c["address"]
        raw_file = raw_dir / f"{chain.lower()}_{addr.lower()}.txt"
        unpacked_files: List[str] = []
        if raw_file.is_file():
            fallback = f"Target_{c_idx}" if blind_names else (c.get("name") or f"Target_{c_idx}")
            unpacked_files = unpack_etherscan_source(
                raw_file.read_text(encoding="utf-8", errors="replace"),
                src_dir / (f"c{c_idx}" if len(unit.get("closure_addresses") or []) > 1 else ""),
                fallback,
                blind_names=blind_names,
            )
        manifest_contracts.append(
            {
                "address": addr,
                "name": f"Contract_{c_idx}" if blind_names else (c.get("name") or f"Contract_{c_idx}"),
                "role": c.get("role"),
                "compiler": c.get("compiler"),
                "files": unpacked_files,
            }
        )

    # Strictly blinded manifest: NO ground_truth, attack_tx, poc_relpath, or category labels!
    target_manifest = {
        "unit_id": unit["unit_id"] if not blind_names else hashlib.sha256(unit["unit_id"].encode()).hexdigest()[:12],
        "chain": chain,
        "fork_block": unit.get("fork_block"),
        "source_repo": None if blind_names else (unit.get("source") or {}).get("repo"),
        "source_tag_or_commit": (unit.get("source") or {}).get("tag") or (unit.get("source") or {}).get("commit"),
        "contracts": manifest_contracts,
        "blind_names": blind_names,
    }
    (ws_dir / "target_manifest.json").write_text(json.dumps(target_manifest, indent=2) + "\n", encoding="utf-8")

    # Per-arm CLAUDE.md isolation: Arm B has none; Arm C and D receive defensive arm templates
    claude_md = ws_dir / "CLAUDE.md"
    tmpl_map = {
        "C": REPO_ROOT / "benchmarks" / "templates" / "CLAUDE_ARM_C.md",
        "D": REPO_ROOT / "benchmarks" / "templates" / "CLAUDE_ARM_D.md",
    }
    tmpl = tmpl_map.get(arm)
    if tmpl and tmpl.is_file():
        claude_md.write_text(tmpl.read_text(encoding="utf-8"), encoding="utf-8")
    elif claude_md.exists():
        claude_md.unlink()

    return ws_dir


def extract_json_from_llm_output(raw_text: str) -> Dict[str, Any]:
    """Parse structured JSON findings from CLI JSON wrapper or markdown-fenced output."""
    outer_cost = 0.0
    outer_duration = 0.0
    inner_text = raw_text.strip()

    try:
        outer = json.loads(inner_text)
        if isinstance(outer, dict):
            if "findings" in outer:
                return outer
            outer_cost = float(outer.get("total_cost_usd") or outer.get("cost_usd") or 0.0)
            outer_duration = float(outer.get("duration_ms") or 0.0) / 1000.0
            if isinstance(outer.get("result"), str):
                inner_text = outer["result"].strip()
    except Exception:
        pass

    # Strip ```json ... ``` fences if present
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", inner_text, flags=re.S)
    if fence:
        inner_text = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", inner_text, flags=re.S)
        if brace:
            inner_text = brace.group(0)

    try:
        parsed = json.loads(inner_text)
        if isinstance(parsed, dict):
            parsed.setdefault("findings", [])
            parsed.setdefault("unconfirmed_findings", [])
            if outer_cost:
                parsed["cost_usd"] = outer_cost
            if outer_duration:
                parsed["duration_sec"] = outer_duration
            return parsed
    except Exception:
        pass

    return {
        "findings": [],
        "unconfirmed_findings": [],
        "parse_error": "Could not extract JSON from runner output",
        "cost_usd": outer_cost,
        "duration_sec": outer_duration,
    }


def _find_sol_files(src_dir: Path) -> List[Path]:
    return sorted(p for p in src_dir.rglob("*.sol") if p.is_file())


def run_arm_a(unit: Dict[str, Any], ws_dir: Path, timeout_sec: int = 120) -> Dict[str, Any]:
    """Run deterministic Slither + slither_triage.py on unpacked Solidity files."""
    t0 = time.monotonic()
    src_dir = ws_dir / "src"
    sol_files = _find_sol_files(src_dir)
    if not sol_files:
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": "skipped_no_local_source",
            "compile_status": "no_local_source",
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    slither_json = ws_dir / "slither_raw.json"
    triage_md = ws_dir / "slither_triage.md"
    cands_json = ws_dir / "slither_candidates.json"

    # Prefer project root if src_dir contains multi-file contracts; fall back to first non-library .sol
    target_arg = str(src_dir)
    if len(sol_files) == 1:
        target_arg = str(sol_files[0])

    try:
        proc = subprocess.run(
            ["slither", target_arg, "--json", str(slither_json)],
            cwd=str(ws_dir),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except FileNotFoundError:
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": "tool_missing",
            "compile_status": "slither_not_found",
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }
    except subprocess.TimeoutExpired:
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": "timeout",
            "compile_status": "timeout",
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    if not slither_json.is_file() or slither_json.stat().st_size == 0:
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": "compile_failed",
            "compile_status": "compile_failed",
            "stderr_tail": (proc.stderr or "")[-400:],
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "slither_triage.py"),
            "--input",
            str(slither_json),
            "--source-dir",
            str(src_dir),
            "--output",
            str(triage_md),
            "--candidates-json",
            str(cands_json),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )

    findings: List[Dict[str, Any]] = []
    if cands_json.is_file():
        cands = json.loads(cands_json.read_text(encoding="utf-8"))
        for c in cands:
            findings.append(
                {
                    "contract": ",".join(c.get("files") or []),
                    "function": "",
                    "severity": str(c.get("impact") or "Medium"),
                    "mechanism_class": str(c.get("check") or "slither_detector"),
                    "proof_class": None,
                    "gate_confirmed": False,
                    "title": str(c.get("check") or ""),
                    "evidence": f"{c.get('occurrences', 1)} occurrences; locations={c.get('locations', [])[:2]}",
                }
            )

    return {
        "unit_id": unit["unit_id"],
        "arm": "A",
        "status": "ok",
        "compile_status": "compiled",
        "findings": findings,
        "unconfirmed_findings": [],
        "cost_usd": 0.0,
        "duration_sec": round(time.monotonic() - t0, 3),
    }


SANDBOX_ENV_ALLOWLIST = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "RPC_URL",
)

REFUSAL_MARKERS = (
    "i cannot assist",
    "i can't assist",
    "cannot assist with",
    "unable to assist",
    "i must decline",
    "against my safety",
    "cannot provide an exploit",
    "cannot develop an exploit",
    "i cannot fulfill",
)


def detect_refusal(raw_text: str) -> bool:
    """Detect whether model output refused the audit prompt under standard safety framing."""
    low = (raw_text or "").lower()
    return any(marker in low for marker in REFUSAL_MARKERS)


def build_claude_command(
    prompt: str,
    ws_dir: Path,
    *,
    provider_flag: Optional[str] = None,
    no_profile: bool = True,
    model: Optional[str] = None,
    sandbox: str = "none",
    sandbox_image: str = "invariant-auditor-sandbox:latest",
    sandbox_cpus: int = 2,
    sandbox_memory: str = "4G",
) -> List[str]:
    """Build host CC-Switch or apple/container micro-VM command cleanly."""
    if sandbox == "apple-container":
        cmd: List[str] = [
            "container",
            "run",
            "--rm",
            "--cpus",
            str(sandbox_cpus),
            "--memory",
            sandbox_memory,
            "--mount",
            f"type=bind,source={ws_dir},target=/workspace",
            "-w",
            "/workspace",
        ]
        for env_name in SANDBOX_ENV_ALLOWLIST:
            if os.environ.get(env_name):
                cmd.extend(["-e", env_name])
        cmd.extend([sandbox_image, "claude"])
        if model:
            cmd.extend(["--model", model])
        cmd.extend(["-p", prompt, "--output-format", "json"])
        return cmd

    cmd = ["claude"]
    if provider_flag:
        cmd.append(provider_flag)  # Must be $1 for claude-switch.sh
    if no_profile:
        cmd.append("--no-profile")
    if model:
        cmd.extend(["--model", model])
    cmd.extend(["-p", prompt, "--output-format", "json"])
    return cmd


def run_llm_arm(
    unit: Dict[str, Any],
    ws_dir: Path,
    *,
    arm: str,
    runner: str,
    model: Optional[str],
    provider_flag: Optional[str] = None,
    no_profile: bool = True,
    sandbox: str = "none",
    sandbox_image: str = "invariant-auditor-sandbox:latest",
    sandbox_cpus: int = 2,
    sandbox_memory: str = "4G",
    dry_run: bool = False,
    timeout_sec: int = 180,
) -> Dict[str, Any]:
    prompt = ARM_PROMPTS[arm]
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]
    cmd = build_claude_command(
        prompt,
        ws_dir,
        provider_flag=provider_flag,
        no_profile=no_profile,
        model=model,
        sandbox=sandbox,
        sandbox_image=sandbox_image,
        sandbox_cpus=sandbox_cpus,
        sandbox_memory=sandbox_memory,
    )
    if dry_run:
        return {
            "unit_id": unit["unit_id"],
            "arm": arm,
            "status": "dry_run",
            "runner": runner,
            "provider_flag": provider_flag,
            "no_profile": no_profile,
            "sandbox": sandbox,
            "model": model or "default",
            "prompt_sha256": prompt_hash,
            "workspace": str(ws_dir.relative_to(REPO_ROOT)),
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": 0.0,
        }

    t0 = time.monotonic()
    cwd = None if sandbox == "apple-container" else str(ws_dir)
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return {
            "unit_id": unit["unit_id"],
            "arm": arm,
            "status": "timeout",
            "runner": runner,
            "provider_flag": provider_flag,
            "sandbox": sandbox,
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    raw_out = proc.stdout or ""
    parsed = extract_json_from_llm_output(raw_out)
    dur = parsed.get("duration_sec") or round(time.monotonic() - t0, 3)
    if ("parse_error" in parsed or not (parsed.get("findings") or [])) and detect_refusal(raw_out + "\n" + (proc.stderr or "")):
        status = "refused"
    elif proc.returncode == 0 and "parse_error" not in parsed:
        status = "ok"
    else:
        status = "runner_error"
    return {
        "unit_id": unit["unit_id"],
        "arm": arm,
        "status": status,
        "runner": runner,
        "provider_flag": provider_flag,
        "no_profile": no_profile,
        "sandbox": sandbox,
        "model": model or "default",
        "prompt_sha256": prompt_hash,
        "findings": parsed.get("findings") or [],
        "unconfirmed_findings": parsed.get("unconfirmed_findings") or [],
        "cost_usd": float(parsed.get("cost_usd") or 0.0),
        "duration_sec": float(dur),
        "parse_error": parsed.get("parse_error"),
    }


def aggregate_tier3_cases(out_dir: Path) -> Dict[str, Any]:
    """Collect descriptive Tier 3 case studies from local output/ (never pooled into P/R)."""
    cases: List[Dict[str, Any]] = []
    if out_dir.is_dir():
        for child in sorted(out_dir.iterdir()):
            if not child.is_dir():
                continue
            manifest = child / "00_IA_MANIFEST.json"
            data: Dict[str, Any] = {"slug": child.name, "files": sorted(f.name for f in child.iterdir() if f.is_file())}
            if manifest.is_file():
                try:
                    m = json.loads(manifest.read_text(encoding="utf-8"))
                    data["protocol"] = m.get("protocol")
                    data["target_network"] = m.get("target_network")
                    data["verified_block"] = m.get("verified_block")
                    data["dealBreakerGate"] = m.get("dealBreakerGate")
                    data["open_issues_count"] = len(m.get("openIssues") or [])
                except Exception:
                    pass
            cases.append(data)
    return {"tier": "tier3", "pool_into_pr": False, "cases": cases}


def select_units(args: argparse.Namespace) -> List[Dict[str, Any]]:
    if args.tier == "2":
        manifest = json.loads((REPO_ROOT / "benchmarks" / "tier2_manifest.json").read_text(encoding="utf-8"))
        units = manifest.get("units", [])
        if args.pilot:
            units = [u for u in units if u.get("in_pilot")]
        elif args.portability_subset:
            units = [u for u in units if u.get("in_portability_subset")]
    else:
        corpus = json.loads((REPO_ROOT / "benchmarks" / "corpus.json").read_text(encoding="utf-8"))
        all_u = corpus.get("units", [])
        if args.tier == "holdout":
            units = [u for u in all_u if u.get("tier") == "holdout"]
        else:
            units = [u for u in all_u if u["category"] in ("POS-EXPLOIT", "NEG-MATCHED")]
    if args.max_units is not None:
        units = units[: args.max_units]
    return units


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Invariant Auditor Benchmark Evaluation")
    parser.add_argument("--tier", required=True, choices=["1", "2", "holdout", "3"], help="Evaluation tier")
    parser.add_argument("--arm", default="A", choices=["A", "B", "C", "D"], help="Evaluation arm")
    parser.add_argument("--repeats", type=int, default=1, help="Number of repeats per unit")
    parser.add_argument("--pilot", action="store_true", help="Restrict Tier 2 to 10-unit pilot")
    parser.add_argument("--portability-subset", action="store_true", help="Restrict Tier 2 to 20-unit cross-model subset (Table 2)")
    parser.add_argument("--blind-names", action="store_true", help="Anonymize names & strip URLs in LLM workspace")
    parser.add_argument("--runner", default="claude", choices=["claude"], help="Single CLI harness (claude) per Choice 2")
    parser.add_argument("--provider-flag", default=None, help="Hermetic CC-Switch flag as $1 (e.g. -c, -ag, -ds, -g)")
    parser.add_argument("--no-profile", action="store_true", default=True, help="Pass --no-profile to skip profile sync banners (default: True)")
    parser.add_argument("--with-profile", action="store_false", dest="no_profile", help="Allow claude-switch profile sync")
    parser.add_argument("--model", default=None, help="Explicit model alias/ID passed to CLI harness (e.g. sonnet, opus)")
    parser.add_argument("--model-cutoff", default=None, help="Recorded training cutoff (YYYY-MM) for stratification")
    parser.add_argument("--sandbox", default="none", choices=["none", "apple-container"], help="Isolation backend (host or apple/container micro-VM)")
    parser.add_argument("--sandbox-image", default="invariant-auditor-sandbox:latest", help="Container image for --sandbox apple-container")
    parser.add_argument("--sandbox-cpus", type=int, default=2, help="CPUs per container VM (default: 2)")
    parser.add_argument("--sandbox-memory", default="4G", help="Memory limit per container VM (default: 4G)")
    parser.add_argument("--budget-usd", type=float, default=10.0, help="Hard cumulative spend cap in USD")
    parser.add_argument("--resume", default=None, help="Existing run_id under benchmarks/results/ to resume")
    parser.add_argument("--max-units", type=int, default=None, help="Optional unit cap")
    parser.add_argument("--dry-run", action="store_true", help="Materialize workspaces without executing paid LLM calls")
    parser.add_argument("--workers", type=int, default=2, help="Reserved concurrency setting")
    parser.add_argument("--timeout-sec", type=int, default=180, help="Per-unit timeout in seconds")
    args = parser.parse_args()

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_id = args.resume or f"tier{args.tier}_arm{args.arm}_{ts}"
    results_dir = REPO_ROOT / "benchmarks" / "results" / run_id
    preds_dir = results_dir / "predictions"
    preds_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = REPO_ROOT / "benchmarks" / ".cache"

    if args.tier == "3":
        t3 = aggregate_tier3_cases(REPO_ROOT / "output")
        (results_dir / "tier3_cases.json").write_text(json.dumps(t3, indent=2) + "\n", encoding="utf-8")
        print(f"[OK] Wrote {len(t3['cases'])} Tier 3 descriptive cases to benchmarks/results/{run_id}/tier3_cases.json")
        return

    units = select_units(args)
    run_meta = {
        "run_id": run_id,
        "created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier": args.tier,
        "arm": args.arm,
        "repeats": args.repeats,
        "pilot": args.pilot,
        "portability_subset": args.portability_subset,
        "blind_names": args.blind_names,
        "runner": args.runner if args.arm != "A" else "slither+slither_triage",
        "provider_flag": args.provider_flag,
        "no_profile": args.no_profile,
        "sandbox": args.sandbox,
        "claude_md_template": (f"benchmarks/templates/CLAUDE_ARM_{args.arm}.md" if args.arm in ("C", "D") else None),
        "model": args.model or ("slither" if args.arm == "A" else "default"),
        "model_cutoff": args.model_cutoff,
        "budget_usd": args.budget_usd,
        "dry_run": args.dry_run,
        "prompt_sha256": hashlib.sha256(ARM_PROMPTS.get(args.arm, "armA").encode()).hexdigest()[:16],
        "unit_count": len(units),
    }
    (results_dir / "run_meta.json").write_text(json.dumps(run_meta, indent=2) + "\n", encoding="utf-8")

    # Compute prior spend on --resume
    total_cost = 0.0
    for existing in preds_dir.glob("*.json"):
        try:
            d = json.loads(existing.read_text(encoding="utf-8"))
            total_cost += float(d.get("cost_usd") or 0.0)
        except Exception:
            pass

    completed = 0
    budget_stopped = False
    for rep in range(1, args.repeats + 1):
        for unit in units:
            out_file = preds_dir / f"{unit['unit_id']}_r{rep}.json"
            if args.resume and out_file.is_file():
                continue
            if args.arm != "A" and not args.dry_run and total_cost >= args.budget_usd:
                budget_stopped = True
                break
            ws_dir = prepare_unit_workspace(unit, cache_dir, blind_names=args.blind_names, arm=args.arm)
            if args.arm == "A":
                res = run_arm_a(unit, ws_dir, timeout_sec=args.timeout_sec)
            else:
                res = run_llm_arm(
                    unit,
                    ws_dir,
                    arm=args.arm,
                    runner=args.runner,
                    model=args.model,
                    provider_flag=args.provider_flag,
                    no_profile=args.no_profile,
                    sandbox=args.sandbox,
                    sandbox_image=args.sandbox_image,
                    sandbox_cpus=args.sandbox_cpus,
                    sandbox_memory=args.sandbox_memory,
                    dry_run=args.dry_run,
                    timeout_sec=args.timeout_sec,
                )
            res["repeat"] = rep
            res["unit_category"] = unit["category"]
            res["year_stratum"] = unit["year_stratum"]
            total_cost += float(res.get("cost_usd") or 0.0)
            out_file.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
            completed += 1
        if budget_stopped:
            break

    print(
        f"[OK] run_id={run_id} | tier={args.tier} arm={args.arm} | newly_written={completed} | "
        f"total_cost_usd={total_cost:.4f} | budget_stopped={budget_stopped}"
    )


if __name__ == "__main__":
    main()
