from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


# User-editable settings live alongside state.json / pricing.json. The GUI 设置 view
# writes this file; discovery / usage / terminal read from it so changes take effect
# on the next 2.5s refresh without a restart.
#
# Each tool reads fixed subpaths beneath its configured base directory:
#   claude_home   -> sessions/ , projects/
#   codex_home    -> sessions/
#   opencode_home -> opencode.db
DEFAULTS: dict[str, str] = {
    "claude_home": str(Path.home() / ".claude"),
    "codex_home": str(Path.home() / ".codex"),
    "opencode_home": str(Path.home() / ".local" / "share" / "opencode"),
    "default_terminal": "",  # "" = 自动选择（优先 Ghostty，回退 Terminal）
}

_DIR_KEYS = ("claude_home", "codex_home", "opencode_home")
VALID_TERMINALS = ("", "Ghostty", "iTerm2", "Terminal")

# Parsed-config cache, invalidated by the config file's mtime so a 设置 save is picked
# up on the next read while repeated reads within one refresh stay cheap.
_CACHE: dict[str, Any] | None = None
_CACHE_MTIME: float = -2.0


def data_dir() -> Path:
    """Base directory for beam's state / config / pricing files (``~/.beam``).

    On first use, migrate a pre-rebrand ``~/.agent-lights`` directory so existing
    settings and pricing carry over after the rename. Only migrates when the new
    directory doesn't exist yet, so it's a one-time, no-op-thereafter move.
    """
    new = Path.home() / ".beam"
    if not new.exists():
        legacy = Path.home() / ".agent-lights"
        if legacy.is_dir():
            try:
                legacy.rename(new)
            except OSError:
                pass
    return new


def config_path() -> Path:
    override = os.environ.get("BEAM_CONFIG")
    if override:
        return Path(override).expanduser()
    return data_dir() / "config.json"


def load_config() -> dict[str, Any]:
    """Return the merged config (defaults + saved), cached by file mtime."""
    global _CACHE, _CACHE_MTIME
    path = config_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = -1.0
    if _CACHE is not None and mtime == _CACHE_MTIME:
        return dict(_CACHE)

    cfg = dict(DEFAULTS)
    if mtime != -1.0:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            saved = {}
        if isinstance(saved, dict):
            for key in _DIR_KEYS:
                value = saved.get(key)
                if isinstance(value, str) and value.strip():
                    cfg[key] = value.strip()
            term = saved.get("default_terminal")
            if isinstance(term, str) and term in VALID_TERMINALS:
                cfg["default_terminal"] = term

    _CACHE = dict(cfg)
    _CACHE_MTIME = mtime
    return dict(cfg)


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    """Merge ``updates`` into the saved config and persist it. Returns the full config.

    A blank directory falls back to that tool's default; an unknown terminal is ignored.
    """
    cfg = load_config()
    if isinstance(updates, dict):
        for key in _DIR_KEYS:
            value = updates.get(key)
            if isinstance(value, str):
                cfg[key] = value.strip() or DEFAULTS[key]
        term = updates.get("default_terminal")
        if isinstance(term, str) and term in VALID_TERMINALS:
            cfg["default_terminal"] = term
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cfg


def _expand(value: str) -> Path:
    return Path(value).expanduser()


def claude_projects_dir() -> Path:
    return _expand(load_config()["claude_home"]) / "projects"


def claude_sessions_dir() -> Path:
    return _expand(load_config()["claude_home"]) / "sessions"


def codex_sessions_dir() -> Path:
    return _expand(load_config()["codex_home"]) / "sessions"


def opencode_db_path() -> Path:
    return _expand(load_config()["opencode_home"]) / "opencode.db"


def configured_terminal() -> str:
    """The user-selected default terminal, or "" when set to 自动."""
    return load_config()["default_terminal"]
