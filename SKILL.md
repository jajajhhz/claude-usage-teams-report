---
name: claude-usage-teams-report
description: Install and wire up a daily Claude Code plan-usage report that posts to a Microsoft Teams channel via an incoming webhook. Installs a statusLine hook into the user's Claude Code config so that each interactive turn caches the rate_limits JSON to ~/.claude/cache/usage.json, and schedules a small Python reporter that reads the cache (falling back to a headless PTY spawn if stale) and posts an Adaptive Card showing the 5-hour and weekly (all-models / Opus / Sonnet) usage percentages. Trigger whenever the user asks to set up, install, schedule, or share the "daily Claude usage report", "Claude plan-usage Teams bot", "Claude Code usage to Teams", or any variant that combines Claude Code quota visibility with Microsoft Teams / Power Automate.
---

# Claude Code usage → Microsoft Teams

Installs a small two-part automation that posts a Claude Code plan-usage summary (5-hour + weekly windows) to a Microsoft Teams channel on a schedule.

## Mental model

Claude Code exposes `used_percentage` for each limit window **only** through the `statusLine` hook — an interactive-mode hook that receives the session JSON on stdin every turn. The `rate_limits` field there is the only ground-truth source of real percentages. The API, `/usage` command output, and headless `claude -p` mode do **not** expose percentages (headless mode only emits a `rate_limit_event` for the 5-hour window with a status + resetsAt, no number).

So the automation has two pieces:

1. **`capture_claude_usage.sh`** — a statusLine hook. Runs inside every interactive Claude Code turn, receives the JSON on stdin, and atomically writes it to `~/.claude/cache/usage.json`. Prints nothing (hook is invisible to the user).
2. **`daily_usage_report.py`** — the reporter. Reads the cache, formats an Adaptive Card, posts it to a Teams incoming webhook. If the cache is stale/missing, it spawns `claude` in a pseudo-TTY, sends one short message, which fires the statusLine hook and repopulates the cache. If even the PTY path fails, it falls back to a `claude -p` stream-json probe for a time-based estimate on the 5-hour window.

The reporter is meant to be scheduled (cron, launchd, systemd timer, GitHub Actions, etc.) — the skill itself just wires the pieces up and confirms one manual end-to-end post.

## Prerequisites — confirm before touching anything

- [ ] `claude` CLI installed, logged in with an active Claude plan (the user has run an interactive session at least once).
- [ ] A Microsoft Teams incoming-webhook URL. Teams deprecated the legacy Office 365 connector; the current path is **Power Automate → "When a Teams webhook request is received" → "Post adaptive card in a chat or channel"**. Ask the operator for the HTTP POST URL the flow exposes.
- [ ] Python 3.10+ on PATH (`python3 --version`).
- [ ] The operator's preferred **display name** for the card title, e.g. `"Jane Doe"`. Defaults to the Unix account's GECOS full-name → `$USER` if unset.

Never hardcode the webhook URL or the display name into the scripts. Both are passed as environment variables at run time.

## Install

**1. Copy the two scripts into the operator's Claude config.** Default install location is `~/.claude/scripts/` (a sibling of `~/.claude/settings.json`). The operator may prefer a different path — whatever they choose, use the **absolute** path in the statusLine config.

```sh
mkdir -p ~/.claude/scripts
cp scripts/capture_claude_usage.sh  ~/.claude/scripts/capture_claude_usage.sh
cp scripts/daily_usage_report.py    ~/.claude/scripts/daily_usage_report.py
chmod +x ~/.claude/scripts/capture_claude_usage.sh ~/.claude/scripts/daily_usage_report.py
```

