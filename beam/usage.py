"""Token usage / cost statistics parsed from local agent session logs.

Reads real token usage out of Claude / Codex / OpenCode session stores and
aggregates it into the shape the "统计" (statistics) view expects:

    - totals (tokens / input / output / cache create / cache hit / cost / hit rate)
    - time series (hourly for 当天, daily for 本周 / 本月 / 自定义) per metric
    - per-provider and per-model breakdowns
    - a request-level log (one row per model response)

Everything is read-only. Cost is derived from a per-model pricing table that
users can edit from the GUI (persisted to ~/.beam/pricing.json).
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import config

# ---------------------------------------------------------------------------
# Window / limits
# ---------------------------------------------------------------------------
STATS_WINDOW_DAYS = int(os.environ.get("BEAM_STATS_DAYS", "30"))
MAX_FILES_PER_TOOL = int(os.environ.get("BEAM_STATS_MAX_FILES", "150"))
MAX_LOG_ROWS = int(os.environ.get("BEAM_STATS_MAX_LOG", "1500"))

PROVIDER_LABEL = {
    "claude": "Claude (Session)",
    "codex": "Codex (Session)",
    "opencode": "OpenCode (Session)",
}
SOURCE_LABEL = {
    "claude": "session_log",
    "codex": "codex_session",
    "opencode": "opencode_session",
}

# Default pricing in USD per 1,000,000 tokens.
# input = fresh input, output = generated, cacheWrite = cache creation,
# cacheRead = cache hit (read). "_default" is used for unknown models.
DEFAULT_PRICING: dict[str, dict[str, float]] = {
    "claude-opus-4-8": {"input": 15.0, "output": 75.0, "cacheWrite": 18.75, "cacheRead": 1.5},
    "claude-sonnet-4-6": {"input": 3.0, "output": 15.0, "cacheWrite": 3.75, "cacheRead": 0.3},
    "claude-haiku-4-5-20251001": {"input": 1.0, "output": 5.0, "cacheWrite": 1.25, "cacheRead": 0.1},
    "claude-haiku-4-5": {"input": 1.0, "output": 5.0, "cacheWrite": 1.25, "cacheRead": 0.1},
    "gpt-5.5": {"input": 1.25, "output": 10.0, "cacheWrite": 1.25, "cacheRead": 0.125},
    "gpt-5": {"input": 1.25, "output": 10.0, "cacheWrite": 1.25, "cacheRead": 0.125},
    "glm-5.2": {"input": 0.6, "output": 2.2, "cacheWrite": 0.6, "cacheRead": 0.11},
    "_default": {"input": 3.0, "output": 15.0, "cacheWrite": 3.75, "cacheRead": 0.3},
}


# ---------------------------------------------------------------------------
# Pricing persistence
# ---------------------------------------------------------------------------
def pricing_path() -> Path:
    override = os.environ.get("BEAM_PRICING")
    if override:
        return Path(override)
    return config.data_dir() / "pricing.json"


def load_pricing() -> dict[str, dict[str, float]]:
    merged = {k: dict(v) for k, v in DEFAULT_PRICING.items()}
    path = pricing_path()
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            saved = {}
        if isinstance(saved, dict):
            # Built-in models the user explicitly deleted stay gone; without this
            # they'd resurrect from DEFAULT_PRICING on every load. "_default" is the
            # fallback rate for unknown models and can never be removed.
            removed = saved.get("_removed")
            if isinstance(removed, list):
                for model in removed:
                    if isinstance(model, str) and model != "_default":
                        merged.pop(model, None)
            for model, rates in saved.items():
                if model == "_removed" or not isinstance(rates, dict):
                    continue
                base = merged.get(model, dict(DEFAULT_PRICING["_default"]))
                for key in ("input", "output", "cacheWrite", "cacheRead"):
                    if isinstance(rates.get(key), (int, float)):
                        base[key] = float(rates[key])
                merged[model] = base
    return merged


def save_pricing(rules: dict[str, Any]) -> dict[str, Any]:
    path = pricing_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    clean: dict[str, dict[str, float]] = {}
    if isinstance(rules, dict):
        for model, rates in rules.items():
            model = str(model).strip()
            if not model or model == "_removed" or not isinstance(rates, dict):
                continue
            row: dict[str, float] = {}
            for key in ("input", "output", "cacheWrite", "cacheRead"):
                value = rates.get(key)
                if isinstance(value, (int, float)):
                    row[key] = float(value)
            if row:
                clean[model] = row
    # Built-in models absent from the submitted table were deleted by the user;
    # record them so load_pricing() won't bring them back. "_default" is never
    # removable, so it's excluded from this list.
    removed = [m for m in DEFAULT_PRICING if m != "_default" and m not in clean]
    payload: dict[str, Any] = dict(clean)
    if removed:
        payload["_removed"] = removed
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"saved": len(clean), "message": f"已保存 {len(clean)} 个模型的计费规则"}


def rate_for(pricing: dict[str, dict[str, float]], model: str) -> dict[str, float]:
    return pricing.get(model) or pricing.get("_default") or DEFAULT_PRICING["_default"]


def cost_of(rec: dict[str, Any], pricing: dict[str, dict[str, float]]) -> float:
    rate = rate_for(pricing, rec.get("model", ""))
    return (
        rec.get("input", 0) * rate.get("input", 0)
        + rec.get("output", 0) * rate.get("output", 0)
        + rec.get("cacheWrite", 0) * rate.get("cacheWrite", 0)
        + rec.get("cacheRead", 0) * rate.get("cacheRead", 0)
    ) / 1_000_000.0


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------
def _iso_to_ms(value: Any) -> int:
    if not value:
        return 0
    try:
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo:
            dt = dt.astimezone().replace(tzinfo=None)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def _epoch_to_ms(value: Any) -> int:
    if not isinstance(value, (int, float)):
        return 0
    return int(value if value > 10_000_000_000 else value * 1000)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _day_start(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _recent_files(root: Path, pattern: str, since_ms: int) -> list[Path]:
    if not root.exists():
        return []
    cutoff = since_ms / 1000
    files: list[tuple[float, Path]] = []
    for path in root.rglob(pattern):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff:
            files.append((mtime, path))
    files.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in files[:MAX_FILES_PER_TOOL]]


# ---------------------------------------------------------------------------
# Per-tool record collection
# ---------------------------------------------------------------------------
def _record(
    *,
    tool: str,
    ts: int,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_write: int,
    cache_read: int,
    status: int = 200,
    latency_ms: int = 0,
    cwd: str = "",
    session_id: str = "",
) -> dict[str, Any]:
    return {
        "ts": ts,
        "providerKey": tool,
        "provider": PROVIDER_LABEL.get(tool, tool),
        "model": model or "unknown",
        "input": max(0, int(input_tokens)),
        "output": max(0, int(output_tokens)),
        "cacheWrite": max(0, int(cache_write)),
        "cacheRead": max(0, int(cache_read)),
        "status": int(status),
        "latencyMs": max(0, int(latency_ms)),
        "source": SOURCE_LABEL.get(tool, "session"),
        "cwd": cwd,
        # Matches the discover_* task id (session:{tool}:{session_id}) so per-session
        # token totals can be joined onto the session cards.
        "sessionId": session_id,
    }


def collect_claude(since_ms: int) -> list[dict[str, Any]]:
    root = config.claude_projects_dir()
    records: list[dict[str, Any]] = []
    # Claude Code writes one row per content block, so a single API response
    # (one message.id) is split across several rows that each repeat that
    # response's usage. The row-level `uuid` is unique per row, so keying the
    # de-dupe on uuid never collapsed those repeats and every row was counted —
    # inflating tokens ~2x. De-dupe by message.id instead (falling back to uuid
    # only when an id is missing), tracked across ALL files because resume/fork
    # copies a response into a new session file, so each response counts once.
    seen: set[str] = set()
    for path in _recent_files(root, "*.jsonl", since_ms):
        try:
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if obj.get("type") != "assistant":
                        continue
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    usage = msg.get("usage")
                    if not isinstance(usage, dict):
                        continue
                    ts = _iso_to_ms(obj.get("timestamp"))
                    if ts < since_ms:
                        continue
                    if not any(usage.get(k) for k in (
                        "input_tokens", "output_tokens",
                        "cache_creation_input_tokens", "cache_read_input_tokens",
                    )):
                        continue  # skip synthetic / empty messages
                    uid = str(msg.get("id") or obj.get("uuid") or "")
                    if uid and uid in seen:
                        continue
                    if uid:
                        seen.add(uid)
                    stop = str(msg.get("stop_reason") or "")
                    records.append(
                        _record(
                            tool="claude",
                            ts=ts,
                            model=str(msg.get("model") or "claude"),
                            input_tokens=usage.get("input_tokens", 0),
                            output_tokens=usage.get("output_tokens", 0),
                            cache_write=usage.get("cache_creation_input_tokens", 0),
                            cache_read=usage.get("cache_read_input_tokens", 0),
                            status=500 if stop in ("error", "max_tokens_error") else 200,
                            cwd=str(obj.get("cwd") or ""),
                            session_id=str(obj.get("sessionId") or path.stem),
                        )
                    )
        except OSError:
            continue
    return records


def collect_codex(since_ms: int) -> list[dict[str, Any]]:
    root = config.codex_sessions_dir()
    records: list[dict[str, Any]] = []
    for path in _recent_files(root, "*.jsonl", since_ms):
        model = "gpt"
        cwd = ""
        # The token_count rows carry no session id; it lives only in session_meta.
        # Fall back to the file stem (matches discover_codex's own fallback).
        session_id = path.stem
        try:
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}

                    # Capture model / cwd / session id from session metadata or turn context.
                    if obj.get("type") in ("session_meta", "turn_context"):
                        if payload.get("model"):
                            model = str(payload["model"])
                        if payload.get("cwd"):
                            cwd = str(payload["cwd"])
                        sid = payload.get("session_id") or payload.get("id")
                        if sid:
                            session_id = str(sid)
                    elif payload.get("model") and model == "gpt":
                        model = str(payload["model"])

                    if obj.get("type") != "event_msg" or payload.get("type") != "token_count":
                        continue
                    info = payload.get("info")
                    last = info.get("last_token_usage") if isinstance(info, dict) else None
                    if not isinstance(last, dict):
                        continue
                    ts = _iso_to_ms(obj.get("timestamp"))
                    if ts < since_ms:
                        continue
                    cached = int(last.get("cached_input_tokens", 0) or 0)
                    total_input = int(last.get("input_tokens", 0) or 0)
                    fresh_input = max(0, total_input - cached)
                    out = int(last.get("output_tokens", 0) or 0)
                    if fresh_input == 0 and out == 0 and cached == 0:
                        continue
                    records.append(
                        _record(
                            tool="codex",
                            ts=ts,
                            model=model,
                            input_tokens=fresh_input,
                            output_tokens=out,
                            cache_write=0,
                            cache_read=cached,
                            cwd=cwd,
                            session_id=session_id,
                        )
                    )
        except OSError:
            continue
    return records


def collect_opencode(since_ms: int) -> list[dict[str, Any]]:
    db_path = config.opencode_db_path()
    if not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    records: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            "select session_id, data from message order by time_updated desc limit 4000"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()

    for (session_id, data) in rows:
        try:
            msg = json.loads(data)
        except (json.JSONDecodeError, TypeError):
            continue
        if msg.get("role") != "assistant":
            continue
        tokens = msg.get("tokens")
        if not isinstance(tokens, dict):
            continue
        time_info = msg.get("time") if isinstance(msg.get("time"), dict) else {}
        ts = _epoch_to_ms(time_info.get("created"))
        if ts < since_ms:
            continue
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        completed = _epoch_to_ms(time_info.get("completed"))
        latency = completed - ts if completed and ts else 0
        finish = str(msg.get("finish") or "")
        rec = _record(
            tool="opencode",
            ts=ts,
            model=str(msg.get("modelID") or "opencode"),
            input_tokens=tokens.get("input", 0),
            output_tokens=tokens.get("output", 0),
            cache_write=cache.get("write", 0),
            cache_read=cache.get("read", 0),
            status=500 if finish in ("error", "failed") else 200,
            latency_ms=latency,
            cwd=str((msg.get("path") or {}).get("cwd") or ""),
            session_id=str(session_id or ""),
        )
        native_cost = msg.get("cost")
        if isinstance(native_cost, (int, float)) and native_cost > 0:
            rec["_nativeCost"] = float(native_cost)
        records.append(rec)
    return records


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------
def _tokens_of(rec: dict[str, Any]) -> int:
    return rec["input"] + rec["output"] + rec["cacheWrite"] + rec["cacheRead"]


def _empty_totals() -> dict[str, Any]:
    return {
        "tokens": 0, "input": 0, "output": 0, "cacheWrite": 0, "cacheRead": 0,
        "requests": 0, "cost": 0.0, "cacheHitRate": 0.0,
    }


def _preset_bounds(range_key: str, now_ms: int) -> tuple[int, int, int, str]:
    """Calendar-aligned (start_ms, bucket_ms, buckets, granularity) for a preset.

    Ranges are anchored to local calendar boundaries and run up to "now":
      - today: since local midnight, hourly buckets
      - week:  since this Monday, daily buckets
      - month: since the 1st of this month, daily buckets
    """
    now = datetime.fromtimestamp(now_ms / 1000)
    if range_key == "week":
        start = _day_start(now - timedelta(days=now.weekday()))
        return _ms(start), 86_400_000, now.weekday() + 1, "day"
    if range_key == "month":
        start = _day_start(now).replace(day=1)
        return _ms(start), 86_400_000, now.day, "day"
    # today (default)
    start = _day_start(now)
    return _ms(start), 3_600_000, now.hour + 1, "hour"


def _custom_bounds(start_ms: int, end_ms: int) -> tuple[int, int, int, str]:
    """Adaptive (start_ms, bucket_ms, buckets, granularity) for an arbitrary span."""
    start_ms, end_ms = int(start_ms), int(end_ms)
    if end_ms < start_ms:
        start_ms, end_ms = end_ms, start_ms
    span = max(1, end_ms - start_ms)
    day = 86_400_000
    if span <= 2 * day:
        bucket, gran = 3_600_000, "hour"
    elif span <= 92 * day:
        bucket, gran = day, "day"
    else:
        bucket, gran = 7 * day, "week"
    buckets = max(1, -(-span // bucket))  # ceil division
    return start_ms, bucket, buckets, gran


def _aggregate_window(
    records: list[dict[str, Any]],
    start_ms: int,
    bucket_ms: int,
    buckets: int,
    granularity: str,
) -> dict[str, Any]:
    buckets = max(1, int(buckets))
    end_ms = start_ms + bucket_ms * buckets
    rows = [r for r in records if start_ms <= r["ts"] < end_ms]

    totals = _empty_totals()
    series = [
        {
            "ts": int(start_ms + bucket_ms * i),
            "input": 0, "output": 0, "cacheWrite": 0, "cacheRead": 0, "cost": 0.0,
        }
        for i in range(buckets)
    ]
    providers: dict[str, dict[str, Any]] = {}
    models: dict[str, dict[str, Any]] = {}

    for rec in rows:
        toks = _tokens_of(rec)
        cost = rec["cost"]
        totals["tokens"] += toks
        totals["input"] += rec["input"]
        totals["output"] += rec["output"]
        totals["cacheWrite"] += rec["cacheWrite"]
        totals["cacheRead"] += rec["cacheRead"]
        totals["requests"] += 1
        totals["cost"] += cost

        idx = int((rec["ts"] - start_ms) / bucket_ms)
        idx = min(buckets - 1, max(0, idx))
        bucket = series[idx]
        bucket["input"] += rec["input"]
        bucket["output"] += rec["output"]
        bucket["cacheWrite"] += rec["cacheWrite"]
        bucket["cacheRead"] += rec["cacheRead"]
        bucket["cost"] += cost

        prov = providers.setdefault(
            rec["provider"],
            {"provider": rec["provider"], "requests": 0, "tokens": 0, "cost": 0.0, "ok": 0, "latencySum": 0},
        )
        prov["requests"] += 1
        prov["tokens"] += toks
        prov["cost"] += cost
        prov["ok"] += 1 if rec["status"] < 400 else 0
        prov["latencySum"] += rec["latencyMs"]

        mod = models.setdefault(
            rec["model"],
            {"model": rec["model"], "requests": 0, "tokens": 0, "cost": 0.0},
        )
        mod["requests"] += 1
        mod["tokens"] += toks
        mod["cost"] += cost

    denom = totals["cacheRead"] + totals["cacheWrite"] + totals["input"]
    totals["cacheHitRate"] = (totals["cacheRead"] / denom) if denom else 0.0

    provider_list = []
    for prov in providers.values():
        reqs = prov["requests"] or 1
        provider_list.append({
            "provider": prov["provider"],
            "requests": prov["requests"],
            "tokens": prov["tokens"],
            "cost": round(prov["cost"], 4),
            "successRate": round(prov["ok"] / reqs * 100, 1),
            "avgLatency": int(prov["latencySum"] / reqs),
        })
    provider_list.sort(key=lambda p: p["cost"], reverse=True)

    model_list = []
    for mod in models.values():
        reqs = mod["requests"] or 1
        model_list.append({
            "model": mod["model"],
            "requests": mod["requests"],
            "tokens": mod["tokens"],
            "cost": round(mod["cost"], 4),
            "avgCost": round(mod["cost"] / reqs, 6),
        })
    model_list.sort(key=lambda m: m["cost"], reverse=True)

    for bucket in series:
        bucket["cost"] = round(bucket["cost"], 4)
    totals["cost"] = round(totals["cost"], 4)

    return {
        "totals": totals,
        "series": series,
        "providers": provider_list,
        "models": model_list,
        "start": start_ms,
        "end": end_ms,
        "granularity": granularity,
    }


# ---------------------------------------------------------------------------
# Caching + public entry point
# ---------------------------------------------------------------------------
_CACHE: dict[str, Any] = {"signature": None, "since_ms": None, "records": [], "pricing_mtime": None}


def _signature(since_ms: int) -> tuple:
    parts: list[tuple[str, float]] = []
    roots = [
        (config.claude_projects_dir(), "*.jsonl"),
        (config.codex_sessions_dir(), "*.jsonl"),
    ]
    for root, pattern in roots:
        for path in _recent_files(root, pattern, since_ms):
            try:
                parts.append((str(path), path.stat().st_mtime))
            except OSError:
                continue
    db_path = config.opencode_db_path()
    if db_path.exists():
        try:
            parts.append((str(db_path), db_path.stat().st_mtime))
        except OSError:
            pass
    return tuple(sorted(parts))


def _load_records(since_ms: int, pricing: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    """Return costed records collected since ``since_ms`` (cached by file signature)."""
    signature = _signature(since_ms)
    try:
        pricing_mtime = pricing_path().stat().st_mtime
    except OSError:
        pricing_mtime = None

    if _CACHE["signature"] != signature or _CACHE.get("since_ms") != since_ms:
        records = collect_claude(since_ms) + collect_codex(since_ms) + collect_opencode(since_ms)
        records.sort(key=lambda r: r["ts"], reverse=True)
        _CACHE["signature"] = signature
        _CACHE["since_ms"] = since_ms
        _CACHE["records"] = records
        _CACHE["pricing_mtime"] = "__stale__"  # force recost below

    # (Re)compute cost when records changed or pricing file changed.
    if _CACHE.get("pricing_mtime") != pricing_mtime:
        for rec in _CACHE["records"]:
            rec["cost"] = rec.get("_nativeCost") or cost_of(rec, pricing)
        _CACHE["pricing_mtime"] = pricing_mtime

    return _CACHE["records"]


def _log_rows(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for rec in records[:MAX_LOG_ROWS]:
        rows.append({
            "ts": rec["ts"],
            "provider": rec["provider"],
            "providerKey": rec["providerKey"],
            "model": rec["model"],
            "input": rec["input"],
            "output": rec["output"],
            "cacheWrite": rec["cacheWrite"],
            "cacheRead": rec["cacheRead"],
            "cost": round(rec["cost"], 4),
            "status": rec["status"],
            "latencyMs": rec["latencyMs"],
            "source": rec["source"],
            "project": Path(rec["cwd"]).name if rec["cwd"] else "",
        })
    return rows


def _default_since(now_ms: int) -> int:
    """Collection cutoff covering the rolling window AND the start of this month."""
    month_start = _ms(_day_start(datetime.fromtimestamp(now_ms / 1000)).replace(day=1))
    return min(now_ms - STATS_WINDOW_DAYS * 86_400_000, month_start)


def usage_snapshot(now_ms: int | None = None) -> dict[str, Any]:
    now_ms = now_ms if now_ms is not None else int(datetime.now().timestamp() * 1000)
    pricing = load_pricing()
    records = _load_records(_default_since(now_ms), pricing)

    ranges = {}
    for key in ("today", "week", "month"):
        start_ms, bucket_ms, buckets, gran = _preset_bounds(key, now_ms)
        ranges[key] = _aggregate_window(records, start_ms, bucket_ms, buckets, gran)

    return {
        "generatedAt": datetime.fromtimestamp(now_ms / 1000).strftime("%H:%M:%S"),
        "windowDays": STATS_WINDOW_DAYS,
        "ranges": ranges,
        "log": _log_rows(records),
        "pricing": pricing,
    }


def usage_range(start_ms: int, end_ms: int, now_ms: int | None = None) -> dict[str, Any]:
    """Aggregate an arbitrary [start_ms, end_ms) span for the custom date picker.

    Returns the same shape as a preset range entry, plus a ``log`` list scoped to
    the span so the request-log table can render older rows the snapshot omits.
    """
    now_ms = now_ms if now_ms is not None else int(datetime.now().timestamp() * 1000)
    pricing = load_pricing()
    start_ms, bucket_ms, buckets, gran = _custom_bounds(start_ms, end_ms)
    records = _load_records(min(start_ms, _default_since(now_ms)), pricing)

    result = _aggregate_window(records, start_ms, bucket_ms, buckets, gran)
    in_range = [r for r in records if result["start"] <= r["ts"] < result["end"]]
    result["log"] = _log_rows(in_range)
    return result


def session_usage(now_ms: int | None = None) -> dict[str, dict[str, Any]]:
    """Per-session token / cost totals keyed by the discover_* task id.

    Keys are ``session:{tool}:{session_id}`` so the GUI can join these onto the
    session cards directly. Built from the same cached records as the 统计 view.
    """
    now_ms = now_ms if now_ms is not None else int(datetime.now().timestamp() * 1000)
    pricing = load_pricing()
    records = _load_records(_default_since(now_ms), pricing)

    out: dict[str, dict[str, Any]] = {}
    latest_ts: dict[str, int] = {}
    for rec in records:
        sid = rec.get("sessionId")
        if not sid:
            continue
        key = f"session:{rec['providerKey']}:{sid}"
        agg = out.get(key)
        if agg is None:
            agg = out[key] = {
                "tokens": 0, "input": 0, "output": 0,
                "cacheWrite": 0, "cacheRead": 0, "cost": 0.0, "requests": 0,
                "context": 0,
            }
        agg["tokens"] += _tokens_of(rec)
        agg["input"] += rec["input"]
        agg["output"] += rec["output"]
        agg["cacheWrite"] += rec["cacheWrite"]
        agg["cacheRead"] += rec["cacheRead"]
        agg["cost"] += rec["cost"]
        agg["requests"] += 1
        # `context` = the latest request's footprint (input + both cache sides + output),
        # which tracks the session's *current* context-window size — what Claude Code's
        # meter shows. The cumulative `tokens` instead re-counts the cached prefix that
        # every turn re-reads, so a 90k-context session sums to ~686k across a dozen
        # turns; the card shows this `context` so the two line up. Latest (not peak) so a
        # /compact that shrinks the window is reflected, matching Claude Code.
        ts = int(rec.get("ts") or 0)
        if ts >= latest_ts.get(key, -1):
            latest_ts[key] = ts
            agg["context"] = rec["input"] + rec["cacheRead"] + rec["cacheWrite"] + rec["output"]
    for agg in out.values():
        agg["cost"] = round(agg["cost"], 4)
    return out
