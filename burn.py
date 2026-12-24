#!/usr/bin/env python3
"""Real token burn for the published graph: every token type, every response once.

engine.compute_claude() mirrors the Claude app, whose headline leaves out cache tokens and
adds up every transcript line. For agent work that is misleading twice: almost all volume
is cache reads, and Claude Code writes one response as several lines that repeat the same
usage. This module therefore counts input + output + cache reads + cache writes, takes each
response (message id) once across all files, dates tokens by the moment they were used
rather than by session start, and keeps main and subagent usage apart.

Usage vectors are [input, output, cache read, cache write]; input excludes cached tokens.
"""
from __future__ import annotations
import os
from concurrent.futures import ProcessPoolExecutor

from engine import (SYNTHETIC, _CLAUDE_EXTRA_SPLIT, _claude_transcripts, _codex_entries,
                    _codex_rollouts, _int, _local_date_hour, _parse_jsonl)

WORKERS = 4
TOTALS = ("input_tokens", "output_tokens", "cached_input_tokens")


def _day(ts) -> "str | None":
    try:
        return _local_date_hour(ts)[0]
    except (ValueError, TypeError):
        return None


def _claude_file(path: str):
    """(is_sub, start timestamp, messages, {response id: (timestamp, model, usage, is_sub)})."""
    is_sub = f"{os.sep}subagents{os.sep}" in path
    start, messages, responses = None, 0, {}
    for n, e in enumerate(_parse_jsonl(path, _CLAUDE_EXTRA_SPLIT)):
        if e.get("type") not in ("user", "assistant"):
            continue
        # Older versions wrote subagent turns inline, marked isSidechain.
        side = is_sub or bool(e.get("isSidechain"))
        if side == is_sub:
            messages += 1
            start = start or e.get("timestamp")
        msg = e.get("message")
        if e["type"] != "assistant" or not isinstance(msg, dict):
            continue
        u, model = msg.get("usage"), msg.get("model") or "unknown"
        if not isinstance(u, dict) or model == SYNTHETIC:
            continue
        use = [_int(u.get(k)) for k in ("input_tokens", "output_tokens",
                                        "cache_read_input_tokens", "cache_creation_input_tokens")]
        rid = msg.get("id") or e.get("uuid") or f"{path}:{n}"
        seen = responses.get(rid)
        if seen:  # a later line of the same response: usage only grows while streaming
            use = [max(a, b) for a, b in zip(seen[2], use)]
            responses[rid] = (seen[0], seen[1], use, seen[3])
        else:
            responses[rid] = (e.get("timestamp"), model, use, side)
    return is_sub, start, messages, responses


def _codex_file(path: str):
    """(is_sub, start timestamp, messages, {(day, model): usage}). Token counts are
    cumulative per session, so each event contributes its increase over the previous one."""
    start = model = meta = prev = None
    legacy = items = 0
    usage: dict = {}
    for o in _codex_entries(path):
        ts, p = o.get("timestamp"), o.get("payload")
        if start is None and isinstance(ts, str):
            start = ts
        if not isinstance(p, dict):
            continue
        kind, pt = o.get("type"), p.get("type")
        if kind == "session_meta" and meta is None:
            meta = p  # a fork repeats its parent's meta after its own
            model = model or p.get("model")
        elif kind == "turn_context":
            model = p.get("model") or model
        elif kind == "event_msg" and pt in ("user_message", "agent_message"):
            legacy += 1
        elif kind == "event_msg" and pt == "item_completed":
            items += (p.get("item") or {}).get("type") in ("UserMessage", "AgentMessage")
        elif kind == "event_msg" and pt == "token_count":
            info = p.get("info") or {}
            tot = info.get("total_token_usage")
            if not isinstance(tot, dict):
                continue
            cur = [_int(tot.get(k)) for k in TOTALS]
            if prev is None or sum(cur[:2]) < sum(prev[:2]):
                # First event or a counter reset: a subagent can start from its parent's
                # total, so only the last response counts here, not the whole total.
                last = info.get("last_token_usage")
                last = last if isinstance(last, dict) else {}
                prev = [max(c - _int(last.get(k)), 0) for c, k in zip(cur, TOTALS)]
            if sum(cur[:2]) == sum(prev[:2]):
                continue
            inp, out, cached = (max(a - b, 0) for a, b in zip(cur, prev))
            prev, day = cur, _day(ts)
            if day:
                v = usage.setdefault((day, model or "unknown"), [0, 0, 0, 0])
                for i, x in enumerate((max(inp - cached, 0), out, cached)):
                    v[i] += x
    source = (meta or {}).get("source")
    is_sub = (isinstance(source, dict) and "subagent" in source) or (meta or {}).get("thread_source") == "subagent"
    return is_sub, start, max(legacy, items), usage


