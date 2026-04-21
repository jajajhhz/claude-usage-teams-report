# claude-usage-teams-report

A [Claude Code skill](https://docs.claude.com/en/docs/claude-code/skills) that installs a scheduled Claude Code plan-usage report and posts it to a Microsoft Teams channel via an incoming webhook.

Each run posts an Adaptive Card with the real `used_percentage` values (not time-based estimates) for the 5-hour limit and the weekly windows (all-models / Opus / Sonnet), plus their reset timers:

> **Claude Code plan usage — Jane Doe**
> Tuesday, April 21, 2026 — 10:24 CEST · from interactive session cache
>
> | | |
> |---|---|
> | 5-hour limit | 6% — resets in 4h 35m |
> | Weekly · all models | 37% — resets in 3d 7h |

## How it works

Claude Code exposes `used_percentage` for each limit window **only** through the `statusLine` hook — an interactive-mode hook that receives the session JSON on stdin every turn. The API, `/usage` command output, and headless `claude -p` mode do **not** expose percentages (headless mode only emits a `rate_limit_event` for the 5-hour window with a status + resetsAt, no number).

So this is a two-part automation:

1. **`scripts/capture_claude_usage.sh`** — a statusLine hook. Runs inside every interactive Claude Code turn, receives the JSON on stdin, and atomically writes it to `~/.claude/cache/usage.json`.
2. **`scripts/daily_usage_report.py`** — the reporter. Reads the cache, formats an Adaptive Card, posts it to a Teams incoming webhook. If the cache is stale/missing, it spawns `claude` in a pseudo-TTY and sends one short message, which fires the statusLine hook and repopulates the cache. This makes the unattended cron/launchd path work even if the operator hasn't used Claude interactively that day.

## Install

See [`SKILL.md`](./SKILL.md) for the full step-by-step. Short version:

```sh
# 1. Drop the scripts into your Claude config
mkdir -p ~/.claude/scripts
cp scripts/*.sh scripts/*.py ~/.claude/scripts/
chmod +x ~/.claude/scripts/capture_claude_usage.sh ~/.claude/scripts/daily_usage_report.py

# 2. Wire the statusLine hook — merge into ~/.claude/settings.json
#    (use an absolute path — $HOME/~ are NOT expanded here)
#    "statusLine": {"type": "command", "command": "/Users/you/.claude/scripts/capture_claude_usage.sh"}

# 3. Prime the cache — run any interactive claude session once, then
jq '.rate_limits | keys' ~/.claude/cache/usage.json

# 4. Manual end-to-end post
TEAMS_WEBHOOK_URL='https://…/paths/invoke?…' \
REPORT_AUTHOR='Jane Doe' \
python3 ~/.claude/scripts/daily_usage_report.py
```

Schedule it with launchd (macOS), cron / systemd user timer (Linux), or whatever else. This repo deliberately does not ship a scheduler config.

## Configuration

| Env var | Required | Description |
|---|---|---|
| `TEAMS_WEBHOOK_URL` | yes | Power Automate / Teams incoming-webhook URL. Treat as a secret. |
| `REPORT_AUTHOR` | no | Display name in the card title, e.g. `"Jane Doe"`. Defaults to the Unix account's full name (GECOS) → `$USER`. |

## Using as a Claude Code skill

Symlink (or copy) into your Claude Code skills directory so Claude itself can run the installer for you:

```sh
git clone https://github.com/jajajhhz/claude-usage-teams-report.git \
  ~/.claude/skills/claude-usage-teams-report
```

Then in any Claude Code session: *"set up the Claude usage Teams report"* — Claude picks up `SKILL.md` and walks through the install.

## License

MIT.
