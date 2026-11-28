"""Secure .env, macOS Keychain, and secret redaction utilities (stdlib only)."""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse, urlunparse


def _find_dotenv(start_dir: Optional[Path] = None) -> Optional[Path]:
    """Search upward from start_dir, script parents, and CWD for a .env file."""
    candidates: List[Path] = []
    if start_dir is not None:
        candidates.append(Path(start_dir).resolve())
    candidates.append(Path(__file__).resolve().parent)
    candidates.append(Path.cwd().resolve())

    seen = set()
    for base in candidates:
        for directory in [base, *base.parents]:
            if directory in seen:
                continue
            seen.add(directory)
            env_file = directory / ".env"
            if env_file.is_file():
                return env_file
            # Stop at git root if present
            if (directory / ".git").exists():
                break
    return None


def parse_dotenv_file(env_path: Path) -> Dict[str, str]:
    """Parse KEY=VALUE pairs from a .env file without mutating os.environ."""
    parsed: Dict[str, str] = {}
    if not env_path.is_file():
        return parsed
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


def load_dotenv(start_dir: Optional[Path] = None) -> Dict[str, str]:
    """Load .env values into a dict without overwriting non-empty os.environ vars."""
    env_path = _find_dotenv(start_dir)
    if not env_path:
        return {}
    values = parse_dotenv_file(env_path)
    for k, v in values.items():
        if v and not os.environ.get(k):
            os.environ[k] = v
    return values


def resolve_keychain(ref: str) -> Optional[str]:
    """Resolve `keychain:<service>` or `keychain:<service>:<account>` via macOS security CLI."""
    if not ref or not ref.startswith("keychain:"):
        return None
    if sys.platform != "darwin":
        return None
    parts = ref[len("keychain:"):].split(":", 1)
    service = parts[0].strip()
    account = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
    if not service:
        return None
    cmd = ["security", "find-generic-password", "-s", service]
    if account:
        cmd.extend(["-a", account])
    cmd.append("-w")
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=5)
        token = out.strip()
        return token or None
    except Exception:
        return None


def _looks_like_token(val: str, allow_url: bool) -> bool:
    if not val:
        return False
    upper = val.upper()
    if any(marker in upper for marker in ("YOUR_KEY", "REPLACE_ME", "EXAMPLE", "TODO")):
        return False
    if allow_url:
        return val.startswith(("http://", "https://", "ws://", "wss://"))
    if any(ch.isspace() for ch in val):
        return False
    return all(ch.isalnum() or ch in "-_." for ch in val)


def get_secret(
    env_names: List[str],
    keychain_fallback: Optional[str] = None,
    *,
    allow_url: bool = False,
    start_dir: Optional[Path] = None,
) -> Optional[str]:
    """Resolve a credential from os.environ, .env, or macOS Keychain fallback."""
    dotenv_vals = load_dotenv(start_dir)
    for name in env_names:
        raw = os.environ.get(name) or dotenv_vals.get(name) or ""
        raw = raw.strip()
        if not raw:
            continue
        if raw.startswith("keychain:"):
            resolved = resolve_keychain(raw)
            if resolved and _looks_like_token(resolved, allow_url=allow_url):
                return resolved
            continue
        if _looks_like_token(raw, allow_url=allow_url):
            return raw

    if keychain_fallback:
        resolved = resolve_keychain(f"keychain:{keychain_fallback}")
        if resolved and _looks_like_token(resolved, allow_url=allow_url):
            return resolved
    return None


def redact_secret_url(url: Optional[str]) -> str:
    """Redact API keys, credentials, and long token path segments from URLs."""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return re.sub(r"[A-Za-z0-9_-]{20,}", "<REDACTED>", url)

        netloc = parsed.netloc
        if "@" in netloc:
            _, host = netloc.rsplit("@", 1)
            netloc = f"<REDACTED>@{host}"

        # Redact trailing or /v2/<key>, /v3/<key>, /rpc/<key> path segments
        segments = parsed.path.split("/")
        redacted_segments: List[str] = []
        for idx, seg in enumerate(segments):
            prev = segments[idx - 1].lower() if idx > 0 else ""
            is_key_seg = (
                len(seg) >= 16
                and re.fullmatch(r"[A-Za-z0-9_-]+", seg) is not None
                and (prev in ("v1", "v2", "v3", "rpc", "ws", "wss", "api") or idx == len(segments) - 1)
            )
            redacted_segments.append("<REDACTED>" if is_key_seg else seg)

        query = re.sub(
            r"((?:api[_-]?key|apikey|token|key|secret)=)[^&]+",
            r"\1<REDACTED>",
            parsed.query,
            flags=re.IGNORECASE,
        )
        return urlunparse((parsed.scheme, netloc, "/".join(redacted_segments), parsed.params, query, ""))
    except Exception:
        return "<REDACTED_URL>"
