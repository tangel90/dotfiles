#!/usr/bin/env python3
"""UserPromptSubmit hook: tell a repo lead to suggest /clear once its context
is large (wired in settings.json for every session; acts for leads only).

A lead re-reads its whole conversation on every call, so a lead that runs for
days without a clear costs several times what a fresh one does. repo-lead.md
asks for a clear point, but the lead can't see its own context size. This
hook reads it from the transcript and, above the threshold, adds one line of
context asking the lead to suggest a /clear.

Which sessions: only those whose hook input has agent_type in LEAD_AGENTS.
Claude Code sets agent_type to the --agent name (`ha ... --agent repo-lead`);
workers get their own role's name, plain sessions none. Sprint leads are left
out: they run sprint/hooks/lead-context.py, with its own handoff at 50%.

Context size: the newest main-thread assistant message's usage in the
transcript (input + cache read + cache creation), read from the file's tail.
A compact_boundary newer than any such message means no size yet: the usage
before a /compact is no longer the context.

How often: once when the context first passes the threshold, then again each
time it passes another STEP tokens (150k, 200k, 250k ...). The last level
warned is kept per session in STATE; dropping below the threshold (after a
/clear or a compaction) resets it.

Settings: CLAUDE_LEAD_CTX_WARN (threshold, tokens, default 150000) and
CLAUDE_LEAD_CTX_STEP (repeat step, default 50000).

Never fails the prompt: any error prints nothing and exits 0.
"""
import json
import os
import sys
from pathlib import Path

LEAD_AGENTS = {"repo-lead"}
THRESHOLD_DEFAULT = 150_000
STEP_DEFAULT = 50_000
TAILS = (256 * 1024, 4 * 1024 * 1024)  # bytes read from the end, second try larger
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "claude-lead-ctx"


def setting(name, default):
    try:
        value = int(os.environ.get(name, ""))
        return value if value > 0 else default
    except ValueError:
        return default


def last_usage(path):
    """Tokens of context in the newest main-thread assistant message, or None."""
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        for tail in TAILS:
            start = max(0, size - tail)
            f.seek(start)
            lines = f.read().splitlines()
            if start:
                lines = lines[1:]  # cut mid-line
            for line in reversed(lines):
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict):
                    continue
                if entry.get("subtype") == "compact_boundary":
                    return None  # usage before a compaction no longer counts
                if entry.get("type") != "assistant" or entry.get("isSidechain"):
                    continue
                message = entry.get("message")
                usage = message.get("usage") if isinstance(message, dict) else None
                if not isinstance(usage, dict):
                    continue
                used = sum(usage.get(k) or 0 for k in
                           ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                if used:  # a synthetic message (API error) has all zeros
                    return used
            if not start:
                return None
    return None


def main():
    data = json.load(sys.stdin)
    if data.get("agent_type") not in LEAD_AGENTS:
        return
    sid, path = data.get("session_id"), data.get("transcript_path")
    if not sid or not path or "/" in sid:
        return
    threshold = setting("CLAUDE_LEAD_CTX_WARN", THRESHOLD_DEFAULT)
    step = setting("CLAUDE_LEAD_CTX_STEP", STEP_DEFAULT)
    used = last_usage(path)
    if used is None:
        return
    state = STATE / sid
    if used < threshold:
        state.unlink(missing_ok=True)
        return
    level = threshold + (used - threshold) // step * step
    try:
        warned = int(state.read_text())
    except (OSError, ValueError):
        warned = 0
    if warned >= level:
        return
    STATE.mkdir(parents=True, exist_ok=True)
    state.write_text(str(level))
    note = (f"This conversation is at {used // 1000}k tokens of context, over {threshold // 1000}k; "
            "every call re-reads all of it. At the next point where no worker reply is pending, "
            "tell the human in one line that the state is in tickets/ and suggest /clear.")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                             "additionalContext": note}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # never fail or block the prompt
        pass
    sys.exit(0)
