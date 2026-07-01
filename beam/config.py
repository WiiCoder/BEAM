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

    cfg: dict[str, Any] = dict(DEFAULTS)
    # 项目分组别名：{完整 cwd 路径 -> 显示名}。键用真实路径，所以同名文件夹（多个 backend）
    # 各自可独立命名、互不影响。读取时只保留「字符串键 + 非空字符串值」的条目。
    cfg["aliases"] = {}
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
            aliases = saved.get("aliases")
            if isinstance(aliases, dict):
                cfg["aliases"] = {
                    k: v.strip()
                    for k, v in aliases.items()
                    if isinstance(k, str) and isinstance(v, str) and v.strip()
                }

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


def project_alias(cwd: str) -> str:
    """Display alias for a project directory, or "" when none is set.

    Keyed by the session's full cwd path so the GUI can rename a group (e.g.
    backend -> coassist-backend) without two same-named folders colliding.
    """
    if not cwd:
        return ""
    aliases = load_config().get("aliases")
    if isinstance(aliases, dict):
        return str(aliases.get(cwd) or "")
    return ""


def set_project_alias(cwd: str, alias: str) -> dict[str, Any]:
    """Set or clear the display alias for ``cwd`` and persist it. Returns the full config.

    An empty alias, or one equal to the folder's own name, removes the entry so the
    group falls back to its real folder name.
    """
    cwd = str(cwd or "").strip()
    if not cwd:
        return load_config()
    cfg = load_config()
    aliases = dict(cfg.get("aliases") or {})
    alias = str(alias or "").strip()
    if alias and alias != Path(cwd).name:
        aliases[cwd] = alias
    else:
        aliases.pop(cwd, None)
    cfg["aliases"] = aliases
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cfg
