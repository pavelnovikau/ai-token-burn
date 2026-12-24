#!/usr/bin/env python3
"""Accumulate usage stats across runs so the burn graph never shrinks.

Claude Code prunes local transcripts (`cleanupPeriodDays`, default 30) and Codex
rotates its rollouts, so engine.compute_*() over the *live* logs only ever covers
a rolling recent window. collect.py recomputes that window each run; this module
merges it with the previously published stats.json so a day we have already
captured is retained even after its raw transcript is deleted.

Merge rule (per tool):
- daily[]: union by date, keeping the row with the larger `tokens`. A past day is
  immutable once it ends, so a partially-pruned recompute is smaller and the
  retained snapshot wins; today's row is still growing, so the fresh row wins.
  Session and message counts keep the larger value of the two rows: Codex drops
  message events when it compacts an old rollout, while its token totals survive.
  Exception: see _merge_day for rows in the old format.
- overview and models are re-derived from the merged daily[].
- hourCounts is not present in daily[], so it is max-merged per hour.

Rows without `use` come from before December 2026, when only input + output was stored and
Claude responses were added up line by line. They stay only for days whose logs are gone.
"""
from __future__ import annotations

from datetime import date, timedelta


def _streaks(dates: list[str], today: date) -> tuple[int, int]:
    """(current, longest) consecutive-day runs; current ends at `today`."""
    if not dates:
        return 0, 0
    days = sorted(date.fromisoformat(d) for d in dates)
    longest = run = 1
    for prev, cur in zip(days, days[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        longest = max(longest, run)
    # Current streak stays alive through today and only breaks after a whole
    # idle day, so anchor at the most recent active day when it is today or
    # yesterday (mirrors engine._streaks).
    dset = set(days)
    cur, last = 0, days[-1]
    if (today - last).days <= 1:
        d = last
        while d in dset:
            cur += 1
            d -= timedelta(days=1)
    return cur, longest


def _models(daily):
    """Per-model totals over all days; the type split covers rows that carry `use`."""
    rows: dict[str, dict] = {}
    fields = ("in", "out", "cacheRead", "cacheCreation")
    for d in daily:
        for m, v in d["byModel"].items():
            r = rows.setdefault(m, {"model": m, **dict.fromkeys(fields, 0), "total": 0})
            r["total"] += v
        for part in (d.get("use", {}), d.get("subUse", {})):
            for m, vec in part.items():
                for k, x in zip(fields, vec):
                    rows[m][k] += x
    grand = sum(r["total"] for r in rows.values())
    for r in rows.values():
        r["pct"] = round(100 * r["total"] / grand, 1) if grand else 0.0
    return sorted(rows.values(), key=lambda r: (-r["total"], r["model"]))


def _merge_day(old: dict, fresh: dict) -> dict:
    """One day seen by two runs. Logs get deleted over time, so the fuller row wins.

    Rows without `use` predate burn.py: input + output only, repeated lines and inherited
    subagent totals counted again. Where the logs of such a day are still complete, the
    fresh row replaces it even if its total is lower."""
    count = lambda d: d["sessions"] + d.get("subSessions", 0)
    if "use" not in old and "use" in fresh and count(fresh) >= count(old):
        return fresh
    row = dict(fresh if fresh["tokens"] >= old["tokens"] else old)
    for k in ("sessions", "messages", "subSessions", "subMessages"):
        if k in fresh or k in old:
            row[k] = max(fresh.get(k, 0), old.get(k, 0))
    return row


def _merge_tool(old_t, fresh_t, today: date):
    old_t = old_t or {"daily": [], "overview": {}, "hourCounts": {}}

    # 1. daily union
    by_date = {d["date"]: d for d in old_t.get("daily", [])}
    for d in fresh_t["daily"]:
        cur = by_date.get(d["date"])
        by_date[d["date"]] = _merge_day(cur, d) if cur else d
    daily = [by_date[k] for k in sorted(by_date)]

    # 2. re-derive overview from the merged daily
    models = _models(daily)
    total = sum(d["tokens"] for d in daily)
    fav = models[0]["model"] if models else None
    cur_streak, long_streak = _streaks([d["date"] for d in daily], today)
    fo, fr = old_t["overview"], fresh_t["overview"]
    firsts = [x for x in (fo.get("firstSessionDate"), fr.get("firstSessionDate")) if x]
    lasts = [x for x in (fo.get("lastSessionDate"), fr.get("lastSessionDate")) if x]

    # 3. hourCounts max-merge -> peak hour (histogram is relative, so max never shrinks)
    hours = {str(h): int(c) for h, c in old_t.get("hourCounts", {}).items()}
    for h, c in fresh_t.get("hourCounts", {}).items():
        hours[str(h)] = max(hours.get(str(h), 0), int(c))
    peak = max(hours, key=lambda h: (hours[h], -int(h))) if hours else None

    merged = {
        "tool": fresh_t["tool"],
        "overview": {
            "sessions": sum(d["sessions"] for d in daily),
            "messages": sum(d["messages"] for d in daily),
            "totalTokens": total,
            "activeDays": len(daily),
            "peakHour": int(peak) if peak is not None else None,
            "favoriteModel": fav,
            "firstSessionDate": min(firsts) if firsts else None,
            "lastSessionDate": max(lasts) if lasts else None,
            "currentStreak": cur_streak,
            "longestStreak": long_streak,
        },
        "models": models,
        "daily": daily,
        "hourCounts": hours,
    }
    return merged


def merge_stats(old: dict | None, fresh: dict, today: date) -> dict:
    """Merge a freshly-computed stats dict with the previously published one.

    `today` anchors the recomputed current-streak (use the machine's local date,
    matching the collector's local-TZ behaviour)."""
    old = old or {}
    return {
        "generatedAt": fresh["generatedAt"],
        "tzOffsetMinutes": fresh.get("tzOffsetMinutes"),
        "claude": _merge_tool(old.get("claude"), fresh["claude"], today),
        "codex": _merge_tool(old.get("codex"), fresh["codex"], today),
    }
