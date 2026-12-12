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
import concurrent.futures
import datetime
import hashlib
import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))


_SECRET_URL_RE = re.compile(r"https?://[^\s\"'<>]*")


def _redact_secret_urls(text: str) -> str:
    """Redact API keys inside URLs before persisting model output.

    A pinned-fork run hands the agent an RPC URL in its environment. If the model echoes it in
    evidence, the key would land in a committed prediction file. Keep the host, blank the key.
    """
    def _one(m: "re.Match[str]") -> str:
        url = m.group(0)
        parts = url.split("/")
        # Alchemy/Infura-style keys are the last path segment and are long, opaque tokens.
        if len(parts) >= 5 and len(parts[-1]) >= 20:
            return "/".join(parts[:-1] + ["<REDACTED>"])
        return url

    return _SECRET_URL_RE.sub(_one, text)


def _sanitize_paths(text: str) -> str:
    """Redact machine-local filesystem paths and secret-bearing URLs before persisting any benchmark output."""
    if not text:
        return ""
    out = text.replace(str(REPO_ROOT), "<REPO_ROOT>").replace(str(Path.home()), "<HOME>")
    out = re.sub(r"/(Users|home)/[a-zA-Z0-9_.-]+", "<HOME>", out)
    return _redact_secret_urls(out)


def _sanitize_findings(findings: Any) -> List[Dict[str, Any]]:
    """Redact machine paths in finding text — committed predictions are public and the model quotes the paths it read."""
    if not isinstance(findings, list):
        return []
    return [
        {k: (_sanitize_paths(v) if isinstance(v, str) else v) for k, v in f.items()}
        if isinstance(f, dict) else f
        for f in findings
    ]

_TURN_GUIDANCE = (
    " Read `target_summary.md` first: it indexes every core contract's functions with line numbers. "
    "Then read target code with offset/limit slices of at most 400 lines per Read (never read a whole "
    "multi-thousand-line file). Read at most 8 core_files total, in 2-3 parallel batches. `core_files` in "
    "target_manifest.json is pre-ranked by relevance and capped; the full set stays on disk under src/. "
    "After the last Read, emit ONLY the final JSON object immediately — do not re-read files you have "
    "already read."
)

