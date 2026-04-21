#!/usr/bin/env python3
"""
Posts Claude Code plan-usage to Microsoft Teams via an incoming webhook.

Data source priority:
1. ~/.claude/cache/usage.json — written by the statusLine hook during interactive
   sessions; contains used_percentage for each limit window. This is the only
   source of ground-truth percentages.
2. PTY fallback — if the cache is stale/missing, spawn Claude in a pseudo-TTY
   and send one message, which fires the statusLine hook and populates the cache.
3. `claude -p --output-format stream-json --verbose` — last resort; emits a
   rate_limit_event with resetsAt + status (only the 5-hour window, no %).

Configuration (environment variables):
  TEAMS_WEBHOOK_URL  — required. Power Automate / Teams incoming-webhook URL.
  REPORT_AUTHOR      — optional. Name shown in the card title, e.g. "Jane Doe".
                       Defaults to the Unix account's full name, else $USER.

The statusLine hook (capture_claude_usage.sh) must be configured in
~/.claude/settings.json to populate the cache during interactive sessions:

    "statusLine": {
      "type": "command",
      "command": "/absolute/path/to/capture_claude_usage.sh"
    }
"""
import json
import os
import pwd
import subprocess
import sys
from datetime import datetime, timezone

CACHE_PATH = os.path.expanduser("~/.claude/cache/usage.json")
TEAMS_WEBHOOK_URL = os.environ.get("TEAMS_WEBHOOK_URL", "")


def default_author() -> str:
    try:
        gecos = pwd.getpwuid(os.getuid()).pw_gecos.split(",", 1)[0].strip()
        if gecos:
            return gecos
    except (KeyError, OSError):
        pass
    return os.environ.get("USER") or "Claude Code user"


AUTHOR = os.environ.get("REPORT_AUTHOR") or default_author()

LIMIT_LABELS = {
    "five_hour":        "5-hour limit",
    "seven_day":        "Weekly · all models",
    "seven_day_opus":   "Weekly · Claude Opus",
    "seven_day_sonnet": "Weekly · Sonnet only",
}

WINDOW_SECONDS = {
    "five_hour":        5 * 3600,
    "seven_day":        7 * 86400,
    "seven_day_opus":   7 * 86400,
    "seven_day_sonnet": 7 * 86400,
}


