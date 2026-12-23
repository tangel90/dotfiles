#!/usr/bin/env python3
"""PreToolUse (Bash): send a lead's reads of its own workers' panes to hpeek.

`herdr agent read` / `herdr pane read` ask the human first (permissions.ask),
since they reach every pane. A lead reading its own worker doesn't need that,
but a hook's "allow" can't override an ask rule, and a lead whose conversation
predates its hpeek instructions kept using herdr and waited for hours
(agent-analytics, 2026-12-21). So when every pane a Bash command reads is a
worker of the calling lead (`hpeek --check`), this denies the call at once,
with the hpeek command to use instead. Anything else goes on to the ask rule.
Never fails the call itself: on any error it says nothing.
"""
import json
import re
import shlex
import subprocess
import sys

READ = re.compile(r"\bherdr\s+(?:agent|pane)\s+read\s+(.*)")


def targets(command):
    """The pane each `herdr agent|pane read` in the command names, or None
    when one of them can't be parsed."""
    found = []
    for line in re.split(r"[;&|\n]+", command):
        m = READ.search(line)
        if not m:
            continue
        try:
            words = shlex.split(m.group(1))
        except ValueError:
            return None
        lines, rest = "60", []
        i = 0
        while i < len(words):
            w = words[i]
            if w == "--lines" and i + 1 < len(words):
                lines, i = words[i + 1], i + 2
                continue
            if w.startswith("--lines="):
                lines = w.split("=", 1)[1]
            elif w in ("--source", "--format") and i + 1 < len(words):
                i += 1
            elif re.fullmatch(r"\d*[<>]+.*", w):
                pass  # a redirection such as 2>&1, cut at the & above
            elif not w.startswith("-"):
                rest.append(w)
            i += 1
        if len(rest) != 1:
            return None
        found.append((rest[0], lines))
    return found


def main():
    data = json.load(sys.stdin)
    command = (data.get("tool_input") or {}).get("command") or ""
    if "herdr" not in command or "read" not in command:
        return
    found = targets(command)
    if not found:
        return
    names = []
    for target, lines in found:
        r = subprocess.run(["hpeek", "--check", target], capture_output=True, text=True, timeout=10)
        if r.returncode:
            return  # not a worker of this lead: the human decides
        n = lines if lines.isdigit() and 1 <= int(lines) <= 500 else "60"
        names.append(f"hpeek {r.stdout.strip()} {n}")
    reason = ("Reading your own worker's pane needs no approval: run "
              + " and ".join(f"`{c}`" for c in names)
              + " instead, as its own Bash command. `herdr agent read` and "
              "`herdr pane read` wait for the human's approval.")
    json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                      "permissionDecision": "deny",
                                      "permissionDecisionReason": reason}}, sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
