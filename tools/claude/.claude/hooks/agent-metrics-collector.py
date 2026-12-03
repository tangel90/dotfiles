#!/usr/bin/env python3
# Copied from agent-metrics (src/agent_metrics/collector.py @ 7e3d66c). Settings run
# this copy, never the repo file: hooks run outside the sandbox, so code
# merged there must not reach every session unreviewed. Update by copying
# again after reviewing the diff.
"""Claude Code hook that logs one JSON line per turn for later attribution.

Claude Code runs it on UserPromptSubmit and Stop with the hook JSON on stdin:

    python3 /path/to/collector.py

Each call appends one line to ~/.local/state/agent-metrics/turns.jsonl (or
$AGENT_METRICS_LOG) with raw facts only: time, event, session id, cwd, the
herdr agent name of the pane, the Claude agent type, the ticket tag of the
prompt and a copy of ~/.cache/claude-limits.json. The prompt text is never
logged. Role, project and carried tickets are derived when the dashboard
joins the log with the transcripts.

The hook must never break or slow a turn: it uses the standard library only
(it runs outside the uv environment), always exits 0, prints nothing, skips
input it can't read, and writes each line in append mode under a lock,
looping until all of it is written. It runs async, so the herdr lookup may
take up to HERDR_TIMEOUT without any turn waiting.

The ticket helpers below are shared with reconstruct.py, so the hook and the
rebuild read tags the same way.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LOG = Path.home() / ".local/state/agent-metrics/turns.jsonl"
LIMITS = Path.home() / ".cache/claude-limits.json"
# Seconds. The lookup is ~3 ms when herdr is up, but 50 ms lost one name in
# about 220 calls; the hook runs async, so a longer cut-off costs no turn time.
HERDR_TIMEOUT = 0.5

_WORKTREE_PATH = re.compile(r"/\.claude/worktrees/.*$")

# --- tickets -----------------------------------------------------------------

# Wrappers that sit in front of the real prompt text: pasted content blocks and
# hmail delivery headers ("[hmail] [10:23] project-manager: ").
_PREFIX = re.compile(
    r"^\s*(?:<pasted_content[^>]*>\s*|\[hmail\]\s*\[[0-9:]+\]\s*[\w.-]+:\s*)*"
)
_TAG = re.compile(r"\[([A-Za-z][A-Za-z0-9]*)-(\d+)\]")
# Prefix of a ticket file name: "RH-070-x.md" and "JIRA-RDS-102-x.md" give
# RH and RDS (the segment right before the number).
_TICKET_FILE = re.compile(r"([A-Za-z][A-Za-z0-9]*)-\d+")


def normalise_ticket(prefix: str, number: str) -> str:
    """RDS-007 and rds-7 both become RDS-7."""
    return f"{prefix.upper()}-{int(number)}"


def ticket_tag(text: str, known: set[str] | frozenset[str]) -> str | None:
    """The ticket id of a [ABC-12] tag at the start of a prompt, else None.

    The prefix must be a known one (upper case), so "[UTF-8] foo" is no ticket.
    """
    rest = text[_PREFIX.match(text).end():]
    m = _TAG.match(rest)
    if not m or m.group(1).upper() not in known:
        return None
    return normalise_ticket(m.group(1), m.group(2))


def ticket_prefixes(folder: Path) -> set[str]:
    """Upper-case prefixes of the ticket files in folder/tickets/."""
    tickets = folder / "tickets"
    if not tickets.is_dir():
        return set()
    out = set()
    for f in tickets.iterdir():
        m = _TICKET_FILE.search(f.name) if f.is_file() else None
        if m:
            out.add(m.group(1).upper())
    return out


def repo_ticket_prefixes(cwd: str | None) -> set[str]:
    """Prefixes from the tickets/ nearest to cwd (worktree stripped), if any."""
    if not cwd:
        return set()
    path = Path(_WORKTREE_PATH.sub("", cwd))
    for folder in (path, *path.parents):
        if (folder / "tickets").is_dir():
            return ticket_prefixes(folder)
    return set()


# --- facts -------------------------------------------------------------------


def herdr_agent_name() -> str | None:
    """The herdr agent name of this pane, or None.

    herdr exports no name variable, only HERDR_PANE_ID; the name is the
    `name` of the entry in `herdr agent list` with that pane_id (as hmail's
    own_name does).
    """
    pane = os.environ.get("HERDR_PANE_ID")
    if not pane:
        return None
    herdr = os.environ.get("HERDR_BIN_PATH") or "herdr"
    try:
        r = subprocess.run(
            [herdr, "agent", "list"], capture_output=True, text=True,
            timeout=HERDR_TIMEOUT, stdin=subprocess.DEVNULL,
        )
        for a in json.loads(r.stdout)["result"]["agents"]:
            if a.get("pane_id") == pane:
                return a.get("name") or None
    except Exception:
        pass
    return None


def limits_snapshot(path: Path = LIMITS):
    """The parsed limits file, or None if it is missing or unreadable."""
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def record(hook: dict, now: datetime | None = None) -> dict:
    """The log line for one hook call."""
    def text(key):
        v = hook.get(key)
        return v if isinstance(v, str) else None

    cwd = text("cwd")
    prompt = text("prompt")
    ticket = None
    if prompt is not None:
        try:
            ticket = ticket_tag(prompt, repo_ticket_prefixes(cwd))
        except OSError:
            ticket = None
    return {
        "ts": (now or datetime.now(timezone.utc)).isoformat(timespec="milliseconds"),
        "event": text("hook_event_name"),
        "session_id": text("session_id"),
        "cwd": cwd,
        "herdr_agent": herdr_agent_name(),
        "herdr_pane": os.environ.get("HERDR_PANE_ID") or None,
        "claude_agent": os.environ.get("CLAUDE_CODE_AGENT") or None,
        "ticket": ticket,
        "limits": limits_snapshot(),
    }


def append(path: Path, rec: dict) -> None:
    """Append rec as one line in append mode, under a lock.

    ensure_ascii keeps the line pure ASCII, so a lone surrogate in a string
    field becomes a \\ud800 escape instead of failing the encode. os.write
    may write less than asked; the loop writes the rest. A line can still be
    torn if the process dies mid-write, so readers skip unparseable lines.
    """
    import fcntl

    line = (json.dumps(rec, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        view = memoryview(line)
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)


def main() -> int:
    try:
        hook = json.loads(sys.stdin.read())
        if isinstance(hook, dict):
            log = os.environ.get("AGENT_METRICS_LOG")
            append(Path(log) if log else DEFAULT_LOG, record(hook))
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
