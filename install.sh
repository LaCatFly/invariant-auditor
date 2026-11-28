#!/usr/bin/env bash
# install.sh — Universal installer for Invariant Auditor
# Supports: Antigravity IDE, Claude Code, Cursor, Windsurf, or custom directory.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Available skills
SKILLS=(
  "invariant-auditor"
  "recon-triage"
  "transaction-tracer"
  "boundary-sensitivity"
  "poc-engine"
)

TARGET_DIR=""
SELECTED_SKILL=""
USE_SYMLINK=false
AUTO_DETECT=true

print_usage() {
  cat <<EOF
Invariant Auditor Installer

Usage:
  ./install.sh [options]

Options:
  --all                 Install all 5 audit skills (default)
  -s, --skill <name>    Install a specific skill only
  -t, --target <path>   Explicit destination directory for skills
  --agent <agent>       Target specific agent: 'antigravity', 'claude', 'claude-workspace', or 'workspace'
  --claude-md [dir]     Install directives (CLAUDE.md, etc.) to target workspace root (default: current directory)
  --merge               Merge directives into existing CLAUDE.md/AGENTS.md/GEMINI.md/CODEX.md instead of skipping
  --force               Overwrite existing directive files in target workspace root
  -l, --link            Create symlinks instead of copying files (for developers)
  -h, --help            Show this help message

Examples:
  ./install.sh                                 # Auto-detects agent and installs all skills
  ./install.sh --skill recon-triage            # Installs only the recon & triage skill
  ./install.sh --agent claude                  # Installs to ~/.claude/skills/
  ./install.sh --agent claude-workspace        # Installs to ./.claude/skills/ and sets CLAUDE.md
  ./install.sh --agent antigravity             # Installs to ~/.gemini/config/skills/
  ./install.sh --target /path/to/.agents/skills
EOF
}

INSTALL_CLAUDE_MD=false
CLAUDE_MD_DEST="$(pwd)"
MERGE_DIRECTIVES=false
FORCE_DIRECTIVES=false

# Parse CLI arguments
while [[ $# -gt 0 ]]; do
  case "$1" in
    --all)
      SELECTED_SKILL=""
      shift
      ;;
    -s|--skill)
      SELECTED_SKILL="$2"
      # Normalize legacy skill names
      case "$SELECTED_SKILL" in
        smart-contract-audit|smart-contract-audit-suite)
          SELECTED_SKILL="invariant-auditor"
          ;;
        audit-*)
          SELECTED_SKILL="${SELECTED_SKILL#audit-}"
          ;;
      esac
      shift 2
      ;;
    -t|--target)
      TARGET_DIR="$2"
      AUTO_DETECT=false
      shift 2
      ;;
    --claude-md)
      INSTALL_CLAUDE_MD=true
      if [[ $# -gt 1 && ! "$2" =~ ^- ]]; then
        CLAUDE_MD_DEST="$2"
        shift 2
      else
        shift 1
      fi
      ;;
    --agent)
      AGENT="$2"
      AUTO_DETECT=false
      case "$AGENT" in
        antigravity|agy|gemini)
          TARGET_DIR="$HOME/.gemini/config/skills"
          ;;
        claude|claude-code)
          TARGET_DIR="$HOME/.claude/skills"
          ;;
        claude-workspace)
          TARGET_DIR="$(pwd)/.claude/skills"
          INSTALL_CLAUDE_MD=true
          ;;
        workspace)
          TARGET_DIR="$(pwd)/.agents/skills"
          ;;
        *)
          echo "Unknown agent '$AGENT'. Use 'antigravity', 'claude', 'claude-workspace', or 'workspace'."
          exit 1
          ;;
      esac
      shift 2
      ;;
    -l|--link)
      USE_SYMLINK=true
      shift
      ;;
    --merge)
      MERGE_DIRECTIVES=true
      shift
      ;;
    --force)
      FORCE_DIRECTIVES=true
      shift
      ;;
    -h|--help)
      print_usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1"
      print_usage
      exit 1
      ;;
  esac
done

# Pre-flight environment check
echo "============================================================"
echo "  Invariant Auditor — Installer"
echo "============================================================"

if ! command -v python3 &>/dev/null; then
  echo "[-] Warning: python3 is not found. Bundled analysis scripts require Python 3.8+."
fi

# Auto-detect target directory if not explicitly set
if [[ "$AUTO_DETECT" == true && -z "$TARGET_DIR" ]]; then
  if [[ -d "$HOME/.gemini/config/skills" ]]; then
    TARGET_DIR="$HOME/.gemini/config/skills"
    echo "[*] Detected Antigravity IDE global config: $TARGET_DIR"
  elif [[ -d "$HOME/.claude/skills" ]]; then
    TARGET_DIR="$HOME/.claude/skills"
    echo "[*] Detected Claude Code skills directory: $TARGET_DIR"
  elif [[ -d "$(pwd)/.agents" ]]; then
    TARGET_DIR="$(pwd)/.agents/skills"
    echo "[*] Detected workspace .agents directory: $TARGET_DIR"
  else
    # Default to global Antigravity / Gemini skills directory
    TARGET_DIR="$HOME/.gemini/config/skills"
    echo "[*] Defaulting to Antigravity global skills directory: $TARGET_DIR"
  fi
fi