def format_reset(epoch_seconds) -> str:
    if not epoch_seconds:
        return ""
    now = datetime.now(timezone.utc).timestamp()
    delta = int(epoch_seconds) - int(now)
    if delta <= 0:
        return "reset"
    days, rem = divmod(delta, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:   return f"resets in {days}d {hours}h"
    if hours:  return f"resets in {hours}h {minutes}m"
    return f"resets in {minutes}m"


def load_cache() -> dict | None:
    """Return cached snapshot if it has at least one rate_limit with a percentage."""
    try:
        with open(CACHE_PATH) as f:
            data = json.load(f)
        rl = data.get("rate_limits") or {}
        if any(
            isinstance(v, dict) and v.get("used_percentage") is not None
            for v in rl.values()
        ):
            return data
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return None


def refresh_cache_via_pty() -> bool:
    """Spawn Claude in a pseudo-TTY so the statusLine hook fires with rate_limits.

    The statusLine hook only fires in interactive (TTY) mode. Sending one short
    message via pty makes Claude produce a real API response, which in turn
    populates rate_limits in the hook's stdin JSON.
    """
    import pty, select, signal, time
    master_fd = None
    proc = None
    try:
        master_fd, slave_fd = pty.openpty()
        proc = subprocess.Popen(
            ["claude", "--dangerously-skip-permissions"],
            stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
            close_fds=True,
        )
        os.close(slave_fd)

        def _drain(timeout):
            deadline = time.time() + timeout
            while time.time() < deadline:
                r, _, _ = select.select([master_fd], [], [], 0.2)
                if not r:
                    continue
                try:
                    if not os.read(master_fd, 4096):
                        break
                except OSError:
                    break

        _drain(6)                   # wait for startup prompt
        os.write(master_fd, b"hi\r")
        _drain(25)                  # wait for API response + hook write
    except Exception:
        pass
    finally:
        if proc is not None:
            try:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            except Exception:
                pass
        if master_fd is not None:
            try:
                os.close(master_fd)
            except OSError:
                pass

    return load_cache() is not None


def fetch_live_events() -> list[dict]:
    """Run claude -p headlessly; only yields the five_hour event (weekly unavailable)."""
    try:
        result = subprocess.run(
            ["claude", "-p", "x", "--output-format", "stream-json", "--verbose",
             "--no-session-persistence"],
            capture_output=True, text=True, timeout=60
        )
        events = []
        for line in (result.stdout + result.stderr).splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if obj.get("type") == "rate_limit_event":
                    events.append(obj["rate_limit_info"])
            except (json.JSONDecodeError, KeyError):
                pass
        return events
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []


def build_facts_from_cache(rate_limits: dict) -> list:
    facts = []
    for key, label in LIMIT_LABELS.items():
        entry = rate_limits.get(key)
        if not isinstance(entry, dict):
            continue
        pct = entry.get("used_percentage")
        resets = format_reset(entry.get("resets_at"))
        if pct is None:
            continue
        value = f"{pct:.0f}%"
        if resets:
            value += f" — {resets}"
        facts.append({"name": label, "value": value})
    return facts


def build_facts_from_events(events: list[dict]) -> list:
    """Build facts from headless rate_limit_events (no percentages available)."""
    facts = []
    seen = set()
    for info in events:
        rt = info.get("rateLimitType", "")
        if rt in seen:
            continue
        seen.add(rt)
        label = LIMIT_LABELS.get(rt, rt)
        status = info.get("status", "unknown")
        resets_at = info.get("resetsAt")
        reset_str = format_reset(resets_at)

        window = WINDOW_SECONDS.get(rt)
        if window and resets_at:
            now = datetime.now(timezone.utc).timestamp()
            elapsed = window - (resets_at - now)
            pct = max(0, min(100, elapsed / window * 100))
            value = f"~{pct:.0f}% elapsed (time-based est.)"
        else:
            value = status

        if reset_str:
            value += f" — {reset_str}"
        facts.append({"name": label, "value": value})
    return facts


def build_card(facts: list, source: str) -> dict:
    now = datetime.now().astimezone()
    stamp = now.strftime("%A, %B %-d, %Y — %H:%M %Z")
    subtitle = f"{stamp} · {source}"

    if not facts:
        facts = [{"name": "Status", "value": "No usage data available"}]

    adaptive_facts = [{"title": r["name"], "value": r["value"]} for r in facts]

    return {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": [
                    {"type": "TextBlock", "size": "Medium", "weight": "Bolder",
                     "text": f"Claude Code plan usage — {AUTHOR}"},
                    {"type": "TextBlock", "spacing": "None", "isSubtle": True,
                     "wrap": True, "text": subtitle},
                    {"type": "FactSet", "facts": adaptive_facts},
                ],
            },
        }],
    }


def post_to_teams(payload: dict) -> None:
    import urllib.request
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        TEAMS_WEBHOOK_URL,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        if resp.status not in (200, 202):
            raise RuntimeError(f"Teams webhook returned {resp.status}")


def main() -> None:
    if not TEAMS_WEBHOOK_URL:
        sys.exit("ERROR: TEAMS_WEBHOOK_URL environment variable is not set")

    snapshot = load_cache()
    if not snapshot:
        refresh_cache_via_pty()
        snapshot = load_cache()

    if snapshot:
        facts = build_facts_from_cache(snapshot.get("rate_limits", {}))
        source = "from interactive session cache"
    else:
        events = fetch_live_events()
        facts = build_facts_from_events(events)
        source = "live headless probe (time-based est. — run Claude Code interactively for exact %)"

    card = build_card(facts, source)
    post_to_teams(card)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = card["attachments"][0]["content"]["body"][2]["facts"]
    summary = "; ".join(f"{r['title']}: {r['value']}" for r in rows)
    print(f"[{ts}] Posted to Teams ({AUTHOR}) — {summary}")


if __name__ == "__main__":
    main()
