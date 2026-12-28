#!/usr/bin/env python3
"""SessionStart hook for every host Claude in herdr (user settings.json).

After a herdr server or machine restart, herdr resumes each agent with a bare
`claude --resume <sid>`, which drops the flags it was started with
(--agent, --add-dir, --settings, --plugin-dir, --append-system-prompt-file,
--model): sprint workers lost ticket access and their denies, leads their
rules and hooks (2026-11-20), a ux-designer its agent definition and the
prototypes repo (2026-11-29). First wired for sprint agents only. This reports a resume command with those flags to herdr, as
hooks/dclaude-resume.sh does for dclaude: from herdr's own source
(herdr:claude) and after its report, hence the wait and the later seq.

The flags come from the running Claude's command line (the nearest ancestor
process whose arguments name claude), minus the session-picking ones.

--model is the exception: it is the model the session last answered with,
read from the transcript, since a /model switch inside the session never
reaches the command line (2026-12-28: setup-admin came back on Opus 5.5 after
every reboot although Thomas had switched to 5.6). Also wired on Stop, so a
switch is saved after the next answer; it reports only when the command
changed (state in ~/.cache/claude-resume-flags/).
"""
import json
import os
import re
import subprocess
import sys
import time

TAIL = 256 * 1024
MODEL = re.compile(r'"model":"(claude-[a-z0-9.-]+)"')

DROP_WITH_VALUE = {"--resume", "-r", "--session-id"}
DROP = {"--continue", "-c", "--fork-session"}


def claude_args():
    pid = os.getppid()
    for _ in range(8):
        try:
            argv = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
            argv = [a.decode() for a in argv if a]
            stat = open(f"/proc/{pid}/stat").read()
        except OSError:
            return None
        for i, a in enumerate(argv[:3]):
            base = os.path.basename(a)
            if base == "claude" or "/claude/versions/" in a or (base == "cli.js" and "claude" in a):
                return argv[i + 1:]
        pid = int(stat.rsplit(")", 1)[1].split()[1])
        if pid <= 1:
            return None
    return None


def last_model(transcript):
    """The model of the transcript's last answer, or None."""
    try:
        with open(transcript, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - TAIL))
            found = MODEL.findall(f.read().decode("utf-8", "replace"))
    except (OSError, TypeError):
        return None
    return found[-1] if found else None


def with_model(args, model):
    out, i = [], 0
    while i < len(args):
        if args[i] == "--model":
            i += 2
            continue
        if args[i].startswith("--model="):
            i += 1
            continue
        out.append(args[i])
        i += 1
    return out + ["--model", model]


def main():
    if os.environ.get("HERDR_ENV") != "1" or not os.environ.get("HERDR_PANE_ID") or os.environ.get("DCLAUDE") == "1":
        return
    data = json.load(sys.stdin)
    sid = data.get("session_id")
    stop = data.get("hook_event_name") == "Stop"
    args = claude_args()
    if not sid or args is None:
        return
    keep, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in DROP_WITH_VALUE:
            skip = True
        elif a in DROP or a.split("=", 1)[0] in DROP_WITH_VALUE:
            pass
        else:
            keep.append(a)
    state_dir = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "claude-resume-flags")
    state = os.path.join(state_dir, re.sub(r"[^A-Za-z0-9-]", "_", sid))
    if stop:
        # After an answer only the model may have changed: keep the flags
        # saved at the session's start (or set by hand) and update the model.
        try:
            keep = json.loads(open(state).read())
        except (OSError, ValueError):
            pass
    model = last_model(data.get("transcript_path"))
    if model:
        keep = with_model(keep, model)
    command = json.dumps(keep)
    if stop:
        try:
            if open(state).read() == command:
                return
        except OSError:
            pass
    else:
        time.sleep(1)
    subprocess.run(["herdr", "pane", "report-agent-session", os.environ["HERDR_PANE_ID"],
                    "--source", "herdr:claude", "--agent", "claude", "--seq", str(time.time_ns()),
                    "--agent-session-id", sid, "--", "claude", *keep, "--resume", sid],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    os.makedirs(state_dir, exist_ok=True)
    with open(state, "w") as f:
        f.write(command)


if __name__ == "__main__":
    main()
