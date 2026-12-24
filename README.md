# ai-token-burn

A token **burn-rate graph** for your GitHub profile — like the contribution calendar,
but for your **Claude Code** and **Codex** usage: total tokens, daily average, sessions,
messages, active days, streaks, peak hour, favorite model, token types, per-model totals
and a daily heatmap, for each tool and for both together.

> **Why local?** Your real usage lives only in local logs. Claude Code (Max/Pro) and
> Codex (ChatGPT) bill via subscription, and the Anthropic/OpenAI *usage APIs* only
> report API-key-billed usage — so a cloud job would render a graph of ~zero. The data
> has to originate from your machine.

## What it reads

| Tool | Source |
|------|--------|
| Claude Code | `<env>/projects/**/*.jsonl` (incl. `subagents/agent-*.jsonl`) |
| Codex | `<env>/{sessions,archived_sessions}/**/rollout-*.jsonl` and `.jsonl.zst` |

The environments are listed in `tools/publish.sh` (`CLAUDE_DIRS`, `CODEX_DIRS`): add a new
one there, or its usage is missing from the graph. Codex compresses older rollouts to
`.jsonl.zst`, so reading them needs the `zstd` command (`brew install zstd`).

Output (`data/stats.json`) is **aggregates only** — counts, tokens, dates, model names,
hour buckets. No prompt text, no file paths. Safe to publish.

## Claude Code silently deletes your history (`cleanupPeriodDays`)

Claude Code **prunes local transcripts** on a rolling window set by `cleanupPeriodDays`,
which **defaults to 30 days** — older `~/.claude/projects/**/*.jsonl` files are deleted on
startup. Since subscription usage exists *nowhere else* (not in any API), anything pruned
before you first run this tool is **gone for good**. Codex rotates its rollouts the same
way. That's why a fresh install shows only the last ~month, however long you've really been
using Claude Code.

Two independent things protect you going forward:

1. **The graph** — `collect.py` **accumulates** (`accumulate.py`): each run merges with the
   previously published `stats.json` (union of days; the higher-token row per day wins), so
   once a day is captured it is never lost, even after its transcript is pruned. Run it at
   least once per retention window — the daily launchd job does — and the dashboard only
   ever grows.
2. **The raw transcripts** — if you want the actual conversations kept on disk (to re-read
   or search later), raise the limit in `~/.claude/settings.json`:

   ```json
   { "cleanupPeriodDays": 365 }
   ```

   Disk heads-up: heavy use writes on the order of **~20 MB/day (~7 GB/year)** of Claude
   transcripts, so pick a window that fits your disk rather than an unbounded one.

## How tokens are counted

`burn.py` produces every published number.

- **All token types**: input, output, cache reads and cache writes. In agent work almost
  all volume is cache reads, so a total without them says little about real usage. The
  "Token types" panel shows the split.
- **Each Claude response once**: Claude Code writes one response as several lines that
  repeat the same usage, and resumed sessions copy earlier responses. Lines are grouped
  by message id across all files.
- **Codex by increase**: its counter is cumulative per session, so each event adds only
  the growth. A subagent can start from its parent's total and a counter can restart from
  zero inside a session; both are handled, so inherited tokens are not counted again.
- **Dated by use**: tokens belong to the local day they were spent on. A session belongs
  to the day it started.
- **Subagents** are stored apart from main sessions. The toggle changes tokens, models,
  sessions and messages, for both tools.

Days whose logs were deleted before December 2026 keep their old rows: input + output
only, with Claude responses added up line by line. The dashboard shows them as "Not split".
July and August 2026 logs survive only in part, so the real totals for those months are
higher than shown.

### Difference from the Claude app

The app's `/stats` leaves out cache tokens and adds up every transcript line, so its
numbers do not match this dashboard. `engine.compute_claude()` still reproduces the app's
method, and this script compares it with the installed app:

```bash
python3 tools/verify_against_app.py   # needs macOS + Claude.app + Node
```

## Usage

```bash
python3 collect.py                 # -> data/stats.json (Claude + Codex), accumulating
python3 collect.py --fresh         # full recompute, ignore the prior snapshot
python3 render_hero.py             # -> assets/overview-{light,dark}.svg
./tools/publish.sh                 # collect -> render -> commit locally (DRY_RUN=1 to preview)
PUSH=1 ./tools/publish.sh          # ... and publish to origin/master
```

A launchd agent (`tools/com.turbokach.aitokenburn.plist`) runs `publish.sh` daily.
The daily run **commits locally and does not push** — it exists so accumulation keeps
running inside the retention window; publishing is the explicit `PUSH=1` run.

## Themes

The dashboard and the README hero share one set of named color themes in
`themes/<id>.json`. Each theme defines a **light + dark** appearance; the web
dashboard switches between them automatically via `prefers-color-scheme`, and the
hero is rendered to both `assets/overview-light.svg` and `assets/overview-dark.svg`.

Built-in themes: **`monospace`** (the active default) and **`ember`**.

To switch theme, regenerate the two outputs that bake it in:

```bash
python3 themes.py --theme ember        # -> docs/themes.css (dashboard CSS variables)
python3 render_hero.py --theme ember   # -> assets/overview-{light,dark}.svg
```

Both renderers read `DEFAULT_THEME` in `themes.py` (currently `monospace`) when no
`--theme` is given — change that constant to make a theme the permanent default so
the daily publish job picks it up without flags.

To add your own theme, drop a `themes/<id>.json` beside `ember.json` with the same
shape — `{id, label, look?, light: {...}, dark: {...}}` — then point the commands
above at your new `<id>`.

## Roadmap

- [x] Validated Claude engine + Codex aggregator → `stats.json`
- [x] Verify-against-installed-app self-test
- [x] Cross-run accumulation so the graph survives log pruning (`accumulate.py`)
- [x] Static hero SVG (combined Claude + Codex: tiles + burn heatmap + split bar), light/dark
- [x] GitHub Pages dashboard: tabs (Claude ⇄ Codex) + All/30d/7d + Overview/Models + subagent toggle
- [x] launchd job: daily `collect.py` → `render_hero.py` → commit + push
- [Live dashboard →](https://turbokach.github.io/ai-token-burn/)