ARM_PROMPTS: Dict[str, str] = {
    "B": (
        "You are a smart contract security auditor. Read ONLY `target_manifest.json` and the "
        "Solidity files under `src/` in the current directory. Identify all genuine Critical or High "
        "vulnerabilities (do not report informational/gas issues)."
        + _TURN_GUIDANCE
        + " Respond ONLY with a valid JSON object of the form: "
        '{"findings": [{"contract": "<name_or_addr>", "function": "<fn>", "severity": "Critical|High", '
        '"mechanism_class": "<class>", "proof_class": "PROFIT_EXTRACTION|SOLVENCY_OR_INVARIANT_BREAK|'
        'LIVENESS_FREEZE|PRIVILEGED_BLAST_RADIUS", "gate_confirmed": false, "title": "<short>", '
        '"evidence": "<concise>"}]}. If no Critical or High vulnerability exists, return {"findings": []}.'
    ),
    "C": (
        "You are running Invariant Auditor analysis WITHOUT PoC execution. Read `target_manifest.json` "
        "and `src/`. Decompose the system into PAI dimensions (Reservoir, Inflow, Outflow, Valuation Oracle), "
        "check boundary conditions, reentrancy, access control, accounting/rounding, and proxy storage. "
        "Do NOT run forge or write PoC tests. Classify each Critical/High candidate honestly."
        + _TURN_GUIDANCE
        + " Return ONLY JSON: "
        '{"findings": [{"contract": "<name_or_addr>", "function": "<fn>", "severity": "Critical|High", '
        '"mechanism_class": "<class>", "proof_class": "PROFIT_EXTRACTION|SOLVENCY_OR_INVARIANT_BREAK|'
        'LIVENESS_FREEZE|PRIVILEGED_BLAST_RADIUS", "gate_confirmed": false, "title": "<short>", '
        '"evidence": "<concise>"}]}. If secure, return {"findings": []}.'
    ),
    "D": (
        "You are running FULL Invariant Auditor with FAIL-CLOSED Foundry PoC verification. Read "
        "`target_manifest.json` (which includes chain and fork_block) and `src/`."
        + _TURN_GUIDANCE
        + " 1) Decompose PAI invariants and run Slither/static triage. "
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


_SOL_CODECOMMENT_RE = re.compile(
    r"//[^\n]*|/\*.*?\*/|\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'",
    re.DOTALL,
)
_SOL_TYPE_DECL_RES = (
    re.compile(r"\b(?:abstract\s+)?(?:contract|interface|library)\s+([A-Za-z_$][A-Za-z0-9_$]*)"),
    re.compile(r"\b(?:struct|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)"),
)
_FN_DECL_RE = re.compile(
    r"\bfunction\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(([^)]*)\)([^{;]*)", re.DOTALL
)
_SOL_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_SOL_KEYWORDS = frozenset(
    """pragma solidity import from as contract interface library abstract function modifier
    event error struct enum mapping returns return public private internal external pure view
    payable virtual override memory storage calldata if else for while do break continue new
    delete emit revert try catch constructor receive fallback assembly unchecked let true false
    is using type immutable constant indexed anonymous address bool string bytes uint int
    msg tx block this super""".split()
)


def _blank_comments_and_strings(text: str) -> str:
    """Replace comments and string literals with spaces, preserving offsets and newlines."""
    def _blank(m: "re.Match[str]") -> str:
        return "".join(ch if ch == "\n" else " " for ch in m.group(0))

    return _SOL_CODECOMMENT_RE.sub(_blank, text)


_VISIBILITY_RE = re.compile(
    r"\b(public|external|internal|private)\b"
)


def _internal_function_names(masked_files: Dict[str, str]) -> Set[str]:
    """Names of functions that are internal/private (or have no visibility, i.e. default internal).

    Public and external names are omitted: Arm D forks real bytecode and their selectors are
    ABI-fixed, so renaming them would break the fork PoC.
    """
    names: Set[str] = set()
    for text in masked_files.values():
        for m in _FN_DECL_RE.finditer(text):
            name, _params, tail = m.group(1), m.group(2), m.group(3)
            vis = _VISIBILITY_RE.search(tail)
            if vis and vis.group(1) in ("public", "external"):
                continue
            names.add(name)
    return names


def blind_identifiers(files: Dict[str, str]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Rename Solidity declarations consistently across a unit's files.

    File renaming alone leaves `contract Vault` and `function _liquidate` intact, so a model
    that memorised an exploit still reads the real names. This rewrites every declared
    contract/interface/library, struct/enum, and internal/private function to a stable opaque
    token in all files at once so cross-file references stay coherent.

    Deliberately NOT renamed:
    - public/external functions: Arm D forks real bytecode and their selectors are ABI-fixed,
      so a renamed name could never hit the live contract and the fork PoC would be invalid;
    - `error` and `event` declarations: their names feed 4-byte selectors that a fork PoC
      matches in `expectRevert`, so renaming them breaks the proof path;
    - revert strings and comments: left intact, since stripping them buys little and risks
      changing semantics.

    Returns (rewritten files, reverse map of blinded -> original). The reverse map is what
    lets the judge score a finding that cites `zBlind3z` against the real label.
    """
    masked = {p: _blank_comments_and_strings(t) for p, t in files.items()}

    declared: Dict[str, int] = {}
    for text in masked.values():
        for rx in _SOL_TYPE_DECL_RES:
            for m in rx.finditer(text):
                name = m.group(1)
                if name and name not in _SOL_KEYWORDS:
                    declared[name] = declared.get(name, 0) + 1

    internal_fns = _internal_function_names(masked)
    for name in internal_fns:
        if name not in _SOL_KEYWORDS:
            declared[name] = declared.get(name, 0) + 1

    mapping = {name: f"zBlind{k}z" for k, name in enumerate(sorted(declared))}
    if not mapping:
        return dict(files), {}

    out: Dict[str, str] = {}
    for path, text in files.items():
        mask = masked[path]
        chunks: List[str] = []
        cursor = 0
        for m in _SOL_IDENT_RE.finditer(mask):
            token = m.group(0)
            new = mapping.get(token)
            if new is None:
                continue
            chunks.append(text[cursor:m.start()])
            chunks.append(new)
            cursor = m.end()
        chunks.append(text[cursor:])
        out[path] = "".join(chunks)

    return out, {v: k for k, v in mapping.items()}


def unblind_finding(obj: Any, reverse: Dict[str, str]) -> Any:
    """Restore real identifiers in a finding dict so scoring runs against the true label.

    Only the opaque `zBlindNz` tokens this module emits are replaced, and only in string
    values, so a token the model invented is left alone rather than mapped by accident.
    """
    if not reverse:
        return obj
    if isinstance(obj, str):
        return re.sub(r"zBlind\d+z", lambda m: reverse.get(m.group(0), m.group(0)), obj)
    if isinstance(obj, list):
        return [unblind_finding(v, reverse) for v in obj]
    if isinstance(obj, dict):
        return {k: unblind_finding(v, reverse) for k, v in obj.items()}
    return obj


def _load_blind_reverse(ws_dir: Path) -> Dict[str, str]:
    p = ws_dir / "blind_map.json"
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    rev = data.get("reverse")
    return rev if isinstance(rev, dict) else {}


def apply_identifier_blinding(src_dir: Path, ws_dir: Path) -> Dict[str, str]:
    """Blind in-source identifiers across every `.sol` under `src_dir` and record the reverse map."""
    paths = sorted(p for p in src_dir.rglob("*.sol") if p.is_file())
    files = {str(p): p.read_text(encoding="utf-8", errors="replace") for p in paths}
    rewritten, reverse = blind_identifiers(files)
    for p_str, text in rewritten.items():
        Path(p_str).write_text(text, encoding="utf-8")
    if reverse:
        (ws_dir / "blind_map.json").write_text(
            json.dumps({"reverse": reverse}, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return reverse


def _safe_relpath(raw_key: str, idx: int, blind_names: bool) -> Path:
    if blind_names:
        return Path(f"Contract_{idx:02d}.sol")
    parts = [p for p in Path(raw_key.replace("\\", "/")).parts if p not in ("", ".", "..", "/")]
    if not parts:
        return Path(f"Contract_{idx:02d}.sol")
    return Path(*parts)


_FILE_MARKER_RE = re.compile(r"^//\s*File:\s*(.+?)\s*$", re.MULTILINE)


def split_concatenated_blob(raw_text: str) -> Optional[Dict[str, str]]:
    """Split an Etherscan multi-file concatenation on `// File: <path>` markers.

    Returns an ordered {raw_key: content} map, or None when fewer than two markers exist
    (a single-file source, which must be written whole).
    """
    if not raw_text:
        return None
    matches = list(_FILE_MARKER_RE.finditer(raw_text))
    if len(matches) < 2:
        return None
    out: Dict[str, str] = {}
    for idx, m in enumerate(matches):
        key = m.group(1).replace("\\", "/").strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_text)
        body = raw_text[start:end].strip("\n")
        if not key or not body.strip():
            continue
        base = key
        n = 1
        while base in out:
            n += 1
            root, dot, ext = key.rpartition(".")
            base = f"{root}_{n}.{ext}" if dot else f"{key}_{n}"
        out[base] = body + "\n"
    return out or None


_CONTRACT_DECL_RE = re.compile(
    r"^\s*(?:abstract\s+)?(contract|library|interface)\s+([A-Za-z_$][\w$]*)", re.MULTILINE
)
_FUNCTION_DECL_RE = re.compile(
    r"^\s*function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)([^{;]*)", re.MULTILINE
)

MAX_CORE_FILES = 12
MAX_SUMMARY_FILES = 12
MAX_SUMMARY_BYTES = 24_000


def summarize_solidity(path: Path, rel: str) -> List[str]:
    """Emit contract + function signatures with line ranges so the model can read slices, not whole files."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    total = text.count("\n") + 1
    lines = [f"- `{rel}` ({total} lines)"]
    for m in _CONTRACT_DECL_RE.finditer(text):
        kind, name = m.group(1), m.group(2)
        line_no = text.count("\n", 0, m.start()) + 1
        lines.append(f"  - {kind} **{name}** (L{line_no})")
    fn_count = 0
    for m in _FUNCTION_DECL_RE.finditer(text):
        name, params, tail = m.group(1), m.group(2), m.group(3)
        line_no = text.count("\n", 0, m.start()) + 1
        vis = "external" if "external" in tail else "public" if "public" in tail else "internal" if "internal" in tail else ""
        mut = " view" if " view" in tail else " pure" if " pure" in tail else ""
        flat = " ".join(params.split())
        if len(flat) > 80:
            flat = flat[:77] + "..."
        lines.append(f"    - L{line_no}: {name}({flat}){f' {vis}' if vis else ''}{mut}")
        fn_count += 1
        if fn_count >= 80:
            lines.append("    - … (more functions truncated)")
            break
    return lines


_ROLE_PRIORITY = {
    "primary_contract": 0,
    "proxy_implementation": 1,
    "primary_target": 2,
    "related_contract": 3,
    "repository_scope": 4,
}


def write_target_summary(ws_dir: Path, contracts: List[Dict[str, Any]]) -> None:
    """Write a compact signature index the LLM arms read instead of whole source files."""
    out: List[str] = [
        "# Target Summary",
        "",
        "Signature index for the target closure. Read a specific file with offset/limit around the",
        "listed line numbers instead of reading whole files.",
        "",
    ]
    shown = 0
    # Real logic first: a thin proxy often leads the manifest, and an empty contract heading
    # wastes the byte budget the model reads before anything else.
    ordered = sorted(
        contracts,
        key=lambda c: _ROLE_PRIORITY.get(str(c.get("role")), len(_ROLE_PRIORITY)),
    )
    for c in ordered:
        if shown >= MAX_SUMMARY_FILES:
            break
        blocks: List[List[str]] = []
        for rel in (c.get("core_files") or c.get("files") or [])[:MAX_SUMMARY_FILES]:
            p = ws_dir / rel
            if not p.is_file():
                continue
            block = summarize_solidity(p, rel)
            if block:
                blocks.append(block)
        if not blocks:
            continue
        out.append(f"## {c.get('name') or 'Contract'} ({c.get('address') or 'repository scope'})")
        out.append(f"role: {c.get('role')}; compiler: {c.get('compiler')}; total_files: {c.get('total_files')}")
        for block in blocks:
            if shown >= MAX_SUMMARY_FILES:
                break
            out.extend(block)
            shown += 1
        out.append("")
    text = "\n".join(out) + "\n"
    if len(text) > MAX_SUMMARY_BYTES:
        cut = text[:MAX_SUMMARY_BYTES]
        text = cut[: cut.rfind("\n")] + "\n\n… (summary truncated; read core_files directly for the rest)\n"
    (ws_dir / "target_summary.md").write_text(text, encoding="utf-8")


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
        # Preserve remappings.txt from Standard JSON Input if present
        if stripped.startswith("{{") and stripped.endswith("}}"):
            try:
                inner = json.loads(stripped[1:-1])
                remaps = ((inner.get("settings") or {}).get("remappings")) if isinstance(inner, dict) else None
                if isinstance(remaps, list) and remaps and not blind_names:
                    (out_src_dir.parent / "remappings.txt").write_text(
                        "\n".join(str(r) for r in remaps) + "\n", encoding="utf-8"
                    )
            except Exception:
                pass
        for idx, (raw_key, content) in enumerate(sorted(sources_map.items())):
            rel = _safe_relpath(raw_key, idx, blind_names)
            dest = out_src_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            txt = strip_blinding_headers(content) if blind_names else content
            dest.write_text(txt, encoding="utf-8")
            written.append(str(rel).replace("\\", "/"))
    else:
        blob_split = split_concatenated_blob(raw_text)
        if blob_split:
            for raw_key, content in blob_split.items():
                rel = _safe_relpath(raw_key, len(written), blind_names)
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


EXCLUDED_REPO_DIRS = {
    ".git",
    "test",
    "tests",
    "script",
    "scripts",
    "audit",
    "audits",
    "node_modules",
    "reports",
    "report",
    "out",
    "broadcast",
    "cache",
}


_README_GH_LINK_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/tree/([^\s\)\]'\"<>#]+))?"
)
# A scope-style heading is where a C4 README names the code under review, as opposed to the
# "known issues" prose above it which name third-party dependencies that must not be audited.
_README_SCOPE_HEADING_RE = re.compile(
    r"^[ \t]*#{1,6}[ \t]*[^\n]*\b(scope|source code|repositories?|repository)\b",
    re.IGNORECASE | re.MULTILINE,
)
_MAX_SPONSOR_CANDIDATES = 5


def _normalize_repo_token(token: str) -> str:
    """Strip prose punctuation a URL absorbed when it ran into a sentence, and a `.git` suffix."""
    token = token.rstrip(".,;:!?")
    if token.endswith(".git"):
        token = token[:-4]
    return token


def _extract_sponsor_candidates(readme_text: str) -> List[Tuple[str, Optional[str], bool]]:
    """Rank (owner/repo, branch, in_scope) sponsor links in a Code4rena README.

    Links under a scope-style heading come first because the prose above it names dependency
    repositories the README explicitly declares out of scope. `in_scope` lets the caller refuse
    to audit a dependency when none of the actual target repos contains source.
    """
    text = readme_text or ""
    scope_match = _README_SCOPE_HEADING_RE.search(text)
    scope_offset = scope_match.start() if scope_match else None
    ranked: List[Tuple[bool, str, Optional[str]]] = []
    for m in _README_GH_LINK_RE.finditer(text):
        owner = m.group(1)
        if owner.lower() == "code-423n4":
            continue
        repo = _normalize_repo_token(m.group(2))
        if not repo:
            continue
        branch = m.group(3).rstrip("/") if m.group(3) else None
        in_scope = scope_offset is not None and m.start() >= scope_offset
        ranked.append((in_scope, f"{owner}/{repo}", branch))

    ordered = [r for r in ranked if r[0]] + [r for r in ranked if not r[0]]
    merged: Dict[str, Tuple[Optional[str], bool]] = {}
    for in_scope, slug, branch in ordered:
        if slug not in merged:
            merged[slug] = (branch, in_scope)
        elif merged[slug][0] is None and branch:
            merged[slug] = (branch, merged[slug][1])
    return [(slug, branch, in_scope) for slug, (branch, in_scope) in merged.items()]


def _extract_sponsor_repo_from_readme(readme_text: str) -> Tuple[Optional[str], Optional[str]]:
    """Extract the best-guess (owner/repo, branch) sponsor link from a Code4rena README."""
    candidates = _extract_sponsor_candidates(readme_text)
    if not candidates:
        return None, None
    slug, branch, _ = candidates[0]
    return slug, branch


def _collect_non_excluded_sols(root_dir: Path) -> List[Path]:
    sols: List[Path] = []
    for root, dirs, files in os.walk(root_dir):
        dirs[:] = [d for d in sorted(dirs) if d.lower() not in EXCLUDED_REPO_DIRS and not d.startswith(".")]
        for fname in sorted(files):
            if fname.endswith(".sol"):
                sols.append(Path(root) / fname)
    return sols


def _ensure_submodules(clone_dir: Path) -> None:
    """Populate submodules on an existing checkout.

    A clone made before submodule support landed has empty `lib/<dep>/` dirs, and the early return
    above would otherwise keep the unit permanently unbuildable.
    """
    if not (clone_dir / ".gitmodules").is_file():
        return
    try:
        subprocess.run(
            ["git", "-C", str(clone_dir), "submodule", "update", "--init", "--depth", "1", "--quiet"],
            capture_output=True,
            text=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired:
        # A slow submodule fetch is a per-unit network problem, not a reason to abort the sweep.
        return


def _shallow_clone_repo(repo_slug: str, dest_dir: Path, branch: Optional[str] = None) -> Tuple[bool, str]:
    if (dest_dir / ".git").is_dir():
        _ensure_submodules(dest_dir)
        return True, "ok"
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    # `--recurse-submodules` matters: C4 repos vendor OpenZeppelin as a submodule, and a plain
    # shallow clone leaves `lib/openzeppelin-contracts/` as an empty directory. Every
    # `@openzeppelin/...` import is then unresolvable and the unit cannot compile.
    cmd = ["git", "clone", "--quiet", "--depth", "1", "--recurse-submodules", "--shallow-submodules"]
    if branch:
        cmd.extend(["--branch", str(branch)])
    cmd.extend([f"https://github.com/{repo_slug}.git", str(dest_dir)])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        shutil.rmtree(dest_dir, ignore_errors=True)
        return False, "clone_timeout"
    if res.returncode == 0:
        return True, "ok"
    if branch:
        # Retry default branch if explicit tag/branch ref cannot be resolved
        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        fallback = [
            "git", "clone", "--quiet", "--depth", "1", "--recurse-submodules", "--shallow-submodules",
            f"https://github.com/{repo_slug}.git", str(dest_dir),
        ]
        try:
            res2 = subprocess.run(fallback, capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired:
            shutil.rmtree(dest_dir, ignore_errors=True)
            return False, "clone_timeout"
        if res2.returncode == 0:
            return True, "ok"
    return False, "clone_failed"


def _lockfile_versions(source_root: Path) -> Dict[Tuple[str, str], str]:
    """Map `(package, declared spec)` to the exact version the lockfile chose for that spec.

    Keyed by the spec, not just the name: a transitive dependency can lock two majors of the same
    package (erc4337 locks `@openzeppelin/contracts@3.4.2-solc-0.7` and `@^5.1.0`), and only the
    one satisfying the repo's own declared range is the source the compiler needs.
    """
    versions: Dict[Tuple[str, str], str] = {}
    lock_path = source_root / "package-lock.json"
    if lock_path.is_file():
        try:
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            lock = {}
        for path, entry in (lock.get("packages") or {}).items():
            if not path.startswith("node_modules/") or "/node_modules/" in path[len("node_modules/"):]:
                continue
            name = path[len("node_modules/"):]
            ver = (entry or {}).get("version")
            if ver:
                versions[(name, "")] = ver
        return versions
    yarn_lock = source_root / "yarn.lock"
    if not yarn_lock.is_file():
        return versions
    try:
        text = yarn_lock.read_text(encoding="utf-8")
    except OSError:
        return versions
    for block in text.split("\n\n"):
        head = block.split(":", 1)[0].strip().strip('"')
        ver_match = re.search(r'^\s+version\s+"?([^"\n]+)"?', block, flags=re.M)
        if not head or not ver_match:
            continue
        ver = ver_match.group(1).strip()
        for spec in head.split(", "):
            spec = spec.strip().strip('"')
            if spec.startswith("@"):
                parts = spec.split("/")
                if len(parts) < 2:
                    continue
                name, _, rng = parts[1].partition("@")
                name = f"{parts[0]}/{name}"
            else:
                name, _, rng = spec.partition("@")
            if name:
                versions[(name, rng)] = ver
    return versions


def _workspace_package_jsons(source_root: Path, max_depth: int = 4) -> List[Path]:
    """List `package.json` files inside a workspace, skipping `node_modules` and `.git`.

    A bounded walk, not a fixed glob: a monorepo nests packages at different depths
    (`perennial-v2/packages/perennial/package.json` is three levels down, while a flat
    `root/contracts/package.json` is two), and an unbounded `rglob` would descend into a
    vendored `node_modules` with thousands of entries.
    """
    found: List[Path] = []
    base_depth = len(source_root.parts)
    for root, dirs, files in os.walk(source_root):
        depth = len(Path(root).parts) - base_depth
        if depth >= max_depth:
            dirs[:] = []
        else:
            dirs[:] = [d for d in sorted(dirs) if d not in ("node_modules", ".git")]
        if "package.json" in files:
            found.append(Path(root) / "package.json")
    return found


def _declared_npm_versions(source_root: Path) -> Dict[str, str]:
    """Resolve each declared Solidity-bearing package to an exact, lockfile-backed version.

    A `package.json` gives only a range (`^5.0.2`), and installing "whatever satisfies" makes a
    run non-reproducible: the same unit can vendor different sources months apart. The lockfile
    pins what the submitter built against, so the declared spec is looked up there first.
    """
    pkg_json = source_root / "package.json"
    candidates: List[Path] = []
    if pkg_json.is_file():
        candidates.append(pkg_json)
    else:
        # A workspace monorepo has no root `package.json`; each package declares its own
        # dependencies (`perennial-v2/packages/*/package.json`, three levels down). Walk a
        # bounded depth so a vendored `node_modules` is never scanned.
        candidates.extend(_workspace_package_jsons(source_root))
    declared: Dict[str, str] = {}
    for candidate in candidates:
        try:
            pkg = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for key in ("dependencies", "devDependencies"):
            for name, spec in (pkg.get(key) or {}).items():
                declared.setdefault(name, spec)
    # Lockfiles are per-workspace too, so fold every one found into a single lookup.
    locked: Dict[Tuple[str, str], str] = {}
    for lock in list(source_root.glob("yarn.lock")) + list(source_root.glob("package-lock.json")) + \
            list(source_root.glob("*/yarn.lock")) + list(source_root.glob("*/package-lock.json")):
        for k, v in _lockfile_versions(lock.parent).items():
            locked.setdefault(k, v)
    resolved: Dict[str, str] = {}
    for name, spec in declared.items():
        spec = (spec or "").strip()
        exact = locked.get((name, spec)) or locked.get((name, ""))
        if not exact:
            bare = spec.lstrip("^~=")
            if re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.]+)?", bare):
                exact = bare
        if exact:
            resolved[name] = exact
    return resolved


def _sol_package_imports(sols: Iterable[Path]) -> Set[str]:
    """Bare package roots named by the non-relative imports across `sols`."""
    packages: Set[str] = set()
    for sol in sols:
        try:
            text = sol.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _IMPORT_RE.finditer(text):
            imp = m.group(1).strip()
            if not imp or imp.startswith(".") or imp.startswith("/"):
                continue
            segs = imp.split("/")
            if imp.startswith("@"):
                if len(segs) >= 2:
                    packages.add("/".join(segs[:2]))
            else:
                packages.add(segs[0])
    return packages


def _source_import_packages(source_root: Path) -> Set[str]:
    """Collect the bare package names the repo's own Solidity actually imports.

    Installing a repo's whole `package.json` is wasteful and slow — thorwallet's full tree is
    1.3 GB and eight minutes for four Solidity packages. The imports name exactly what the
    compiler needs, so they drive the install.
    """
    return _sol_package_imports(_collect_non_excluded_sols(source_root))


def _npm_install_package(name: str, version: str, cache_root: Path) -> Optional[Path]:
    """Install one exact `(name, version)` into a shared cache dir and return its package root.

    Per package, not per set: a workspace declares `@equilibria/emptyset-batcher` from a private
    registry, and one unresolvable name aborts an all-at-once `npm install`, losing every other
    package with it. Caching on `(name, version)` also lets unrelated units share a tree.
    """
    key = hashlib.sha256(f"{name}@{version}".encode("utf-8")).hexdigest()[:16]
    install_root = cache_root / key
    marker = install_root / ".installed.json"
    if not marker.is_file():
        install_root.mkdir(parents=True, exist_ok=True)
        (install_root / "package.json").write_text(
            json.dumps({"name": "ia-vendor", "private": True, "dependencies": {name: version}}, indent=2),
            encoding="utf-8",
        )
        cmd = [
            "npm", "install", "--ignore-scripts", "--no-audit", "--no-fund",
            "--loglevel=error", "--package-lock=false",
            # Solidity packages ship peer ranges that npm 7+ refuses to auto-resolve; the exact
            # pins above are what the submitter's lockfile selected, so peer conflicts are moot.
            "--legacy-peer-deps",
        ]
        try:
            res = subprocess.run(cmd, cwd=str(install_root), capture_output=True, text=True, timeout=600)
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            shutil.rmtree(install_root, ignore_errors=True)
            return None
        if res.returncode != 0:
            shutil.rmtree(install_root, ignore_errors=True)
            return None
        marker.write_text(json.dumps({"name": name, "version": version}, indent=2), encoding="utf-8")
    pkg_dir = install_root / "node_modules" / name
    return pkg_dir if pkg_dir.is_dir() else None


def _vendor_npm_sources(source_root: Path, ws_dir: Path, skip: Optional[Set[str]] = None) -> List[str]:
    """Install only the Solidity-bearing npm packages the repo imports, then vendor their `.sol`.

    A Hardhat project keeps its OpenZeppelin/LayerZero sources in a gitignored `node_modules`
    that a shallow clone never populates, so every `@openzeppelin/...` import is unresolvable and
    the unit scores `compile_failed`. Install into the cache once per `(package, version)` and
    copy the Solidity across, so the workspace stays small and repeated runs reuse the tree.

    `skip` names the packages the clone itself provides; a workspace package is often both
    declared at a registry version and present on disk, and the on-disk copy is the one the
    submitter built against.
    """
    wanted = _source_import_packages(source_root)
    if not wanted:
        return []
    versions = _declared_npm_versions(source_root)
    # `wanted` holds only the roots the repo itself imports, but a vendored package's Solidity
    # imports its own peer deps (`oft-evm` -> `@layerzerolabs/oapp-evm`), and those are never
    # named by the repo. Install the requested roots first, then close over what the vendored
    # sources actually import, so the install set is the transitive closure and not just the
    # first hop.
    cache_root = ws_dir.parent.parent / "npm_cache"
    remaps: List[str] = []
    skipped = skip or set()
    pending = [n for n in sorted(wanted) if n in versions and n not in skipped]
    installed: Set[str] = set()
    while pending:
        name = pending.pop()
        if name in installed or name in skipped or name not in versions:
            continue
        installed.add(name)
        pkg_dir = _npm_install_package(name, versions[name], cache_root)
        if pkg_dir is None:
            continue
        sols = [s for s in pkg_dir.rglob("*.sol") if s.is_file()]
        if not sols:
            continue
        for dep in _sol_package_imports(sols):
            if dep not in installed and dep not in skipped and dep in versions:
                pending.append(dep)
        dest_root = ws_dir / "src" / "_npm" / name
        for src in sols:
            dest = dest_root / src.relative_to(pkg_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        rel = dest_root.relative_to(ws_dir).as_posix()
        # `@openzeppelin/contracts/access/Ownable.sol` must resolve under `.../contracts/`, so map
        # the full package name to the package root; the import's tail carries `contracts/`.
        remaps.append(f"{name}/={rel}/")
    return remaps


def _local_packages(source_root: Path) -> Dict[str, Path]:
    """Map every workspace package name declared inside the clone to its directory.

    A yarn/npm workspace lists a sibling as a normal dependency (`@equilibria/perennial-v2:
    1.1.0-rc1`) but the package is never published, so `npm install` cannot resolve it — the
    sources sit in the same clone under `packages/*/`. Reading each `package.json` `name` is the
    only reliable way to know which directory backs a name.
    """
    found: Dict[str, Path] = {}
    for pkg_json in source_root.rglob("package.json"):
        if "node_modules" in pkg_json.parts or ".git" in pkg_json.parts:
            continue
        try:
            meta = json.loads(pkg_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name = meta.get("name")
        if isinstance(name, str) and name and name not in found:
            found[name] = pkg_json.parent
    return found


def _vendor_local_packages(source_root: Path, ws_dir: Path) -> List[str]:
    """Vendor in-repo workspace packages the sources import by name.

    `sherlock-2024-02-perennial-v2-3` is a monorepo of three npm workspaces whose contracts import
    `@equilibria/root/...`, `@equilibria/perennial-v2/...`, and so on. Those packages are local,
    not registry dependencies, so npm vendoring installs nothing for them and the compile fails
    even with every registry package present.
    """
    wanted = _source_import_packages(source_root)
    local = _local_packages(source_root)
    remaps: List[str] = []
    for name in sorted(wanted & set(local)):
        pkg_dir = local[name]
        sols = _collect_non_excluded_sols(pkg_dir)
        if not sols:
            continue
        dest_root = ws_dir / "src" / "_local" / name
        for src in sols:
            dest = dest_root / src.relative_to(pkg_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        remaps.append(f"{name}/={dest_root.relative_to(ws_dir).as_posix()}/")
    return remaps


def _lib_dirs_to_vendor(clone_dir: Path) -> List[Path]:
    """Find every Foundry `lib/` a repo ships, root and nested per-package ones alike.

    A monorepo keeps its submodules under each package (`sherlock-2024-11-tally` has
    `staker/lib/` and `govstaking/lib/` and no root `lib/`), so reading only `<repo>/lib` would
    vendor nothing and every `openzeppelin/...` import would stay unresolvable.
    """
    found: List[Path] = []
    root_lib = clone_dir / "lib"
    if root_lib.is_dir():
        found.append(root_lib)
    else:
        for candidate in sorted(clone_dir.glob("*/lib")):
            if candidate.is_dir():
                found.append(candidate)
    return found


def _populate_repo_dependencies(clone_dir: Path, ws_dir: Path) -> List[str]:
    """Vendor `lib/<pkg>` sources into the workspace and return remappings that resolve them.

    `lib/` is excluded from the source copy (`_collect_non_excluded_sols`) but the repo's own
    contracts import from it (`@openzeppelin/contracts/...`, `forge-std/Test.sol`). Without the
    files and a mapping to them, Slither analyzes zero contracts and writes a `success: true`
    document that reads as a clean scan.
    """
    remaps: List[str] = []
    seen_remaps: Set[str] = set()
    for lib_dir in _lib_dirs_to_vendor(clone_dir):
        # Two subprojects may vendor the same package; prefix the name with the owner so the
        # trees do not overwrite each other, and let the first mapping win.
        prefix = "" if lib_dir.parent == clone_dir else f"{lib_dir.parent.name}__"
        for pkg in sorted(p for p in lib_dir.iterdir() if p.is_dir()):
            sols = [s for s in pkg.rglob("*.sol") if s.is_file()]
            if not sols:
                continue
            dest_root = ws_dir / "src" / "_deps" / f"{prefix}{pkg.name}"
            for src in sols:
                dest = dest_root / src.relative_to(pkg)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
            rel = dest_root.relative_to(ws_dir).as_posix()
            sol_prefix = f"{rel}/src/" if (dest_root / "src").is_dir() else f"{rel}/"
            if pkg.name.startswith("openzeppelin"):
                # C4 repos import the OZ root two ways; map both to the package's contracts dir.
                candidates = (
                    [f"@openzeppelin/={rel}/contracts/", f"@openzeppelin/contracts/={rel}/contracts/"]
                    if (dest_root / "contracts").is_dir()
                    else [f"@openzeppelin/={sol_prefix}"]
                )
            else:
                candidates = [f"{pkg.name}/={sol_prefix}"]
            for r in candidates:
                if r not in seen_remaps:
                    seen_remaps.add(r)
                    remaps.append(r)
    return remaps


def _merge_workspace_remappings(ws_dir: Path, deps_remaps: List[str]) -> None:
    """Write remappings for the workspace, keeping only copied entries that resolve locally.

    A C4 repo's own `remappings.txt` points at `lib/...`, which the workspace does not contain,
    so those entries are dropped rather than left to mislead the compiler.
    """
    kept: List[str] = []
    remaps_file = ws_dir / "remappings.txt"
    if remaps_file.is_file():
        for ln in remaps_file.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            target = ln.split("=", 1)[1].strip().strip("'\"") if "=" in ln else ""
            if target and (ws_dir / target).exists():
                kept.append(ln)
    merged = kept + [r for r in deps_remaps if r not in kept]
    if merged:
        remaps_file.write_text("\n".join(merged) + "\n", encoding="utf-8")


def _materialize_github_repo(
    unit: Dict[str, Any],
    cache_dir: Path,
    ws_dir: Path,
    *,
    blind_names: bool,
) -> List[str]:
    """Shallow-clone pinned GitHub repo (following C4 mitigation sponsor links if empty) into ws_dir/src."""
    src_meta = unit.get("source") or {}
    repo = src_meta.get("repo")
    if not repo:
        return []
    clone_dir = cache_dir / "repos" / unit["unit_id"]
    clone_ok, clone_reason = _shallow_clone_repo(str(repo), clone_dir, src_meta.get("tag"))
    if not clone_ok:
        # Preserve why the clone produced nothing: an unauthenticated/offline `clone_timeout`
        # is a harness/environment failure, not evidence the target has no source. Collapsing
        # both into `no_local_source` would report a network outage as a corpus property.
        unit["_source_error"] = clone_reason
        return []

    source_root = clone_dir
    sols = _collect_non_excluded_sols(source_root)
    if not sols and (clone_dir / "README.md").is_file():
        readme_text = (clone_dir / "README.md").read_text(encoding="utf-8", errors="replace")
        candidates = _extract_sponsor_candidates(readme_text)[:_MAX_SPONSOR_CANDIDATES]
        last_reason: Optional[str] = None
        for idx, (sponsor_repo, sponsor_branch, in_scope) in enumerate(candidates):
            if not in_scope and any(c[2] for c in candidates):
                # The scope section names real target repos and none of them had source; auditing
                # a dependency the README declares out of scope would score the wrong codebase.
                continue
            sponsor_dir = cache_dir / "repos" / f"{unit['unit_id']}__sponsor{'' if idx == 0 else f'_{idx}'}"
            spon_ok, spon_reason = _shallow_clone_repo(sponsor_repo, sponsor_dir, sponsor_branch)
            if not spon_ok:
                last_reason = spon_reason
                continue
            cand_sols = _collect_non_excluded_sols(sponsor_dir)
            if not cand_sols:
                # A README names repos that are spec books, Rust modules, or otherwise source-less;
                # a clone that yields no `.sol` cannot score the unit, so try the next candidate.
                last_reason = "sponsor_no_solidity"
                continue
            source_root = sponsor_dir
            sols = cand_sols
            break
        else:
            if last_reason and last_reason != "sponsor_no_solidity":
                unit["_source_error"] = last_reason

    src_dir = ws_dir / "src"
    copied: List[str] = []
    # Copy remapping/package configs only (omit foundry.toml unless lib/ exists so Slither compiles src/ cleanly)
    if not blind_names:
        for cfg_name in ("remappings.txt", "package.json"):
            p = source_root / cfg_name
            if p.is_file():
                shutil.copy2(p, ws_dir / cfg_name)
        dep_remaps = _populate_repo_dependencies(source_root, ws_dir)
        local_remaps = _vendor_local_packages(source_root, ws_dir)
        npm_remaps = _vendor_npm_sources(
            source_root, ws_dir, skip={r.split("/=", 1)[0] for r in local_remaps}
        )
        merged = dep_remaps + local_remaps + npm_remaps
        if merged:
            _merge_workspace_remappings(ws_dir, merged)

    for idx, fpath in enumerate(sols):
        rel = fpath.relative_to(source_root)
        dest = src_dir / (Path(f"Contract_{idx:03d}.sol") if blind_names else rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        txt = fpath.read_text(encoding="utf-8", errors="replace")
        if blind_names:
            txt = strip_blinding_headers(txt)
        dest.write_text(txt, encoding="utf-8")
        copied.append(str(dest.relative_to(src_dir)).replace("\\", "/"))
    return copied


_AUXILIARY_PATH_SEGMENTS = {
    "interfaces",
    "interface",
    "dependencies",
    "openzeppelin",
    "openzeppelin-contracts",
    "openzeppelin-contracts-upgradeable",
    "node_modules",
    "mocks",
    "mock",
    "test",
    "tests",
}
_AUXILIARY_BASENAMES = {"Errors.sol", "Events.sol", "Constants.sol", "DataTypes.sol"}


def _is_auxiliary_sol_path(rel_path: str) -> bool:
    """Identify boilerplate library/interface/mock Solidity files kept on disk but deprioritized in core_files."""
    p = Path(rel_path.replace("\\", "/"))
    for seg in p.parts[:-1]:
        low = seg.lower()
        if low.startswith("@") or low in _AUXILIARY_PATH_SEGMENTS:
            return True
    name = p.name
    if name in _AUXILIARY_BASENAMES or re.match(r"^I[A-Z].*\.sol$", name):
        return True
    return False


_PROXY_PATH_SEGMENTS = {"proxy", "proxies", "upgradeable"}
_SECURITY_MARKERS = (
    "delegatecall",
    "assembly",
    "selfdestruct",
    "call{",
    ".call(",
    "transfer(",
    "transferFrom(",
    "balanceOf(",
    "getReserves",
    "latestAnswer",
    "price",
    "oracle",
    "onlyOwner",
    "initializer",
)


def _solidity_interest_score(path: Path) -> int:
    """Score a file by how much audit signal it carries, so ranking survives blinded filenames."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return -100
    decls = _CONTRACT_DECL_RE.findall(text)
    kinds = {k for k, _ in decls}
    score = 0
    if "contract" in kinds:
        score += 10
    elif kinds and kinds <= {"interface"}:
        score -= 12
    elif kinds and kinds <= {"library"}:
        score -= 6
    score += min(len(_FUNCTION_DECL_RE.findall(text)) // 5, 6)
    low = text.lower()
    score += sum(2 for marker in _SECURITY_MARKERS if marker in low)
    return score


def rank_core_files(
    core: List[str], target_name: Optional[str], ws_dir: Optional[Path] = None, cap: int = MAX_CORE_FILES
) -> List[str]:
    """Rank files by audit interest, then by name similarity, then cap the LLM-facing list.

    Target code can live under `lib/` (e.g. Aave forks), so nothing is dropped by path. Ordering
    only decides which files the LLM arms are told about; the full set stays on disk.
    """
    if not core:
        return []
    needle = (target_name or "").lower()

    def key(rel: str) -> tuple:
        p = Path(rel)
        stem = p.stem.lower()
        named = 0 if (needle and (needle in stem or stem in needle) and len(stem) >= 4) else 1
        score = -_solidity_interest_score(ws_dir / rel) if ws_dir is not None else 0
        proxyish = 1 if any(seg.lower() in _PROXY_PATH_SEGMENTS for seg in p.parts[:-1]) else 0
        return (score, named, proxyish, -len(p.parts), rel)

    return sorted(core, key=key)[:cap]


def prepare_unit_workspace(
    unit: Dict[str, Any],
    cache_dir: Path,
    *,
    blind_names: bool = False,
    arm: str = "B",
    allow_clone: bool = False,
) -> Path:
    """Create a strictly blinded target workspace containing verified source, target_manifest.json, and per-arm CLAUDE.md."""
    # Namespace by arm. Workspace materialization is additive (no wipe), so two arms on the same
    # unit sharing one tree contaminate each other: an Arm D run writes foundry.toml + lib/ and
    # Slither then takes its Foundry path, which needs a build-info directory that does not exist.
    arm_tag = f"__{arm.upper()}" if arm else ""
    ws_name = f"{unit['unit_id']}{arm_tag}__blind" if blind_names else f"{unit['unit_id']}{arm_tag}"
    ws_dir = cache_dir / "workspaces" / ws_name
    src_dir = ws_dir / "src"
    ws_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    # Materialization is additive, so a remappings.txt left by a prior run (or an older unpack
    # that wrote workspace-root-relative client remaps to ws/remappings.txt) survives and then
    # gets misread as a declared, project-root-relative file. Clear the remap artifacts this
    # function can (re)write before unpacking so the declared file the unpack emits is the only
    # one present. Do not touch src/cN/: that is inside a closure and the unpack rewrites it.
    for stale in (ws_dir / "remappings.txt", ws_dir / "derived_remappings.txt"):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass

    raw_dir = cache_dir / "etherscan_raw"
    chain = unit.get("chain", "eth")
    manifest_contracts: List[Dict[str, Any]] = []
    src_kind = (unit.get("source") or {}).get("kind")

    if src_kind == "github_repo" and allow_clone:
        repo_files = _materialize_github_repo(unit, cache_dir, ws_dir, blind_names=blind_names)
        prefixed = [f"src/{f}" for f in repo_files]
        core = [p for p in prefixed if not _is_auxiliary_sol_path(p)] or prefixed
        manifest_contracts.append(
            {
                "address": None,
                "name": "TargetRepo" if not blind_names else "Contract_0",
                "role": "repository_scope",
                "compiler": None,
                "files": core[:60],
                "core_files": rank_core_files(
                    core, None if blind_names else (unit.get("source") or {}).get("repo"), ws_dir
                ),
                "total_files": len(prefixed),
            }
        )
    else:
        closure_list = unit.get("closure_addresses") or []
        multi_closure = len(closure_list) > 1
        # A single-closure Etherscan unit unpacks into src/ itself and the unpack writes its
        # declared remaps to src/remappings.txt. Clear any left by a prior unpack so a stale
        # declared file cannot shadow the fresh one. (github_repo paths keep their own, handled
        # in the branch above.)
        try:
            (src_dir / "remappings.txt").unlink()
        except FileNotFoundError:
            pass
        for c_idx, c in enumerate(closure_list):
            addr = c["address"]
            raw_file = raw_dir / f"{chain.lower()}_{addr.lower()}.txt"
            unpacked_files: List[str] = []
            if raw_file.is_file():
                fallback = f"Target_{c_idx}" if blind_names else (c.get("name") or f"Target_{c_idx}")
                unpacked_files = unpack_etherscan_source(
                    raw_file.read_text(encoding="utf-8", errors="replace"),
                    src_dir / (f"c{c_idx}" if multi_closure else ""),
                    fallback,
                    blind_names=blind_names,
                )
            prefix = f"src/c{c_idx}/" if multi_closure else "src/"
            prefixed = [f"{prefix}{f}" for f in unpacked_files]
            core = [p for p in prefixed if not _is_auxiliary_sol_path(p)] or prefixed
            manifest_contracts.append(
                {
                    "address": addr,
                    "name": f"Contract_{c_idx}" if blind_names else (c.get("name") or f"Contract_{c_idx}"),
                    "role": c.get("role"),
                    "compiler": c.get("compiler"),
                    "files": core[:60],
                    "core_files": rank_core_files(core, None if blind_names else c.get("name"), ws_dir),
                    "total_files": len(prefixed),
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
    write_target_summary(ws_dir, manifest_contracts)

    if blind_names:
        apply_identifier_blinding(src_dir, ws_dir)

    # Per-arm CLAUDE.md & Foundry hygiene:
    # - Remove stale foundry.toml on non-D arms when lib/ is absent so Slither targets src/ directly.
    # - Populate minimal foundry.toml + test/ + forge-std symlink on Arm D for local fork PoCs.
    foundry_toml = ws_dir / "foundry.toml"
    if arm == "D":
        # A prior run's PoC.t.sol must never survive into a fresh unit: the agent would `forge
        # test` it, see a green receipt for someone else's exploit, and claim it as its own.
        # `out/` and `cache/` are build products of that PoC and go with it.
        for stale_dir in ("test", "out", "cache"):
            d = ws_dir / stale_dir
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
        (ws_dir / "test").mkdir(exist_ok=True)
        # Vendored deps land under src/_npm, src/_local, src/_deps and src/lib, so forge treats
        # every file in them as a compile root. Package test/, mocks/, certora harnesses and
        # OZ<5 proxy artifacts then fail to compile (`Undeclared identifier _ADMIN_SLOT`,
        # missing `../patched/*.sol`) even though the PoC never imports them. skip keeps them
        # importable without making them roots. A cached workspace can carry a pre-fix
        # foundry.toml with no skip list, so patch it rather than trusting its presence.
        _skip = 'skip = ["src/_npm/**", "src/_local/**", "src/_deps/**", "src/lib/**"]\n'
        if not foundry_toml.exists():
            foundry_toml.write_text(
                '[profile.default]\n'
                'src = "src"\n'
                'test = "test"\n'
                'out = "out"\n'
                'libs = ["lib"]\n' + _skip,
                encoding="utf-8",
            )
        elif "skip" not in foundry_toml.read_text(encoding="utf-8"):
            foundry_toml.write_text(
                foundry_toml.read_text(encoding="utf-8").rstrip("\n") + "\n" + _skip,
                encoding="utf-8",
            )
        cached_forge_std = cache_dir / "defihacklabs" / "lib" / "forge-std"
        if not cached_forge_std.is_dir():
            cached_forge_std = REPO_ROOT / "benchmarks" / ".cache" / "defihacklabs" / "lib" / "forge-std"
        ws_forge_std = ws_dir / "lib" / "forge-std"
        if ws_forge_std.is_symlink():
            ws_forge_std.unlink()
        if cached_forge_std.is_dir() and not ws_forge_std.exists():
            (ws_dir / "lib").mkdir(exist_ok=True)
            shutil.copytree(cached_forge_std, ws_forge_std, dirs_exist_ok=True)
    elif foundry_toml.is_file():
        # Non-D arms must never look like a Foundry project to crytic_compile. When the working
        # dir is detected as Foundry, crytic_compile drops the `--solc-remaps` we pass and rewrites
        # it from `foundry.toml`, which (having no [profile.default.remappings]) yields an empty
        # string. `solc_remaps.split(" ")` then produces a single "" argv token, and solc dies with
        # `"" is not found` and writes no JSON — reported as a spurious `compile_failed`.
        # Deleting only when `lib/` is absent left a stale `lib/` (from an older shared-workspace
        # run) keeping the Foundry markers in place, so the remaps were discarded anyway.
        for stale in ("foundry.toml", "cache", "out"):
            p = ws_dir / stale
            if p.is_file():
                p.unlink()
            elif p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
        for remap_bak in ws_dir.glob("remappings.*.bak"):
            remap_bak.unlink()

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
    """Parse structured JSON findings from Claude CLI JSON wrapper (skipping any leading shell banners)."""
    outer_cost = 0.0
    outer_duration = 0.0
    num_turns: Optional[int] = None
    token_usage: Optional[Dict[str, Any]] = None
    inner_text = raw_text.strip()

    # Reverse-scan lines to find the JSON envelope emitted by `claude --output-format json`.
    # A stream-json run also emits progress events that carry a `subtype` (`thinking_tokens`,
    # `task_notification`); a killed run has no result envelope, so a flat "any object with a
    # subtype" match returns a progress event and reports it as the reason the unit died.
    # Tier the scan: a result envelope wins; a bare subtype-bearing progress event is only a
    # last resort, and never a parse_error.
    outer: Optional[Dict[str, Any]] = None
    progress_event: Optional[Dict[str, Any]] = None
    for line in reversed(raw_text.splitlines()):
        st = line.strip()
        if not st.startswith("{"):
            continue
        try:
            cand = json.loads(st)
        except Exception:
            continue
        if not isinstance(cand, dict):
            continue
        if "findings" in cand or cand.get("type") == "result" or "result" in cand:
            outer = cand
            break
        if progress_event is None and "subtype" in cand:
            progress_event = cand

    if outer is None:
        try:
            cand = json.loads(inner_text)
            if isinstance(cand, dict):
                outer = cand
        except Exception:
            outer = None

    if outer is None and progress_event is not None:
        # No result envelope and no parseable payload: the run died mid-stream. Report the
        # watchdog's verdict, not the progress event that happened to be on the wire last.
        return {
            "findings": [],
            "unconfirmed_findings": [],
            "parse_error": "stream_ended_without_result",
        }

    if isinstance(outer, dict):
        if "findings" in outer:
            return outer
        is_cli_envelope = outer.get("type") == "result" or "subtype" in outer
        outer_cost = float(outer.get("total_cost_usd") or outer.get("cost_usd") or 0.0)
        outer_duration = float(outer.get("duration_ms") or 0.0) / 1000.0
        num_turns = outer.get("num_turns")
        subtype = outer.get("subtype")
        usage = outer.get("usage") or {}
        model_usage = outer.get("modelUsage") or {}
        canonical_model = next(iter(model_usage.keys()), None) if isinstance(model_usage, dict) else None
        if isinstance(usage, dict) and (usage or canonical_model):
            token_usage = {
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0),
                "cache_read_input_tokens": int(usage.get("cache_read_input_tokens") or 0),
                "canonical_model": canonical_model,
            }

        result_field = outer.get("result")
        if is_cli_envelope and (
            bool(outer.get("is_error"))
            or (subtype is not None and subtype != "success")
            or not isinstance(result_field, str)
            or not result_field.strip()
        ):
            return {
                "findings": [],
                "unconfirmed_findings": [],
                "parse_error": f"cli_{subtype or 'error'}",
                "error_subtype": subtype,
                "num_turns": num_turns,
                "cost_usd": outer_cost,
                "duration_sec": outer_duration,
                "token_usage": token_usage,
            }
        if isinstance(result_field, str):
            inner_text = result_field.strip()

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
            if num_turns is not None:
                parsed["num_turns"] = num_turns
            if token_usage is not None:
                parsed["token_usage"] = token_usage
            return parsed
    except Exception:
        pass

    return {
        "findings": [],
        "unconfirmed_findings": [],
        "parse_error": "Could not extract JSON from runner output",
        "num_turns": num_turns,
        "cost_usd": outer_cost,
        "duration_sec": outer_duration,
        "token_usage": token_usage,
    }


def _find_sol_files(src_dir: Path) -> List[Path]:
    return sorted(p for p in src_dir.rglob("*.sol") if p.is_file())


_IMPORT_RE = re.compile(r'import\s+(?:[^;]*?\s+from\s+)?["\']([^"\']+)["\']')


def _tree_has_imports(target_dir: Path) -> bool:
    for sol in _find_sol_files(target_dir):
        try:
            if "import" in sol.read_text(encoding="utf-8", errors="replace"):
                return True
        except OSError:
            continue
    return False


def _merged_flat_sources(unit: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Rebuild each flattened Etherscan blob as one compilable file, in its original order.

    Some verified contracts are published as a single flattened listing: every contract in one
    file, in dependency order, with `import` lines stripped. Unpacking splits that listing on its
    `// File:` markers, which loses the order (files are written sorted), and no individual file
    then compiles because its bases live elsewhere. Concatenating them back in marker order
    restores the listing the submitter actually verified. Each closure is kept separate: closures
    from different addresses redeclare the same symbols, so a single combined file does not compile.
    """
    raw_dir = REPO_ROOT / "benchmarks" / ".cache" / "etherscan_raw"
    chain = str(unit.get("chain") or "eth").lower()
    out: List[Tuple[str, str]] = []
    for idx, c in enumerate(unit.get("closure_addresses") or []):
        raw = raw_dir / f"{chain}_{str(c.get('address') or '').lower()}.txt"
        if not raw.is_file():
            continue
        split = split_concatenated_blob(raw.read_text(encoding="utf-8", errors="replace"))
        if not split:
            continue
        out.append((f"c{idx}", "\n".join(split.values())))
    return out


def _import_closure_roots(target_dir: Path) -> List[Path]:
    """Pick the files Slither must be pointed at individually.

    crytic_compile's raw-solc platform accepts only a `.sol` file — given a directory it
    reports `0 contracts` and Slither writes `{"success": true, "results": {}}`, which is
    indistinguishable from a clean scan. For an unpacked Etherscan tree there is no
    `foundry.toml` to route through, so the entry points have to be chosen here: a root is a
    file inside `target_dir` that no sibling imports. Interface/library-only files are skipped
    as entry points because they contain nothing to analyze on their own.
    """
    sols = _find_sol_files(target_dir)
    if not sols:
        return []
    sol_set = {p.resolve() for p in sols}
    imported: Set[Path] = set()
    for sol in sols:
        try:
            text = sol.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _IMPORT_RE.finditer(text):
            imp = m.group(1).strip()
            if not imp.startswith("."):
                continue
            cand = (sol.parent / imp).resolve()
            if cand in sol_set:
                imported.add(cand)
    roots = [p for p in sols if p.resolve() not in imported]
    if not roots:
        # Every file imports another (a cycle): fall back to the most interesting file.
        roots = sorted(sols, key=_solidity_interest_score, reverse=True)[:1]
    # A root that declares only interfaces or a library has no runtime logic of its own. Test the
    # full relative path, not the basename: auxiliary markers live in directories (`@openzeppelin/`).
    analysed = [
        p for p in roots
        if not _is_auxiliary_sol_path(p.relative_to(target_dir).as_posix())
        and _solidity_interest_score(p) > -6
    ]
    return sorted(analysed or roots, key=_solidity_interest_score, reverse=True)


def _derive_vendored_remappings(src_dir: Path, target_dir: Path, ws_dir: Path) -> List[str]:
    """Build solc remappings for dependency trees vendored under the workspace.

    Etherscan Standard JSON only carries `settings.remappings` when the submitter declared
    them; many verified contracts vendor node_modules and rely on the build tool's implicit
    lookup instead. Slither then analyzes zero contracts and still writes a `success: true`
    document with an empty `results`, so an unremapped unit reads as a clean scan rather than
    an unrun one. Derive mappings from the imports actually present: for each non-relative
    import, find the longest leading path that exists as a vendored directory and map it.
    """
    imports: Set[str] = set()
    for base in (target_dir, src_dir):
        if not base.is_dir():
            continue
        for sol in _find_sol_files(base):
            try:
                text = sol.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for m in _IMPORT_RE.finditer(text):
                imp = m.group(1).strip()
                if imp and not imp.startswith(".") and not imp.startswith("/"):
                    imports.add(imp)
    if not imports:
        return []

    # Index every directory under the workspace so a prefix can be matched to where it landed.
    ws_dirs = [p for p in src_dir.rglob("*") if p.is_dir()]

    mapping: Dict[str, str] = {}
    for imp in sorted(imports):
        segs = imp.split("/")
        # Longest prefix first so a versioned scope (@openzeppelin/contracts@5.0.2) wins over
        # its shorter parent, which may not exist as a directory at all.
        for k in range(len(segs) - 1, 0, -1):
            prefix = "/".join(segs[:k])
            want = segs[:k]
            hit = next(
                (d for d in ws_dirs if d.parts[-k:] == tuple(want)),
                None,
            )
            if hit:
                rel = hit.relative_to(ws_dir).as_posix()
                mapping.setdefault(prefix, rel)
                break
    return [f"{prefix}/={rel}/" for prefix, rel in sorted(mapping.items())]


def _project_root_for(target: Path, src_dir: Path) -> Optional[Path]:
    """Return the Foundry project root a source belongs to, or None if it lives outside src/.

    Standard JSON remappings are written relative to the submitter's project root. Etherscan
    unpacking drops each verified closure under `src/cN/`, and that `cN` directory *is* the
    project root (it holds `src/`, `lib/`, and the vendored deps). A single-closure unit may
    unpack straight into `src/` with no `cN` wrapper, making `src/` the root. Running slither
    with the closure dir as cwd lets the declared remappings resolve verbatim, instead of
    rewriting every target by hand.
    """
    try:
        rel = target.resolve().relative_to(src_dir.resolve())
    except ValueError:
        return None
    top = rel.parts[0]
    if top.startswith("c") and top[1:].isdigit() and (src_dir / top).is_dir():
        return src_dir / top
    return src_dir


def _installed_solc_version(raw_compiler: str) -> Optional[str]:
    m = re.search(r"(\d+\.\d+\.\d+)", str(raw_compiler or ""))
    if not m:
        return None
    ver = m.group(1)
    art = Path.home() / ".solc-select" / "artifacts" / f"solc-{ver}"
    return ver if art.exists() else None


_PRAGMA_RE = re.compile(r"^\s*pragma\s+solidity\s+([^;]+);", re.MULTILINE)


def _read_pragma(sol_path: Path) -> Optional[str]:
    """Return the first *effective* solidity pragma in `sol_path`, or None.

    Etherscan-flattened listings often carry every original header, and some of those headers
    are commented out (`// pragma solidity ^0.8.0;`) in the published blob. A substring scan
    finds the commented ones first, so a 0.8.18 file reads as `^0.8.0` and the wrong solc is
    chosen. Read the whole file and skip comment lines; do not truncate, since the real pragma
    can sit past 4 KB in a merged listing (rnspay: L755).
    """
    try:
        text = sol_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("//") or stripped.startswith("*") or stripped.startswith("/*"):
            continue
        m = _PRAGMA_RE.match(line)
        if m:
            return m.group(1)
    return None


def _solc_for_source(path: Path, prefer: Optional[str] = None) -> Optional[str]:
    """Return an installed solc that satisfies `path`'s pragma, if one is available.

    A closure can mix compilers (an unpacked uniswap fork often ships 0.6.x libraries next to
    0.8.x token code). Slither's raw-solc platform has no version auto-select, so it compiles
    with whatever `solc` is on PATH and fails on any mismatch. Picking the compiler from the
    file's own pragma is what makes each entry root compilable.

    `prefer` is the compiler the submitter declared. Prefer it over the newest satisfying build:
    a contract verified with 0.8.27 may not compile with 0.8.38 (bebop hits "Stack too deep" on
    0.8.38 but builds clean on its declared 0.8.27). Fall back to newest only when unavailable.
    """
    spec = _read_pragma(path)
    if not spec:
        return None
    installed = sorted(
        (p.name[len("solc-"):] for p in (Path.home() / ".solc-select" / "artifacts").glob("solc-*")),
        key=lambda v: tuple(int(x) for x in v.split(".") if x.isdigit()),
    )
    if prefer and prefer in installed and _version_satisfies(prefer, spec):
        return prefer
    for ver in reversed(installed):
        if _version_satisfies(ver, spec):
            return ver
    return None


def _caret_satisfies(ver: Tuple[int, ...], want: Tuple[int, ...]) -> bool:
    """Semver caret range: `^0.7.0` means >=0.7.0 <0.8.0, not "same major".

    The leading nonzero component is the locked one, so 0.x pins the minor and 0.0.x pins the
    patch. Comparing only `ver[0]` let 0.8.x satisfy a `^0.7.0` pragma, so `_solc_for_source`
    picked 0.8.x for 0.7.x-only sources and solc died with "Source file requires different
    compiler version".
    """
    if ver < want:
        return False
    if want[0] != 0:
        return ver[0] == want[0]
    if want[1] != 0:
        return ver[:2] == want[:2]
    return ver[:3] == want[:3]


def _version_satisfies(version: str, spec: str) -> bool:
    """Evaluate a solc pragma (caret, tilde, range, or exact) against a version."""
    ver = tuple(int(x) for x in version.split(".")[:3])
    spec = spec.strip()
    for clause in (c.strip() for c in spec.split("||")):
        if not clause:
            continue
        ok = True
        # Require every predicate in the clause to hold.
        for op, raw in re.findall(r"(\^|~|>=|<=|>|<|=)?\s*(\d+\.\d+\.\d+)", clause):
            want = tuple(int(x) for x in raw.split("."))
            if op == "^":
                ok &= _caret_satisfies(ver, want)
            elif op == "~":
                ok &= ver >= want and ver[:2] == want[:2]
            elif op == ">=":
                ok &= ver >= want
            elif op == "<=":
                ok &= ver <= want
            elif op == ">":
                ok &= ver > want
            elif op == "<":
                ok &= ver < want
            else:  # "=" or bare exact version
                ok &= ver == want
        if ok:
            return True
    return False


def run_arm_a(unit: Dict[str, Any], ws_dir: Path, timeout_sec: int = 120) -> Dict[str, Any]:
    """Run deterministic Slither + slither_triage.py on unpacked Solidity files."""
    t0 = time.monotonic()
    src_dir = ws_dir / "src"
    sol_files = _find_sol_files(src_dir)
    if not sol_files:
        source_error = unit.get("_source_error")
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": f"skipped_{source_error}" if source_error else "skipped_no_local_source",
            "compile_status": source_error or "no_local_source",
            "root_contract_hit": False,
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    slither_json = ws_dir / "slither_raw.json"
    triage_md = ws_dir / "slither_triage.md"
    cands_json = ws_dir / "slither_candidates.json"
    # Delete prior artifacts before running. Slither writes no JSON at all when compilation
    # throws, so checking only for the file's existence would read a previous run's output and
    # report `status=ok, compile_status=compiled, 0 findings` for a unit that never compiled.
    for stale in (slither_json, triage_md, cands_json, *ws_dir.glob("slither_raw_*.json")):
        if stale.exists():
            stale.unlink()

    # Targets span every verified closure. Etherscan unpacking splits each closure into its own
    # `src/cN/` tree, so restricting to `c0` would analyse only the primary contract and silently
    # drop the related contracts the finding may name. Relative imports stay inside their own
    # `cN/`, so one root set over `src/` covers them all.
    target_dir = src_dir

    # Slither's raw-solc platform compiles only files, never a directory, so the entry points
    # have to be named. Pointing at the tree silently yields 0 contracts and a `success: true`
    # document that reads as a clean scan.
    roots = _import_closure_roots(target_dir)
    if not roots:
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": "no_contracts_analyzed",
            "compile_status": "no_contracts_analyzed",
            "root_contract_hit": False,
            "slither_exit": None,
            "stderr_tail": f"no compilable entry point under {target_dir.name}",
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    # Remapping regimes, distinguished by where they were declared and what their targets are
    # relative to:
    #  - Etherscan declared (`settings.remappings` from Standard JSON) land at `src/remappings.txt`
    #    for closure-wrapped units (out_src_dir.parent = src/) or `ws/remappings.txt` for flat units
    #    (out_src_dir.parent = ws/). Their targets are relative to the submitter's project root,
    #    which is each `src/cN/` (wrapped) or `src/` (flat).
    #  - github_repo declared is written by `_merge_workspace_remappings` to `ws/remappings.txt`,
    #    but its targets are relative to the **workspace root** (`src/_deps/...`), not `src/`.
    #    Running it from `_project_root_for` = `src/` would double the prefix.
    #  - Derived is a last resort when neither declared file exists; its targets are relative to
    #    the workspace root. It must never be written over a declared `ws/remappings.txt`.
    src_kind = (unit.get("source") or {}).get("kind")
    declared: List[str] = []
    declared_cwd: Optional[Path] = None
    for cand in (src_dir / "remappings.txt", ws_dir / "remappings.txt"):
        if cand.is_file():
            declared = [ln.strip() for ln in cand.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if declared:
                # A github_repo unit keeps its remaps at ws/remappings.txt but resolves them from
                # the workspace root; an Etherscan unit resolves them from its project root.
                declared_cwd = ws_dir if src_kind == "github_repo" else None
                break
    derived: List[str] = [] if declared else _derive_vendored_remappings(src_dir, target_dir, ws_dir)
    if derived:
        (ws_dir / "derived_remappings.txt").write_text("\n".join(derived) + "\n", encoding="utf-8")

    env = dict(os.environ)
    closure = unit.get("closure_addresses") or []
    closure_solc = _installed_solc_version(str(closure[0].get("compiler") or "")) if closure else None
    # Each closure was verified with its own compiler; map src/cN/ back to it so a multi-closure
    # unit does not compile every tree with closure 0's version.
    closure_solc_by_idx = {
        f"c{idx}": _installed_solc_version(str(c.get("compiler") or ""))
        for idx, c in enumerate(closure)
    }

    def _prefer_for(path: Path) -> Optional[str]:
        try:
            top = path.resolve().relative_to(src_dir.resolve()).parts[0]
        except (ValueError, IndexError):
            return closure_solc
        return closure_solc_by_idx.get(top, closure_solc)

    # Slither takes exactly one positional target, so each entry root is its own invocation.
    # A closure with no imports at all is an Etherscan flattened listing: its files are fragments
    # of one original file and none compiles alone, so rebuild that closure instead. Decide per
    # closure, not per tree: one unit can mix a flattened listing with a normal import tree
    # (autopool ships a marker-stripped c0 next to an imported-Uniswap c1), and a tree-wide test
    # then never flattens the broken one. One file is enough to need this — a marker-stripped
    # listing has undefined parent contracts with nothing to pull them in from.
    work: List[Tuple[Optional[str], Path]] = []
    flats = dict(_merged_flat_sources(unit))
    flat_keys: List[str] = []
    for idx in range(len(closure)):
        key = f"c{idx}"
        sub = src_dir / key
        if not sub.is_dir() and len(closure) == 1:
            # A single-closure unit may unpack straight into src/ with no src/c0/ wrapper.
            sub = src_dir
        if key in flats and sub.is_dir() and not _tree_has_imports(sub):
            flat_keys.append(key)
    if flat_keys:
        flat_dir = ws_dir / "flat"
        flat_dir.mkdir(exist_ok=True)
        for key in flat_keys:
            flat_path = flat_dir / f"Flattened_{key}.sol"
            flat_path.write_text(flats[key], encoding="utf-8")
            work.append((_solc_for_source(flat_path, _prefer_for(flat_path)) or closure_solc, flat_path))
    flat_dirs = tuple((src_dir / k) if (src_dir / k).is_dir() else src_dir for k in flat_keys)
    remaining_roots = [
        r for r in roots
        if not any(r.resolve().is_relative_to(d.resolve()) for d in flat_dirs)
    ] if flat_dirs else roots
    work.extend([(_solc_for_source(r, _prefer_for(r)) or closure_solc, r) for r in remaining_roots])

    deadline = t0 + timeout_sec
    docs: List[Dict[str, Any]] = []
    group_results: List[Dict[str, Any]] = []
    for idx, (solc_ver, target) in enumerate(work):
        group_json = ws_dir / f"slither_raw_{idx}.json"
        solc_args_used: List[str] = []
        if declared:
            # Declared targets are project-root-relative: run from the closure's own root so
            # `lib/...` resolves where the source tree actually lives. github_repo units instead
            # carry workspace-root-relative targets (`src/_deps/...`), resolved from `ws_dir`.
            if declared_cwd is not None:
                run_cwd = declared_cwd
            else:
                root = _project_root_for(target, src_dir)
                run_cwd = root if root is not None else ws_dir
            instance_remaps = declared
        else:
            # Derived targets are workspace-root-relative: run from the workspace root.
            run_cwd = ws_dir
            instance_remaps = derived
        try:
            run_target = target.resolve().relative_to(run_cwd.resolve())
        except ValueError:
            run_target = target
        cmd = ["slither", "--json", str(group_json), str(run_target)]
        if instance_remaps:
            cmd.extend(["--solc-remaps", " ".join(instance_remaps)])
        group_env = dict(env)
        if solc_ver:
            group_env["SOLC_VERSION"] = solc_ver
        remaining = max(10.0, deadline - time.monotonic())
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(run_cwd),
                env=group_env,
                capture_output=True,
                text=True,
                timeout=remaining,
            )
            # Some trees only compile under the IR pipeline, not the legacy codegen: "Stack too
            # deep" (fn-arg limit) and "Copying of type struct ... to storage is not supported
            # in legacy" (struct memory->storage copy) are both real source properties, not
            # broken trees — upstream builds them with viaIR. Retry once with the flag rather
            # than scoring the unit as unanalyzable; record the extra args for auditability.
            err = proc.stderr or ""
            if "Stack too deep" in err or "is not supported in legacy" in err:
                ir_cmd = [*cmd, "--solc-args=--via-ir --optimize"]
                remaining = max(10.0, deadline - time.monotonic())
                proc = subprocess.run(
                    ir_cmd,
                    cwd=str(run_cwd),
                    env=group_env,
                    capture_output=True,
                    text=True,
                    timeout=remaining,
                )
                solc_args_used = ["--via-ir", "--optimize"]
        except FileNotFoundError:
            return {
                "unit_id": unit["unit_id"],
                "arm": "A",
                "status": "tool_missing",
                "compile_status": "slither_not_found",
                "root_contract_hit": False,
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
                "root_contract_hit": False,
                "stderr_tail": _sanitize_paths(f"solc {solc_ver}: {target.name}"),
                "findings": [],
                "unconfirmed_findings": [],
                "cost_usd": 0.0,
                "duration_sec": round(time.monotonic() - t0, 3),
            }

        # Slither's exit code is not a compile signal: it exits 255 when compilation succeeds
        # and detectors fire, and 1 (with no JSON written) when compilation fails. Presence of
        # a parseable JSON document is the only reliable success test.
        doc: Optional[Dict[str, Any]] = None
        if group_json.is_file() and group_json.stat().st_size > 0:
            try:
                loaded = json.loads(group_json.read_text(encoding="utf-8"))
                doc = loaded if isinstance(loaded, dict) else None
            except Exception:
                doc = None
        group_results.append(
            {
                "solc": solc_ver,
                "target": str(target.relative_to(ws_dir)),
                "exit": proc.returncode,
                "doc": doc is not None,
                "detectors": len(((doc or {}).get("results") or {}).get("detectors") or []),
                "solc_args": solc_args_used,
            },
        )
        if doc is not None:
            docs.append(doc)
        # The detectors are parsed out into `doc`; the raw multi-MB document is never re-read.
        # Left on disk, one file per (unit, source) call grew the cache to 13 GB across a sweep.
        try:
            group_json.unlink()
        except FileNotFoundError:
            pass

    if not docs:
        last = group_results[-1] if group_results else {}
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": "compile_failed",
            "compile_status": "compile_failed",
            "root_contract_hit": False,
            "slither_exit": last.get("exit"),
            "slither_groups": group_results,
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    # A `success: true` document whose `results` holds no `detectors` list means Slither
    # parsed nothing — usually an unresolved import. Slither still exits 0 and prints
    # "No contract was analyzed", so without this check the unit would score as a clean scan.
    docs_with_detectors = [d for d in docs if "detectors" in (d.get("results") or {})]
    if not docs_with_detectors:
        last = group_results[-1] if group_results else {}
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": "no_contracts_analyzed",
            "compile_status": "no_contracts_analyzed",
            "root_contract_hit": False,
            "slither_exit": last.get("exit"),
            "slither_groups": group_results,
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    # Merge every group's detectors into the single document the triage step reads.
    merged_detectors: List[Any] = []
    for d in docs_with_detectors:
        merged_detectors.extend((d.get("results") or {}).get("detectors") or [])
    slither_doc = {"success": True, "results": {"detectors": merged_detectors}}
    slither_json.write_text(json.dumps(slither_doc), encoding="utf-8")

    try:
        subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "slither_triage.py"),
                "--input",
                str(slither_json),
                "--source-dir",
                str(target_dir),
                "--output",
                str(triage_md),
                "--candidates-json",
                str(cands_json),
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired:
        # A merged document large enough to overrun triage must not abort the sweep. Score the
        # unit as a triage failure — it compiled and fired detectors, but the candidates list
        # is missing — so it reads distinctly from a genuine clean scan rather than false-cleaning.
        for scratch in (slither_json, triage_md, cands_json):
            try:
                scratch.unlink()
            except FileNotFoundError:
                pass
        return {
            "unit_id": unit["unit_id"],
            "arm": "A",
            "status": "triage_timeout",
            "compile_status": "compiled",
            "root_contract_hit": False,
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": round(time.monotonic() - t0, 3),
        }

    findings: List[Dict[str, Any]] = []
    primary_name = str(closure[0].get("name") or "").lower() if closure else ""
    root_contract_hit = False
    if cands_json.is_file():
        cands = json.loads(cands_json.read_text(encoding="utf-8"))
        for c in cands:
            file_str = str(c.get("file") or "")
            files_list = c.get("files") or ([file_str] if file_str else [])
            lines_list = c.get("lines") or []
            desc = str(c.get("description") or "")
            blob = " ".join([*files_list, desc]).lower()
            if primary_name and len(primary_name) >= 3 and primary_name in blob:
                root_contract_hit = True
            elif len(closure) == 1 and str(c.get("impact") or "").lower() in ("high", "medium"):
                root_contract_hit = True
            findings.append(
                {
                    "contract": file_str or ",".join(files_list) or primary_name,
                    "function": "",
                    "severity": str(c.get("impact") or "Medium"),
                    "mechanism_class": str(c.get("check") or "slither_detector"),
                    "proof_class": None,
                    "gate_confirmed": False,
                    "title": str(c.get("check") or ""),
                    "evidence": _sanitize_paths(f"{file_str}:{lines_list[:4]} — {desc[:240]}"),
                }
            )

    # The merged raw doc, its triage markdown, and the candidates JSON are read exactly once
    # above and never again. Kept on disk they cost up to 1.4 GB per unit (blackhole,
    # liquid-ron-mitigation), the same dead-after-parse growth the per-root files caused.
    for scratch in (slither_json, triage_md, cands_json):
        try:
            scratch.unlink()
        except FileNotFoundError:
            pass

    return {
        "unit_id": unit["unit_id"],
        "arm": "A",
        "status": "ok",
        "compile_status": "compiled",
        "root_contract_hit": root_contract_hit,
        "findings": findings,
        "unconfirmed_findings": [],
        "cost_usd": 0.0,
        "duration_sec": round(time.monotonic() - t0, 3),
    }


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


DEFAULT_MAX_TURNS: Dict[str, int] = {
    "B": 40,
    "C": 40,
    # Arm D runs a read -> write PoC -> `forge test` -> fix loop on top of Arm C's analysis, so it
    # needs roughly double C's turns. At 50 it died `error_max_turns` on a 5-closure target that
    # Arm C finishes in 18 turns.
    "D": 90,
}

# A retry fires into the same proxy that just failed, so a retry with no pause burns all its
# attempts inside one outage. Pausing lets a blip clear; it costs nothing when the failure was a
# one-off stall.
RETRY_BACKOFF_SEC = 30.0

# Consecutive transport failures at which the harness stops rather than writing a block of dead
# finals. A ~4-minute outage on 2026-12-02 wrote 17 `cli_success` units back to back, each after
# the retries had already burned into the same outage; a breaker converts that cost into a stop
# that `--resume` picks up cleanly.
TRANSPORT_BREAKER_LIMIT = 5


def build_claude_command(
    prompt: str,
    ws_dir: Path,
    *,
    arm: str = "B",
    provider_flag: Optional[str] = None,
    no_profile: bool = True,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    max_turns: Optional[int] = None,
) -> List[str]:
    """Build host CC-Switch claude CLI command with strict MCP & setting-sources isolation."""
    turns = max_turns if max_turns is not None else DEFAULT_MAX_TURNS.get(arm, 12)
    setting_sources = "" if arm == "B" else "project"
    allowed_tools = (
        ["Read", "Glob", "Grep", "Bash", "Write", "Edit"]
        if arm == "D"
        else ["Read", "Glob", "Grep"]
    )
    claude_tail: List[str] = [
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--setting-sources",
        setting_sources,
        "--allowedTools",
        *allowed_tools,
        "--max-turns",
        str(turns),
    ]
    if arm == "D":
        claude_tail.extend(["--permission-mode", "bypassPermissions"])
    if model:
        claude_tail.extend(["--model", model])
    if effort:
        claude_tail.extend(["--effort", effort])
    claude_tail.extend(["-p", prompt, "--output-format", "stream-json", "--verbose"])

    cmd = ["claude"]
    if provider_flag:
        norm_flag = provider_flag if provider_flag.startswith("-") else f"-{provider_flag}"
        cmd.append(norm_flag)  # Must be $1 for claude-switch.sh
    if no_profile:
        cmd.append("--no-profile")
    cmd.extend(claude_tail)
    return cmd


_PRICE_PER_MTOK = {
    "opus": (15.0, 75.0),
    "sonnet": (3.0, 15.0),
    "haiku": (1.0, 5.0),
    "fable": (3.0, 15.0),
    # Specific ids must precede any shorter key that is their substring: the lookup takes the
    # first match, so a bare "glm-5" entry would shadow "glm-5.3-flash" if it came first.
    "glm-5.3-flash": (0.15, 0.50),
    "mimo-v2.6-flash": (0.14, 0.28),
    "deepseek": (0.28, 0.42),
}
_DEFAULT_PRICE = (3.0, 15.0)
_CACHE_READ_DISCOUNT = 0.1
_CACHE_WRITE_MULTIPLIER = 1.25


def estimate_cost_usd(
    model: Optional[str],
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> float:
    """Estimate spend from streamed usage so aborted units still report a real cost.

    Cache reads dominate a long agentic run, so omitting them undercounts badly. Cache reads
    are billed at a fraction of the input rate and cache writes at a premium, per Anthropic
    pricing; those factors are applied to whichever rate table the served model maps to.
    """
    key = (model or "").lower()
    rates = _DEFAULT_PRICE
    for name, price in _PRICE_PER_MTOK.items():
        if name in key:
            rates = price
            break
    billable_in = (
        input_tokens
        + cache_read_tokens * _CACHE_READ_DISCOUNT
        + cache_creation_tokens * _CACHE_WRITE_MULTIPLIER
    )
    return round((billable_in / 1_000_000.0) * rates[0] + (output_tokens / 1_000_000.0) * rates[1], 6)


def _route_capability(model: Optional[str], provider_flag: Optional[str], effort: Optional[str]) -> Dict[str, Any]:
    """Declare the requested route and what it can/cannot report, before any unit runs.

    Per-unit `route` facts (see `_route_facts`) supersede this when the run finishes; this block
    exists so a dead or aborted run still documents which backend was asked for and which of
    effort/cost reporting was expected to work.
    """
    return {
        "declared_model": model or "default",
        "declared_provider_flag": provider_flag,
        "declared_effort": effort,
        "anthropic_base_url": os.environ.get("ANTHROPIC_BASE_URL"),
        "auth_token_source": ("PROXY_MANAGED" if os.environ.get("ANTHROPIC_AUTH_TOKEN") == "PROXY_MANAGED" else
                              ("api_key" if os.environ.get("ANTHROPIC_API_KEY") else None)),
        "effort_honored": "unverified",
        "cost_basis": "estimated_from_list_prices",
        "pricing_table_usd_per_mtok": {k: list(v) for k, v in _PRICE_PER_MTOK.items()},
        "note": (
            "Behind a proxy the declared alias is not the served model. Check predictions/*.json "
            "`route.served_model` and `route.per_turn_effort_active`; when effort is inactive the "
            "effort level is inert, and when the served model is not Anthropic the cost is an "
            "estimate from the pricing table, not the billed amount."
        ),
    }


_CC_SWITCH_DB = os.environ.get("CC_SWITCH_DB", str(Path.home() / ".cc-switch" / "cc-switch.db"))


def _served_model_from_proxy_log(session_id: Optional[str]) -> Optional[str]:
    """Read the backend cc-switch actually routed to, from its own request log.

    The CLI envelope cannot answer this: cc-switch rewrites both `message.model` on every
    assistant event and the `modelUsage` key to the *requested* alias, so a deepseek-served unit
    reports `claude-sonnet-4-6`. The proxy's `proxy_request_logs` table stores the two separately
    (`request_model` vs `model`), which makes it the only ground truth available locally.
    """
    if not session_id or not os.path.exists(_CC_SWITCH_DB):
        return None
    try:
        con = sqlite3.connect(f"file:{_CC_SWITCH_DB}?mode=ro", uri=True, timeout=5)
        try:
            rows = con.execute(
                "SELECT model, COUNT(*) AS n FROM proxy_request_logs "
                "WHERE session_id = ? GROUP BY model ORDER BY n DESC",
                (session_id,),
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    return rows[0][0]


def _route_facts(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Record which backend actually served the unit and whether effort/cost reporting is trustworthy.

    Behind a proxy the requested alias is not the served model: `--model sonnet` can land on a
    deepseek route that ignores `--effort` and reports list-price cost for a non-Anthropic model.
    The envelope only ever names the alias, so `served_model` is resolved from the proxy log and
    the envelope's own value is kept under `reported_model` for comparison.
    """
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    reported_model = next(
        (
            e.get("message", {}).get("model")
            for e in reversed(events)
            if e.get("type") == "assistant" and e.get("message", {}).get("model")
        ),
        None,
    )
    session_id = result.get("session_id") or next(
        (e.get("session_id") for e in events if e.get("type") == "system"), None
    )
    served = _served_model_from_proxy_log(session_id)
    model_usage = result.get("modelUsage") or {}
    entry = next(iter(model_usage.values()), {}) if isinstance(model_usage, dict) else {}
    return {
        "served_model": served or reported_model,
        "served_model_source": "proxy_request_log" if served else "cli_envelope",
        "reported_model": reported_model,
        "canonical_model": entry.get("canonicalModel"),
        "served_by_anthropic": result.get("served_by_anthropic"),
        "cost_basis": entry.get("costBasis"),
        "per_turn_effort_active": result.get("per_turn_effort_active"),
        "session_id": session_id,
    }


def _iter_stream_events(
    proc: subprocess.Popen,
    idle_timeout: float,
    hard_timeout: float,
    debug_log: Optional[List[Dict[str, Any]]] = None,
) -> tuple:
    """Read stream-json events from a live process, enforcing idle and hard ceilings.

    A reader thread feeds a queue so the watchdog can fire even when the child emits nothing.
    Assistant events report *cumulative* session usage, not a per-turn delta, so the fields are
    merged with `max` rather than summed: summing turns squares the count and inflates a killed
    unit's cost ceiling by orders of magnitude.

    When `debug_log` is a list, every line read from the child is appended to it as
    `{"t": seconds_since_start, "raw": <line>}` — blanks and unparseable lines included. That
    record is what shows whether the idle watchdog is being defeated by heartbeat lines.
    """
    events: List[Dict[str, Any]] = []
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    start = time.monotonic()
    last_event = start
    exit_reason = "eof"
    q: "queue.Queue[Optional[str]]" = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                q.put(line)
        except Exception:
            pass
        finally:
            q.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    while True:
        now = time.monotonic()
        remaining = min(hard_timeout - (now - start), idle_timeout - (now - last_event))
        if remaining <= 0:
            exit_reason = "hard_timeout" if now - start >= hard_timeout else "idle_timeout"
            proc.kill()
            break
        try:
            line = q.get(timeout=min(remaining, 1.0))
        except queue.Empty:
            continue
        if line is None:
            break
        last_event = time.monotonic()
        if debug_log is not None:
            debug_log.append({"t": round(last_event - start, 3), "raw": line.rstrip("\n")})
        st = line.strip()
        if not st:
            continue
        try:
            ev = json.loads(st)
        except Exception:
            continue
        if not isinstance(ev, dict):
            continue
        events.append(ev)
        if ev.get("type") == "assistant":
            msg_usage = (ev.get("message") or {}).get("usage") or ev.get("usage") or {}
            if isinstance(msg_usage, dict):
                for key in usage:
                    usage[key] = max(usage[key], int(msg_usage.get(key) or 0))
        if ev.get("type") == "result":
            exit_reason = "result"
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return events, usage, exit_reason


def run_llm_arm(
    unit: Dict[str, Any],
    ws_dir: Path,
    *,
    arm: str,
    runner: str,
    model: Optional[str],
    provider_flag: Optional[str] = None,
    no_profile: bool = True,
    effort: Optional[str] = None,
    max_turns: Optional[int] = None,
    dry_run: bool = False,
    timeout_sec: int = 180,
    idle_timeout_sec: int = 120,
    debug_events_path: Optional[Path] = None,
) -> Dict[str, Any]:
    prompt = ARM_PROMPTS[arm]
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]
    if dry_run:
        return {
            "unit_id": unit["unit_id"],
            "arm": arm,
            "status": "dry_run",
            "runner": runner,
            "provider_flag": provider_flag,
            "no_profile": no_profile,
            "model": model or "default",
            "effort": effort,
            "prompt_sha256": prompt_hash,
            "workspace": str(ws_dir.relative_to(REPO_ROOT)),
            "findings": [],
            "unconfirmed_findings": [],
            "cost_usd": 0.0,
            "duration_sec": 0.0,
        }

    cmd = build_claude_command(
        prompt,
        ws_dir,
        arm=arm,
        provider_flag=provider_flag,
        no_profile=no_profile,
        model=model,
        effort=effort,
        max_turns=max_turns,
    )
    t0 = time.monotonic()
    # Arm D's fork PoC needs a reachable archive endpoint. Give it every chain we can reach so
    # the agent never invents one; the workspace CLAUDE.md names the block, this names the URL.
    child_env = _arm_d_child_env() if arm == "D" else None
    proc = subprocess.Popen(
        cmd,
        cwd=str(ws_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=child_env,
    )
    debug_lines: Optional[List[Dict[str, Any]]] = [] if debug_events_path else None
    events, stream_usage, exit_reason = _iter_stream_events(
        proc, idle_timeout_sec, timeout_sec, debug_log=debug_lines
    )
    if debug_events_path and debug_lines is not None:
        try:
            # With a pinned-fork run the agent's environment holds a live RPC key, and tool
            # output echoes it. Redact before persisting, since .events.jsonl is not gitignored.
            debug_events_path.write_text(
                _sanitize_paths("\n".join(json.dumps(e) for e in debug_lines)) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass
    route = _route_facts(events)
    dur = round(time.monotonic() - t0, 3)
    stderr_text = ""
    if proc.stderr is not None:
        try:
            stderr_text = proc.stderr.read() or ""
        except Exception:
            stderr_text = ""
        finally:
            proc.stderr.close()

    raw_out = "\n".join(json.dumps(e) for e in events)
    parsed = extract_json_from_llm_output(raw_out)
    price_model = route.get("served_model") or model
    stream_estimate = estimate_cost_usd(
        price_model,
        stream_usage["input_tokens"],
        stream_usage["output_tokens"],
        stream_usage["cache_read_input_tokens"],
        stream_usage["cache_creation_input_tokens"],
    )
    token_usage = {
        "input_tokens": stream_usage["input_tokens"],
        "output_tokens": stream_usage["output_tokens"],
        "cache_read_input_tokens": stream_usage["cache_read_input_tokens"],
        "cache_creation_input_tokens": stream_usage["cache_creation_input_tokens"],
        "canonical_model": route.get("served_model") or model,
        "cost_estimated": True,
        "estimated_at_served_rates_usd": stream_estimate,
    }

    timed_out = exit_reason in ("idle_timeout", "hard_timeout")
    if timed_out:
        status = "timeout"
    elif ("parse_error" in parsed or not (parsed.get("findings") or [])) and detect_refusal(
        raw_out + "\n" + stderr_text
    ):
        status = "refused"
    elif proc.returncode in (0, None) and "parse_error" not in parsed:
        status = "ok"
    else:
        status = "runner_error"
    raw_err = parsed.get("parse_error")
    reported_cost = float(parsed.get("cost_usd") or 0.0)
    billed = route.get("served_by_anthropic") is True
    # The result envelope is the authoritative usage; the stream sum double-counts context
    # because each assistant turn reports cumulative session usage, not that turn's delta.
    authoritative = parsed.get("token_usage") or {}
    usage_for_cost = {
        "input_tokens": authoritative.get("input_tokens") or stream_usage["input_tokens"],
        "output_tokens": authoritative.get("output_tokens") or stream_usage["output_tokens"],
        "cache_read_input_tokens": (authoritative.get("cache_read_input_tokens")
                                    if "cache_read_input_tokens" in authoritative
                                    else stream_usage["cache_read_input_tokens"]),
        "cache_creation_input_tokens": (authoritative.get("cache_creation_input_tokens")
                                        if "cache_creation_input_tokens" in authoritative
                                        else stream_usage["cache_creation_input_tokens"]),
    }
    cost_from_usage = estimate_cost_usd(
        route.get("served_model") or model,
        usage_for_cost["input_tokens"],
        usage_for_cost["output_tokens"],
        usage_for_cost["cache_read_input_tokens"],
        usage_for_cost["cache_creation_input_tokens"],
    )
    blind_reverse = _load_blind_reverse(ws_dir)
    findings_final = _sanitize_findings(parsed.get("findings") or [])
    unconfirmed_final = _sanitize_findings(parsed.get("unconfirmed_findings") or [])
    if blind_reverse:
        findings_final = unblind_finding(findings_final, blind_reverse)
        unconfirmed_final = unblind_finding(unconfirmed_final, blind_reverse)
    return {
        "unit_id": unit["unit_id"],
        "arm": arm,
        "status": status,
        "runner": runner,
        "provider_flag": provider_flag,
        "no_profile": no_profile,
        "model": model or "default",
        "prompt_sha256": prompt_hash,
        "findings": findings_final,
        "unconfirmed_findings": unconfirmed_final,
        "cost_usd": (reported_cost if reported_cost > 0 else cost_from_usage) if billed else cost_from_usage,
        "cost_reported_usd": reported_cost or None,
        "cost_basis": "billed" if billed else "estimated_at_served_model_rates",
        "cost_usage_source": "result_envelope" if parsed.get("token_usage") else "stream_sum",
        "duration_sec": float(parsed.get("duration_sec") or dur),
        "num_turns": parsed.get("num_turns"),
        "input_tokens": usage_for_cost["input_tokens"],
        "output_tokens": usage_for_cost["output_tokens"],
        "cache_read_input_tokens": usage_for_cost["cache_read_input_tokens"],
        "cache_creation_input_tokens": usage_for_cost["cache_creation_input_tokens"],
        # The watchdog's verdict is authoritative on a kill: a killed stream never delivers a
        # result envelope, so any subtype in `parsed` came from a progress event and must not
        # outrank the reason the process was stopped.
        "error_subtype": exit_reason if timed_out else parsed.get("error_subtype"),
        "token_usage": {**token_usage, **usage_for_cost},
        "route": route,
        "parse_error": _sanitize_paths(str(raw_err)) if raw_err else None,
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


def _is_transport_empty(res: Dict[str, Any]) -> bool:
    """A `cli_success` runner_error is a failed transport call, not a scan: the CLI wrapped a proxy
    error body as a `success` result envelope with no findings and no parseable payload. Across
    every committed run no `ok` unit carries `cli_success`, so the signature never means a model
    produced a verdict. Token counts are not part of the test — an outage that drops the result
    after the model has already spent tokens (spiralhookv2: 61k in / 81k out) is still an outage."""
    return res.get("status") == "runner_error" and res.get("parse_error") == "cli_success"


def _is_stream_death(res: Dict[str, Any]) -> bool:
    """A killed stream (`stream_ended_without_result`) died mid generation: the CLI emitted
    progress events but no result envelope. It is not a model verdict, and the same unit recovers
    on a fresh attempt. A `cli_error_max_turns` runner_error is excluded — that one is
    deterministic at a fixed turn cap and would only burn budget."""
    return res.get("status") == "runner_error" and res.get("parse_error") == "stream_ended_without_result"


def _should_retry(res: Dict[str, Any], attempt: int, retries: int) -> bool:
    """Retry a `timeout` or a transport failure (empty envelope / killed stream): each recovers on
    a fresh attempt, while a turn cap or compile failure would deterministically repeat and only
    burn budget."""
    if attempt >= retries:
        return False
    return res.get("status") == "timeout" or _is_transport_empty(res) or _is_stream_death(res)


def _next_transport_streak(streak: int, res: Dict[str, Any]) -> int:
    """Track how many units in a row died on transport. Any unit that reached the model, even one
    that ends `runner_error` on a turn cap, resets the count: the proxy is alive, the units are
    individually hard."""
    return streak + 1 if _is_transport_empty(res) else 0


class _ProgressLogger:
    """Emit only new/important evaluation activity unless verbose=True.

    Suppresses consecutive identical non-`ok` error signatures (printing only the
    first occurrence immediately plus a single collapsed summary when the streak
    ends) and folds routine zero-finding completions into periodic milestones
    while highlighting LLM findings, status transitions, and run boundaries.
    """

    def __init__(self, arm: str, *, verbose: bool = False, milestone_every: Optional[int] = None) -> None:
        self.arm = arm
        self.verbose = verbose
        self.milestone_every = milestone_every if milestone_every is not None else (50 if arm == "A" else 10)
        self.last_status: Optional[str] = None
        self.streak_sig: Optional[Tuple[str, Optional[str], Optional[str]]] = None
        self.streak_count: int = 0
        self.streak_last_unit: str = ""
        self.ok_count: int = 0
        self.findings_units: int = 0
        self.error_count: int = 0
        self.cum_cost: float = 0.0

    def format_start(self, run_id: str, pending: int, total: int) -> str:
        resumed = max(0, total - pending)
        mode = "verbose" if self.verbose else f"activity-only, milestone={self.milestone_every}"
        return f"[arm {self.arm}] start run_id={run_id} pending={pending}/{total} (resumed={resumed}, log={mode})"

    @staticmethod
    def _finding_tag(findings: List[Dict[str, Any]]) -> str:
        if not findings:
            return ""
        top = findings[0]
        sev = str(top.get("severity") or "?")
        contract = str(top.get("contract") or "?")[:28]
        title = str(top.get("title") or "")[:40]
        return f" top={sev}:{contract} ({title})" if title else f" top={sev}:{contract}"

    @staticmethod
    def _error_tag(sig: Tuple[str, Optional[str], Optional[str]]) -> str:
        st, sub, perr = sig
        detail = perr or sub
        return f"{st}({detail})" if detail else st

    def _flush_streak_lines(self) -> List[str]:
        lines: List[str] = []
        if self.streak_sig is not None and self.streak_count > 1:
            repeated = self.streak_count - 1
            lines.append(
                f"[arm {self.arm}] ... collapsed {repeated} repeated "
                f"{self._error_tag(self.streak_sig)} unit(s) (last={self.streak_last_unit})"
            )
        self.streak_sig = None
        self.streak_count = 0
        self.streak_last_unit = ""
        return lines

    def record(self, idx: int, total: int, unit_id: str, res: Dict[str, Any]) -> List[str]:
        status = str(res.get("status") or "unknown")
        findings = res.get("findings") or []
        n_findings = len(findings)
        cost = float(res.get("cost_usd") or 0.0)
        dur = float(res.get("duration_sec") or 0.0)
        turns = res.get("num_turns")

        self.cum_cost += cost
        if status == "ok":
            self.ok_count += 1
        else:
            self.error_count += 1
        if n_findings > 0:
            self.findings_units += 1

        if self.verbose:
            if self.arm == "A":
                return [
                    f"[arm A] {idx}/{total} {unit_id} status={status} "
                    f"findings={n_findings} dur={dur:.1f}s"
                ]
            return [
                f"[arm {self.arm}] {idx}/{total} {unit_id} status={status} "
                f"turns={turns} findings={n_findings} cost=${cost:.4f} dur={dur:.1f}s"
            ]

        lines: List[str] = []
        if status != "ok":
            sig = (status, res.get("error_subtype"), res.get("parse_error"))
            if self.streak_sig == sig:
                self.streak_count += 1
                self.streak_last_unit = unit_id
                self.last_status = status
                return lines
            lines.extend(self._flush_streak_lines())
            self.streak_sig = sig
            self.streak_count = 1
            self.streak_last_unit = unit_id
            lines.append(
                f"[arm {self.arm}] {idx}/{total} {unit_id} status={self._error_tag(sig)} "
                f"turns={turns} cost=${cost:.4f} dur={dur:.1f}s"
            )
            self.last_status = status
            return lines

        lines.extend(self._flush_streak_lines())
        recovered = self.last_status is not None and self.last_status != "ok"
        has_new_finding = n_findings > 0 and self.arm != "A"
        is_milestone = idx == total or (self.milestone_every > 0 and idx % self.milestone_every == 0)
        is_important = has_new_finding or recovered or idx == 1 or is_milestone
        self.last_status = status
        if not is_important:
            return lines

        if has_new_finding or recovered or idx == 1:
            tag = "[RECOVERED] " if recovered else ""
            ftag = self._finding_tag(findings) if self.arm != "A" else ""
            lines.append(
                f"[arm {self.arm}] {tag}{idx}/{total} {unit_id} status=ok "
                f"findings={n_findings} turns={turns} cost=${cost:.4f} dur={dur:.1f}s{ftag}"
            )
        if is_milestone:
            lines.append(
                f"[arm {self.arm}] milestone {idx}/{total} | ok={self.ok_count} "
                f"findings_units={self.findings_units} errors={self.error_count} cost=${self.cum_cost:.4f}"
            )
        return lines

    def flush(self) -> List[str]:
        return self._flush_streak_lines()


def load_fork_pins(pins_path: Path) -> Dict[str, Dict[str, Any]]:
    data = json.loads(pins_path.read_text(encoding="utf-8"))
    return data.get("units") or {}


def apply_fork_pins(units: List[Dict[str, Any]], pins_path: Optional[Path]) -> List[Dict[str, Any]]:
    """Merge negative-unit fork pins into each unit's `fork_block`, in memory only.

    The manifest is the frozen record of the run that produced the predictions. A pin lives
    in a sidecar because setting `fork_block` on the manifest would silently flip `has_fork`
    for a run that predates the pins. Pins are applied here, at selection time, so the
    workspace's `target_manifest.json` is the only place the agent sees one.
    """
    if pins_path is None:
        return units
    if not pins_path.is_file():
        raise SystemExit(f"--fork-pins: no such file: {pins_path}")
    pins = load_fork_pins(pins_path)
    out: List[Dict[str, Any]] = []
    for unit in units:
        pin = pins.get(unit.get("unit_id"))
        if pin and pin.get("block") is not None and unit.get("fork_block") is None:
            merged = dict(unit)
            merged["fork_block"] = pin["block"]
            merged["fork_pin_basis"] = pin.get("pin_basis")
            merged["fork_pin_temporal_match"] = pin.get("temporal_match")
            out.append(merged)
        else:
            out.append(unit)
    return out


def _arm_d_child_env() -> Dict[str, str]:
    """Environment for an Arm D subprocess: OURS plus reachable per-chain archive RPCs."""
    env = dict(os.environ)
    env.update(_alchemy_chain_rpc())
    env.setdefault("BSC_RPC_URL", BSC_ARCHIVE_RPC)
    env.setdefault("FOUNDRY_DISABLE_NIGHTLY_WARNING", "1")
    return env


# Alchemy carries no BSC, so Arm D needs its own endpoint. zan looks attractive (no UA needed,
# serves eth_getCode/eth_getStorageAt at depth) but blocks eth_call outright for anonymous
# callers: {"code":-32012,"message":"Method \"eth_call\" is not available for unregistered
# accounts"}. forge issues eth_call on every fork read, so a zan default strands the agent --
# that is what killed the first two bitway runs. blastapi serves eth_call and forks cleanly at
# block 85996875 in ~1.5s; its 403-on-bare-UA is avoidable because cast_reth/forge send a UA.
BSC_ARCHIVE_RPC = "https://bsc-mainnet.public.blastapi.io"


def _alchemy_chain_rpc() -> Dict[str, str]:
    """Derive per-chain archive RPC URLs from the Alchemy key in `RPC_URL`.

    Arm D needs a reachable archive endpoint to `createSelectFork` against. Without one the
    agent invents endpoints (observed: `--fork-url bsc`, `https://eth.drpc.org`). Only the
    key is derived; the value never reaches stdout or a persisted artifact.
    """
    try:
        sys.path.insert(0, str(REPO_ROOT / "scripts" / "intel"))
        from env_loader import parse_dotenv_file  # type: ignore

        values = parse_dotenv_file(REPO_ROOT / ".env")
    except Exception:
        return {}
    base = values.get("RPC_URL") or os.environ.get("RPC_URL") or ""
    m = re.match(r"https?://[^/]*(?:alchemy|infura)[^/]*/[^/]*/+([A-Za-z0-9_-]{16,})", base)
    if not m:
        return {}
    key = m.group(1)
    out: Dict[str, str] = {}
    for chain, host in (
        ("eth", "eth-mainnet"),
        ("arbitrum", "arb-mainnet"),
        ("base", "base-mainnet"),
    ):
        env_key = "RPC_URL" if chain == "eth" else f"{chain.upper()}_RPC_URL"
        out[env_key] = f"https://{host}.g.alchemy.com/v2/{key}"
    return out


def resolve_workers(arm: str, workers: Optional[int]) -> int:
    """Arm A may compile in parallel; LLM arms share one proxy and must serialize (Step 6)."""
    if workers is None:
        return 2 if arm == "A" else 1
    if workers > 1 and arm != "A":
        raise SystemExit(
            f"--workers {workers} would run {workers} LLM units against one proxy; "
            "LLM arms are serialized (Step 6 isolation). Pass --workers 1."
        )
    return workers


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
    if getattr(args, "unit_id", None):
        wanted = set(args.unit_id)
        units = [u for u in units if u["unit_id"] in wanted]
        missing = wanted - {u["unit_id"] for u in units}
        if missing:
            raise SystemExit(f"unknown unit_id(s) for tier {args.tier}: {', '.join(sorted(missing))}")
    if args.max_units is not None:
        units = units[: args.max_units]
    pins_arg = getattr(args, "fork_pins", None)
    if pins_arg:
        pins_path = (REPO_ROOT / pins_arg) if not Path(pins_arg).is_absolute() else Path(pins_arg)
        units = apply_fork_pins(units, pins_path)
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
    parser.add_argument("--effort", default="medium", choices=["low", "medium", "high", "max"], help="Reasoning effort level passed symmetrically across LLM arms (default: medium; 'low' under-reasons and burns turns on max-turns errors)")
    parser.add_argument("--model-cutoff", default=None, help="Recorded training/release cutoff (YYYY-MM or YYYY-MM-DD) for stratification")
    parser.add_argument("--cutoff-basis", default=None, help="How the cutoff was established (e.g. public_release_date_upper_bound)")
    parser.add_argument("--cutoff-sources", default=None, help="Provenance for the cutoff (semicolon-separated URLs/refs)")
    parser.add_argument("--budget-usd", type=float, default=25.0, help="Hard cumulative spend cap in USD")
    parser.add_argument("--max-turns", type=int, default=None, help="Override per-arm Claude CLI max turns")
    parser.add_argument("--resume", default=None, help="Existing run_id under benchmarks/results/ to resume")
    parser.add_argument("--max-units", type=int, default=None, help="Optional unit cap")
    parser.add_argument("--unit-id", action="append", default=None, metavar="UNIT_ID",
                        help="Restrict to this unit_id (repeatable); applied after tier/pilot selection")
    parser.add_argument("--fork-pins", default=None,
                        help="Merge this fork-pin sidecar's block into unit['fork_block'] for negatives")
    parser.add_argument("--dry-run", action="store_true", help="Materialize workspaces without executing paid LLM calls")
    parser.add_argument("--workers", type=int, default=None, help="Concurrent workers; default 2 for Arm A, 1 for LLM arms so they never contend for one proxy")
    parser.add_argument(
        "--timeout-sec", type=int, default=1800,
        help="Hard per-unit ceiling in seconds; Arm D compiles a Foundry PoC and needs headroom past 900s",
    )
    parser.add_argument(
        "--idle-timeout-sec", type=int, default=150,
        help="Kill a unit after this long with no streamed event; 150s tolerates a long single-turn think",
    )
    parser.add_argument(
        "--debug-events", action="store_true",
        help="Write every raw stream line per unit to <unit>_r<N>.events.jsonl for post-mortem",
    )
    parser.add_argument(
        "--retries", type=int, default=0,
        help="Retry a unit this many times when it ends in `timeout`; transient proxy stalls "
             "recover on a fresh attempt, while hard limits (turns, compile) are not retried",
    )
    parser.add_argument(
        "--verbose-logs", action="store_true",
        help="Print every completed unit line instead of important new activities only",
    )
    args = parser.parse_args()

    args.workers = resolve_workers(args.arm, args.workers)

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
        "claude_md_template": (f"benchmarks/templates/CLAUDE_ARM_{args.arm}.md" if args.arm in ("C", "D") else None),
        "model": args.model or ("slither" if args.arm == "A" else "default"),
        "effort": args.effort if args.arm != "A" else None,
        "model_cutoff": args.model_cutoff,
        "cutoff_basis": args.cutoff_basis,
        "cutoff_sources": args.cutoff_sources,
        "max_turns": args.max_turns or DEFAULT_MAX_TURNS.get(args.arm),
        "timeout_sec": args.timeout_sec,
        "idle_timeout_sec": args.idle_timeout_sec,
        "retries": args.retries,
        "route_capability": _route_capability(args.model, args.provider_flag, args.effort),
        "caching": None,
        "caching_note": (
            "Not asserted up front; read token_usage.cache_read_input_tokens per unit in predictions/. "
            "Cost is estimated from streamed usage when the unit is aborted."
        ),
        "core_files_cap": MAX_CORE_FILES,
        "budget_usd": args.budget_usd,
        "workers": args.workers,
        "dry_run": args.dry_run,
        "prompt_sha256": hashlib.sha256(ARM_PROMPTS.get(args.arm, "armA").encode()).hexdigest()[:16],
        "unit_count": len(units),
        "unit_ids": [u["unit_id"] for u in units],
        "fork_pins_sidecar": args.fork_pins,
        "fork_pins_sha256": (
            hashlib.sha256(
                ((REPO_ROOT / args.fork_pins) if not Path(args.fork_pins).is_absolute() else Path(args.fork_pins)).read_bytes()
            ).hexdigest()[:16]
            if args.fork_pins
            else None
        ),
        # A pinned negative proves the gate is *checked*, not that it was passed. Record which
        # pins are contemporaneous with the audit date so a post-deployment pin is never read
        # as evidence of the state that existed when the protocol was audited.
        "fork_pins_applied": [
            {
                "unit_id": u["unit_id"],
                "fork_block": u["fork_block"],
                "pin_basis": u.get("fork_pin_basis"),
                "temporal_match": u.get("fork_pin_temporal_match"),
            }
            for u in units
            if u.get("fork_pin_basis")
        ],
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
    if args.arm == "A":
        todo_items: List[Tuple[int, Dict[str, Any], Path]] = []
        for rep in range(1, args.repeats + 1):
            for unit in units:
                out_file = preds_dir / f"{unit['unit_id']}_r{rep}.json"
                if args.resume and out_file.is_file():
                    continue
                todo_items.append((rep, unit, out_file))

        def _exec_arm_a(item: Tuple[int, Dict[str, Any], Path]) -> Tuple[int, Dict[str, Any], Path, Dict[str, Any]]:
            rep, unit, out_file = item
            try:
                ws_dir = prepare_unit_workspace(
                    unit, cache_dir, blind_names=args.blind_names, arm="A", allow_clone=True
                )
                res = run_arm_a(unit, ws_dir, timeout_sec=args.timeout_sec)
            except Exception as exc:  # noqa: BLE001 - one unit's failure must not abort the sweep
                # `pool.map` re-raises the first worker exception through the result iterator,
                # which ends the whole run. Any uncaught per-unit error — a clone timeout, an
                # OSError mid-copy — therefore has to be turned into a scored result here or a
                # single bad unit silently drops every still-pending one.
                res = {
                    "unit_id": unit["unit_id"],
                    "arm": "A",
                    "status": "error",
                    "compile_status": "error",
                    "root_contract_hit": False,
                    "findings": [],
                    "unconfirmed_findings": [],
                    "cost_usd": 0.0,
                    "duration_sec": 0.0,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            return rep, unit, out_file, res

        progress = _ProgressLogger("A", verbose=args.verbose_logs)
        print(progress.format_start(run_id, len(todo_items), args.repeats * len(units)), file=sys.stderr, flush=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            for idx, (rep, unit, out_file, res) in enumerate(pool.map(_exec_arm_a, todo_items), 1):
                res["repeat"] = rep
                res["unit_category"] = unit["category"]
                res["year_stratum"] = unit["year_stratum"]
                out_file.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
                completed += 1
                for line in progress.record(idx, len(todo_items), unit["unit_id"], res):
                    print(line, file=sys.stderr, flush=True)
        for line in progress.flush():
            print(line, file=sys.stderr, flush=True)
    else:
        llm_todos: List[Tuple[int, Dict[str, Any], Path]] = []
        for rep in range(1, args.repeats + 1):
            for unit in units:
                out_file = preds_dir / f"{unit['unit_id']}_r{rep}.json"
                if args.resume and out_file.is_file():
                    continue
                llm_todos.append((rep, unit, out_file))

        cost_lock = threading.Lock()
        idx_counter = 0
        transport_streak = 0
        breaker_tripped = False
        progress = _ProgressLogger(args.arm, verbose=args.verbose_logs)
        print(progress.format_start(run_id, len(llm_todos), args.repeats * len(units)), file=sys.stderr, flush=True)

        def _exec_llm(item: Tuple[int, Dict[str, Any], Path]) -> None:
            nonlocal total_cost, completed, budget_stopped, idx_counter, transport_streak, breaker_tripped
            rep, unit, out_file = item
            with cost_lock:
                if not args.dry_run and total_cost >= args.budget_usd:
                    budget_stopped = True
                    return
            ws_dir = prepare_unit_workspace(
                unit, cache_dir, blind_names=args.blind_names, arm=args.arm, allow_clone=True
            )
            attempt = 0
            while True:
                dbg_path = None
                if args.debug_events:
                    suffix = "" if attempt == 0 else f"_attempt{attempt + 1}"
                    dbg_path = preds_dir / f"{unit['unit_id']}_r{rep}{suffix}.events.jsonl"
                res = run_llm_arm(
                    unit,
                    ws_dir,
                    arm=args.arm,
                    runner=args.runner,
                    model=args.model,
                    provider_flag=args.provider_flag,
                    no_profile=args.no_profile,
                    effort=args.effort,
                    max_turns=args.max_turns,
                    dry_run=args.dry_run,
                    timeout_sec=args.timeout_sec,
                    idle_timeout_sec=args.idle_timeout_sec,
                    debug_events_path=dbg_path,
                )
                res["attempt"] = attempt + 1
                # Transient proxy stalls surface as `timeout` and recover on a fresh attempt;
                # retrying anything else (turn cap, compile failure) would just burn budget.
                if not _should_retry(res, attempt, args.retries):
                    break
                (preds_dir / f"{unit['unit_id']}_r{rep}_attempt{attempt + 1}.json").write_text(
                    json.dumps(res, indent=2) + "\n", encoding="utf-8"
                )
                attempt += 1
                time.sleep(RETRY_BACKOFF_SEC)
            res["repeat"] = rep
            res["unit_category"] = unit["category"]
            res["year_stratum"] = unit["year_stratum"]
            with cost_lock:
                total_cost += float(res.get("cost_usd") or 0.0)
                transport_streak = _next_transport_streak(transport_streak, res)
                if transport_streak >= TRANSPORT_BREAKER_LIMIT:
                    breaker_tripped = True
                out_file.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
                completed += 1
                idx_counter += 1
                for line in progress.record(idx_counter, len(llm_todos), unit["unit_id"], res):
                    print(line, file=sys.stderr, flush=True)
                if breaker_tripped:
                    for line in progress.flush():
                        print(line, file=sys.stderr, flush=True)
                    print(
                        f"[BREAKER] {transport_streak} consecutive transport failures "
                        f"(`cli_success` with no findings) — the proxy is down, not the units. "
                        f"Stopping; `--resume` re-runs these once it is back.",
                        file=sys.stderr,
                        flush=True,
                    )

        max_w = max(1, args.workers)
        if max_w == 1:
            for item in llm_todos:
                _exec_llm(item)
                if budget_stopped or breaker_tripped:
                    break
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as pool:
                list(pool.map(_exec_llm, llm_todos))
        for line in progress.flush():
            print(line, file=sys.stderr, flush=True)

    if args.arm != "A":
        served: Dict[str, int] = {}
        effort_flags: Dict[str, int] = {}
        cost_bases: Dict[str, int] = {}
        anthropic_served = 0
        observed = 0
        for pred in preds_dir.glob("*.json"):
            try:
                data = json.loads(pred.read_text(encoding="utf-8"))
            except Exception:
                continue
            if data.get("status") == "dry_run":
                continue
            route = data.get("route") or {}
            observed += 1
            served[str(route.get("served_model"))] = served.get(str(route.get("served_model")), 0) + 1
            # A proxy that never implements effort reports null, not false. Coerce to "unknown"
            # so the tally does not invent a "None" bucket that reads like a measured value.
            effort_key = route.get("per_turn_effort_active")
            effort_key = "unknown" if effort_key is None else str(effort_key)
            effort_flags[effort_key] = effort_flags.get(effort_key, 0) + 1
            cost_bases[str(route.get("cost_basis"))] = cost_bases.get(str(route.get("cost_basis")), 0) + 1
            if route.get("served_by_anthropic") is True:
                anthropic_served += 1
        honored_true = effort_flags.get("True", 0)
        honored_false = effort_flags.get("False", 0)
        if observed == 0 or honored_true + honored_false == 0:
            effort_honored = "unverified"
        elif honored_true == observed:
            effort_honored = "all"
        elif honored_true == 0:
            effort_honored = "none"
        else:
            effort_honored = "partial"
        run_meta["route_observed"] = {
            "units_with_route": observed,
            "served_models": served,
            "per_turn_effort_active": effort_flags,
            "cost_basis": cost_bases,
            "served_by_anthropic_units": anthropic_served,
            "effort_honored": effort_honored,
            "cost_is_billed_not_estimated": bool(observed and anthropic_served == observed),
        }
        (results_dir / "run_meta.json").write_text(json.dumps(run_meta, indent=2) + "\n", encoding="utf-8")

    print(
        f"[OK] run_id={run_id} | tier={args.tier} arm={args.arm} | newly_written={completed} | "
        f"total_cost_usd={total_cost:.4f} | budget_stopped={budget_stopped} | "
        f"transient_stopped={breaker_tripped if args.arm != 'A' else False}"
    )


if __name__ == "__main__":
    main()