mkdir -p "$TARGET_DIR"

install_skill() {
  local skill="$1"
  local dest="$TARGET_DIR/$skill"

  if [[ "$skill" == "invariant-auditor" ]]; then
    if [[ -d "$dest" || -L "$dest" ]]; then
      echo "[*] Updating existing: $dest"
      rm -rf "$dest"
    fi
    mkdir -p "$dest"
    if [[ "$USE_SYMLINK" == true ]]; then
      ln -s "$SCRIPT_DIR/SKILL.md" "$dest/SKILL.md"
      ln -s "$SCRIPT_DIR/references" "$dest/references"
      ln -s "$SCRIPT_DIR/scripts" "$dest/scripts"
      echo "[+] Symlinked: invariant-auditor -> $dest"
    else
      cp "$SCRIPT_DIR/SKILL.md" "$dest/SKILL.md"
      cp -R "$SCRIPT_DIR/references" "$dest/references"
      cp -R "$SCRIPT_DIR/scripts" "$dest/scripts"
      echo "[+] Installed: invariant-auditor -> $dest"
    fi
    if [[ -d "$dest/scripts" ]]; then
      chmod +x "$dest"/scripts/*.py 2>/dev/null || true
    fi
    return 0
  fi

  local src="$SCRIPT_DIR/$skill"

  if [[ ! -d "$src" ]]; then
    echo "[-] Error: Skill '$skill' not found in $SCRIPT_DIR"
    return 1
  fi

  if [[ -d "$dest" || -L "$dest" ]]; then
    echo "[*] Updating existing: $dest"
    rm -rf "$dest"
  fi

  if [[ "$USE_SYMLINK" == true ]]; then
    ln -s "$src" "$dest"
    echo "[+] Symlinked: $skill -> $dest"
  else
    cp -R "$src" "$dest"
    echo "[+] Installed: $skill -> $dest"
  fi

  # Ensure scripts are executable
  if [[ -d "$dest/scripts" ]]; then
    chmod +x "$dest"/scripts/*.py 2>/dev/null || true
  fi
}

# Execute installation
if [[ -n "$SELECTED_SKILL" ]]; then
  echo "[*] Installing selected skill: $SELECTED_SKILL"
  install_skill "$SELECTED_SKILL"
else
  echo "[*] Installing all 5 skills for Invariant Auditor..."
  for skill in "${SKILLS[@]}"; do
    install_skill "$skill"
  done
fi

install_directive_file() {
  local src="$1"
  local dest="$2"
  local name
  name="$(basename "$dest")"
  local begin_marker="<!-- BEGIN INVARIANT-AUDITOR -->"
  local end_marker="<!-- END INVARIANT-AUDITOR -->"

  if [[ -e "$dest" || -L "$dest" ]]; then
    if [[ "$FORCE_DIRECTIVES" == true ]]; then
      rm -f "$dest"
    elif [[ "$MERGE_DIRECTIVES" == true ]]; then
      # If dest is a symlink, dereference or update via python safely
      python3 - "$src" "$dest" "$begin_marker" "$end_marker" <<'PYEOF'
import sys
from pathlib import Path

src_p, dest_p, begin_m, end_m = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
block = f"{begin_m}\n{src_p.read_text(encoding='utf-8').rstrip()}\n{end_m}\n"
existing = dest_p.read_text(encoding='utf-8')
if begin_m in existing and end_m in existing:
    pre = existing.split(begin_m, 1)[0]
    post = existing.split(end_m, 1)[1].lstrip("\n")
    new_text = pre + block + ("\n" + post if post else "")
else:
    sep = "\n\n" if existing.strip() else ""
    new_text = existing.rstrip() + sep + block
dest_p.write_text(new_text, encoding='utf-8')
PYEOF
      echo "[+] Merged Invariant Auditor section into existing: $dest"
      return 0
    else
      echo "[!] Skipping existing $dest (use --merge to append or --force to overwrite)."
      local sidecar="$CLAUDE_MD_DEST/.invariant-auditor.md"
      if [[ ! -f "$sidecar" ]]; then
        cp -L "$SCRIPT_DIR/CLAUDE.md" "$sidecar"
        echo "    Wrote standalone reference to $sidecar"
      fi
      return 0
    fi
  fi

  if [[ "$USE_SYMLINK" == true ]]; then
    ln -sf "$src" "$dest"
    echo "[+] Symlinked: $name -> $dest"
  else
    cp -P "$src" "$dest"
    echo "[+] Copied: $name -> $dest"
  fi
}

if [[ "$INSTALL_CLAUDE_MD" == true ]]; then
  mkdir -p "$CLAUDE_MD_DEST"
  for directive in CLAUDE.md AGENTS.md GEMINI.md CODEX.md; do
    install_directive_file "$SCRIPT_DIR/$directive" "$CLAUDE_MD_DEST/$directive"
  done
fi

echo "============================================================"
echo "[✓] Installation complete!"
echo "    Destination: $TARGET_DIR"
if [[ "$INSTALL_CLAUDE_MD" == true ]]; then
  echo "    Directives:  $CLAUDE_MD_DEST/{CLAUDE.md, AGENTS.md, GEMINI.md, CODEX.md}"
fi
echo "    Installed skills are immediately available to your AI agent."
echo "============================================================"