**2. Wire the statusLine hook into `~/.claude/settings.json`.** Merge (don't overwrite — the operator likely has other settings):

```json
{
  "statusLine": {
    "type": "command",
    "command": "/absolute/path/to/home/.claude/scripts/capture_claude_usage.sh"
  }
}
```

`$HOME` and `~` are **not** expanded here — use the absolute path. On macOS this is typically `/Users/<name>/.claude/...`, on Linux `/home/<name>/.claude/...`.

**3. Prime the cache once.** Have the operator run any interactive Claude Code session (`claude` in a terminal, send one message, exit). Then confirm:

```sh
jq '.rate_limits | keys' ~/.claude/cache/usage.json
```

Expect at least `["five_hour", "seven_day"]`. If the file doesn't exist after the session, the hook didn't fire — re-check step 2 (absolute path, no `~`, executable bit set).

**4. Do a manual end-to-end post.**

```sh
TEAMS_WEBHOOK_URL='https://…/paths/invoke?…' \
REPORT_AUTHOR='Jane Doe' \
python3 ~/.claude/scripts/daily_usage_report.py
```

Expect a single line like:

```
[2026-04-21T02:18:02Z] Posted to Teams (Jane Doe) — 5-hour limit: 5% — resets in 4h 42m; Weekly · all models: 37% — resets in 3d 7h
```

…and a card to land in the Teams channel. If it fails with `TEAMS_WEBHOOK_URL environment variable is not set`, the shell didn't export the URL — on most shells the `VAR=… cmd` single-line form works only when the URL has no unquoted `&`, `?`, or `$`; use single-quotes around the whole URL as shown above.

**5. Schedule it.** The reporter is designed to be scheduled externally; the skill does not impose a scheduler. Common choices:

- **macOS launchd** — a plist at `~/Library/LaunchAgents/com.<org>.claude-usage-report.plist` with `StartCalendarInterval`. Remember to set `EnvironmentVariables` for `TEAMS_WEBHOOK_URL` and `REPORT_AUTHOR` — launchd agents don't inherit the login shell's env.
- **Linux cron** — an entry in `crontab -e`. Source a small env file (`. ~/.claude/scripts/.env`) in the crontab line, since cron runs with a nearly-empty env.
- **systemd user timer** — `~/.config/systemd/user/claude-usage-report.{service,timer}`. Use `EnvironmentFile=`.
- **GitHub Actions** — only if the operator is willing to expose a Claude login to a runner (rare; most won't).

Ask the operator which they want before writing scheduler config.

## Configuration

| Env var | Required | Description |
|---|---|---|
| `TEAMS_WEBHOOK_URL` | yes | The full Power Automate / Teams incoming-webhook URL. Treat as a secret — anyone with it can post to the channel. |
| `REPORT_AUTHOR` | no | Display name for the card title, e.g. `"Jane Doe"`. Defaults to the Unix account's full name (GECOS) → `$USER`. |

No other configuration. The cache path (`~/.claude/cache/usage.json`) and the script paths are not configurable — that's deliberate, to keep the statusLine hook and the reporter pointing at the same file.

## Gotchas

- **The statusLine hook fires only in interactive TTY mode.** `claude -p …` (headless) will not write to the cache. This is a Claude Code design choice, not a bug. The reporter's PTY fallback exists precisely to work around it when running from cron/launchd.
- **Absolute paths in `settings.json`.** `~` and `$HOME` are not expanded in the statusLine command field. Use `/Users/<name>/…` or `/home/<name>/…` literally.
- **Power Automate webhook URLs contain `&` and `?`.** Always single-quote the URL in shell config, plists, and cron lines — unquoted `&` will background the process and chop the URL in half.
- **Cache staleness doesn't cause stale posts.** The reporter checks the cache and, if it lacks usable percentages, triggers a PTY refresh before posting. So if the operator hasn't used Claude in a week, the scheduled post will still be accurate — it just takes ~40s longer on that run.
- **`claude --dangerously-skip-permissions`** is used by the PTY fallback so the spawned session doesn't block on permission prompts. This is safe because we only send `"hi"` and immediately SIGTERM; no tools get a chance to run. If the operator objects, there is no clean alternative — the flag is necessary for unattended refresh.
- **Secrets in cron lines.** If you put `TEAMS_WEBHOOK_URL=…` directly in crontab, it ends up in `/var/spool/cron`. Prefer `EnvironmentFile=` (systemd) / `EnvironmentVariables` (launchd) / a sourced `.env` with `chmod 600`.

## What this skill does NOT do

- It does not install a scheduler. Pick one with the operator and write the config for their specific scheduler after the manual post works.
- It does not set up the Teams side. The operator creates the Power Automate flow and hands you the URL.
- It does not track historical usage over time. Each post is a point-in-time snapshot. If historical tracking is wanted, append each run's JSON to a log file before posting — that's an easy extension but out of scope here.