class _Days:
    """Collects sessions and usage per day into the published row format."""

    def __init__(self, tool: str):
        self.tool, self.rows, self.hours, self.first, self.last = tool, {}, {}, None, None

    def _row(self, day):
        return self.rows.setdefault(day, {"date": day, "sessions": 0, "messages": 0, "subSessions": 0,
                                          "subMessages": 0, "use": {}, "subUse": {}})

    def session(self, is_sub, start, messages):
        try:
            day, hour = _local_date_hour(start)
        except (ValueError, TypeError):
            return
        if not messages:
            return
        row = self._row(day)
        row["subSessions" if is_sub else "sessions"] += 1
        row["subMessages" if is_sub else "messages"] += messages
        if not is_sub:
            self.hours[hour] = self.hours.get(hour, 0) + 1
            self.first = min(self.first or start, start)
            self.last = max(self.last or start, start)

    def use(self, day, model, vector, is_sub):
        if day and any(vector):
            v = self._row(day)["subUse" if is_sub else "use"].setdefault(model, [0, 0, 0, 0])
            for i, x in enumerate(vector):
                v[i] += x

    def result(self) -> dict:
        daily = []
        for day in sorted(self.rows):
            r, by_model = self.rows[day], {}
            for part in (r["use"], r["subUse"]):
                for m, v in part.items():
                    by_model[m] = by_model.get(m, 0) + sum(v)
            r["byModel"], r["tokens"] = by_model, sum(by_model.values())
            r["subTokens"] = sum(sum(v) for v in r["subUse"].values())
            daily.append(r)
        return {"tool": self.tool, "daily": daily,
                "hourCounts": {str(h): c for h, c in sorted(self.hours.items())},
                "overview": {"firstSessionDate": self.first, "lastSessionDate": self.last}}


def _dirs(raw: str) -> list[str]:
    return [os.path.expanduser(p.strip()) for p in raw.split(",") if p.strip()]


def compute_claude(raw: "str | None" = None) -> dict:
    files: dict[str, str] = {}
    for d in _dirs(raw or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"):
        for p in _claude_transcripts(os.path.join(d, "projects")):
            files.setdefault(os.path.basename(p), p)  # a transcript copied between environments
    days, responses = _Days("claude"), {}
    with ProcessPoolExecutor(WORKERS) as pool:
        for is_sub, start, messages, found in pool.map(_claude_file, files.values(), chunksize=8):
            days.session(is_sub, start, messages)
            for rid, r in found.items():  # resumed sessions repeat earlier responses
                o = responses.get(rid)
                responses[rid] = r if o is None else (
                    min(o[0] or "9", r[0] or "9"), o[1], [max(a, b) for a, b in zip(o[2], r[2])], o[3] and r[3])
    for ts, model, use, is_sub in responses.values():
        days.use(_day(ts), model, use, is_sub)
    return days.result()


def compute_codex(raw: "str | None" = None) -> dict:
    paths = _codex_rollouts(_dirs(raw or os.environ.get("CODEX_HOME") or "~/.codex"))
    days = _Days("codex")
    with ProcessPoolExecutor(WORKERS) as pool:
        for is_sub, start, messages, usage in pool.map(_codex_file, paths, chunksize=8):
            days.session(is_sub, start, messages)
            for (day, model), v in usage.items():
                days.use(day, model, v, is_sub)
    return days.result()
