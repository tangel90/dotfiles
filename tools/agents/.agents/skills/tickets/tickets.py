#!/usr/bin/env python3
"""Query and record a project's ticket files (tickets/<PREFIX>-NNN-<slug>.md). Stdlib only.

  tickets.py open     [--owner NAME] [--status S] [--area A] [--oneline]
  tickets.py frontier [--area A]          ready-for-agent, unclaimed, every blocker done
  tickets.py triage                       needs-triage, needs-info, files with a bad/missing Status
  tickets.py show ID                      print one ticket (ID: RDS-7, RDS-007, 7 or JIRA-RDS-1234)
  tickets.py next-id [--prefix P]         next free id, e.g. RDS-012
  tickets.py event EVENT TICKET ACTOR [k=v ...] [--validate]   append one validated line to events.jsonl
  tickets.py status ID NEW [--actor NAME] change a ticket's Status and record the transition
  tickets.py check                        format problems (missing fields, unknown blockers, bad events.jsonl, ...)

Queries are read-only; event appends one line to tickets/events.jsonl, status
edits a ticket file. All find the tickets/ folder by walking up from the
current directory (or --dir).
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import os
import re
import sys
from pathlib import Path

STATUSES = ["needs-triage", "needs-info", "ready-for-agent", "ready-for-human", "in-progress", "review", "wontfix", "done"]
CLOSED = {"wontfix", "done"}
CATEGORIES = {"bug", "enhancement"}
FIELDS = ["Why", "Cost", "Decide", "Status", "Category", "Owner", "Area", "Blocked by", "Branch", "PR", "Intent"]
# events.jsonl schema: one JSON object per line, append-only. Every line has
# ts (ISO 8601 UTC), ticket (id as written in prompts), event, actor; each
# event adds its own payload fields. Shared by the event writer and check so
# a line we append always passes check.
EVENTS = {
    "claimed": ("worker", "role", "engine", "model", "agent_hash", "branch", "worktree"),
    "review-round": ("round", "commit", "important", "nit", "verdict"),
    "pr-opened": ("url",),
    "merged": ("url", "merge_commit"),
    "status": ("old", "new"),
}
EVENT_COMMON = ("ts", "ticket", "event", "actor")
EVENT_INT = {"round", "important", "nit"}  # round >= 1, important/nit >= 0
VERDICTS = {"approved", "changes-requested"}
# local: RDS-007-slug.md; Jira mirror: JIRA-<jira key>-slug.md, e.g. JIRA-RDS-1234-slug.md
NAME_RE = re.compile(r"^((?:JIRA-)?[A-Z][A-Z0-9]*)-(\d+)-[a-z0-9-]+\.md$")
ID_RE = re.compile(r"^((?:JIRA-)?[A-Z][A-Z0-9]*)-0*(\d+)$")
NONE = {"", "-", "none"}


def find_dir(start):
    for d in [start, *start.parents]:
        if (d / "tickets").is_dir():
            return d / "tickets"
    sys.exit(f"no tickets/ folder at or above {start}")


def norm_id(s, prefix=None):
    s = s.strip().strip("[]")
    m = ID_RE.match(s.upper())
    if m:
        return f"{m.group(1)}-{int(m.group(2))}"
    if s.isdigit() and prefix:
        return f"{prefix}-{int(s)}"
    return None


def parse(path):
    m = NAME_RE.match(path.name)
    t = {"path": path, "file_ok": bool(m), "fields": {}, "title": path.stem}
    t["id"] = f"{m.group(1)}-{int(m.group(2))}" if m else path.stem
    t["label"] = f"{m.group(1)}-{m.group(2)}" if m else path.stem
    lines = path.read_text(encoding="utf-8").splitlines()
    for line in lines:
        if line.startswith("## "):
            break  # header ends at the first section
        if line.startswith("# ") and t["title"] == path.stem:
            t["title"] = re.sub(r"^#\s+(?:JIRA-)?[A-Z0-9]+-\d+:\s*", "", line).strip()
            continue
        fm = re.match(r"^\**([A-Za-z ]+?)\**:\**\s*(.*)$", line)
        if fm and fm.group(1) in FIELDS:
            t["fields"][fm.group(1)] = fm.group(2).strip()
    f = t["fields"]
    t["status"] = f.get("Status", "").lower()
    t["owner"] = "" if f.get("Owner", "").lower() in NONE else f.get("Owner", "").lstrip("@")
    t["area"] = f.get("Area", "")
    raw = f.get("Blocked by", "")
    t["blockers"] = [] if raw.lower() in NONE else [b.strip() for b in re.split(r"[,;]", raw) if b.strip()]
    return t


def load(d):
    return [parse(p) for p in sorted(d.glob("*.md"))]


def blocking(t, by_id, prefix):
    """Blockers not yet done. Free text (e.g. 'TST exists') and wontfix blockers keep blocking until edited out."""
    out = []
    for b in t["blockers"]:
        bid = norm_id(b, prefix)
        other = by_id.get(bid) if bid else None
        if other is None or other["status"] != "done":
            out.append(b)
    return out


def line(t, by_id, prefix):
    bl = blocking(t, by_id, prefix)
    extra = []
    if t["owner"]:
        extra.append(f"@{t['owner']}")
    if t["area"]:
        extra.append(t["area"])
    if bl:
        extra.append("blocked by " + ", ".join(bl))
    return f"{t["label"]:<14} {t['status'] or '?':<16} {t['title']}" + (f"  ({'; '.join(extra)})" if extra else "")


def event_problems(obj):
    """Problems with one event object ([] means a valid line). Shared by the
    writer and check, so a line we append always passes check."""
    if not isinstance(obj, dict):
        return ["not a JSON object"]
    probs = []
    for k in EVENT_COMMON:
        if not isinstance(obj.get(k), str) or not obj[k]:
            probs.append(f"missing or empty {k}")
    t = obj.get("ticket")
    if not isinstance(t, str) or norm_id(t, None) != t:
        probs.append(f"ticket {t!r} is not a canonical id like AW-2")
    ev = obj.get("event")
    if ev not in EVENTS:
        probs.append(f"unknown event {ev!r}")
        return probs
    extra = set(obj) - set(EVENT_COMMON) - set(EVENTS[ev])
    if extra:
        probs.append("unknown key(s) " + ", ".join(sorted(extra)))
    for k in EVENTS[ev]:
        if k not in obj or obj[k] == "" or obj[k] is None:
            probs.append(f"missing {k}")
    for k in EVENT_INT & set(EVENTS[ev]):
        v = obj.get(k)
        lo = 1 if k == "round" else 0
        if not (isinstance(v, int) and not isinstance(v, bool) and v >= lo):
            probs.append(f"{k} must be an integer >= {lo}")
    if ev == "review-round":
        verdict, imp = obj.get("verdict"), obj.get("important")
        if verdict not in VERDICTS:
            probs.append(f"verdict {verdict!r} not one of {', '.join(sorted(VERDICTS))}")
        elif isinstance(imp, int) and not isinstance(imp, bool) and imp >= 0:
            want = "changes-requested" if imp else "approved"
            if verdict != want:
                probs.append(f"important={imp} goes with verdict {want}, not {verdict}")
    if ev == "status":
        if obj.get("new") not in STATUSES:
            probs.append(f"new {obj.get('new')!r} not one of {', '.join(STATUSES)}")
        for k in ("old", "new"):
            v = obj.get(k)
            if not isinstance(v, str) or not v:
                probs.append(f"{k} must be a non-empty string")
    return probs


@contextlib.contextmanager
def log_lock(d):
    """One writer at a time, from reading the log to appending to it. The lock
    is on the tickets folder, so a refused event leaves no file behind."""
    fd = os.open(d, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def next_round(d, ticket):
    """One past the highest review round logged for this ticket (which has a
    single worker branch), so a restarted reviewer need not count by hand.
    Lines that aren't JSON objects are skipped; check reports them."""
    path = d / "events.jsonl"
    top = 0
    for raw in path.read_bytes().split(b"\n") if path.is_file() else []:
        try:
            obj = json.loads(raw)
        except ValueError:  # also an empty line, and bytes that aren't UTF-8
            continue
        if isinstance(obj, dict) and obj.get("event") == "review-round" and obj.get("ticket") == ticket:
            n = obj.get("round")
            if isinstance(n, int) and not isinstance(n, bool):
                top = max(top, n)
    return top + 1


def build_event(d, event, ticket, actor, pairs):
    """Parse, normalise and validate one event; return (obj, json_line).
    Exits on bad input, before anything is written."""
    canonical = norm_id(ticket, None)
    if canonical is None or canonical != ticket:
        sys.exit(f"event: {ticket!r} is not a canonical ticket id like AW-2 "
                 "(brackets, lowercase and padded forms are refused)")
    payload = {}
    for p in pairs:
        if "=" not in p:
            sys.exit(f"event: payload {p!r} is not key=value")
        k, _, v = p.partition("=")
        k = k.strip()
        if k in EVENT_COMMON:
            sys.exit(f"event: {k!r} is a reserved common field")
        if k not in EVENTS[event]:
            sys.exit(f"event: unknown key {k!r} for {event} (allowed: {', '.join(EVENTS[event])})")
        if k in payload:
            sys.exit(f"event: duplicate key {k!r}")
        if k in EVENT_INT:
            try:
                v = int(v)
            except ValueError:
                sys.exit(f"event: {k} must be an integer, got {v!r}")
        payload[k] = v
    if event == "review-round" and "round" not in payload:
        payload["round"] = next_round(d, canonical)
    ts = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    obj = {"ts": ts, "ticket": canonical, "event": event, "actor": actor, **payload}
    probs = event_problems(obj)
    if probs:
        sys.exit("event: refusing to append a malformed line:\n  " + "\n  ".join(probs))
    # ensure_ascii escapes U+2028/U+2029/U+0085 and control chars, so a
    # payload can never break the one-object-per-line framing.
    return obj, json.dumps(obj, separators=(",", ":"), ensure_ascii=True)


def write_event_line(d, line):
    """Append one complete line (one write under O_APPEND), inside log_lock.
    A hand edit can drop the final newline; add one first so lines are never glued together."""
    path = d / "events.jsonl"
    prefix = ""
    if path.is_file() and path.stat().st_size:
        with path.open("rb") as f:
            f.seek(-1, 2)
            if f.read(1) != b"\n":
                prefix = "\n"
    with path.open("a", encoding="utf-8") as f:
        f.write(prefix + line + "\n")


def append_event(d, event, ticket, actor, pairs, validate=False):
    """Validate one event and append it as a single complete line. --validate
    checks the line without writing. A no-op status (old == new) is skipped."""
    obj, line = build_event(d, event, ticket, actor, pairs)
    if event == "status" and obj.get("old") == obj.get("new"):
        print("event: no-op status transition, nothing appended")
        return
    if validate:
        print("event: valid (nothing written): " + line)
        return
    write_event_line(d, line)
    print(line)


def cmd_status(d, tid, new, actor):
    """The Brief's status helper: change the Status: line and record the
    transition in one path, so a hand edit of Status is never left unlogged."""
    canonical = norm_id(tid, None)
    if canonical is None or canonical != tid:
        sys.exit(f"status: {tid!r} is not a canonical ticket id like AW-2")
    hits = [t for t in load(d) if t["id"] == canonical]
    if len(hits) != 1:
        sys.exit(f"status: expected one ticket for {canonical}, found {len(hits)}")
    path = hits[0]["path"]
    # Bytes, with each line's own ending kept: only the Status line changes.
    lines = path.read_bytes().splitlines(keepends=True)
    end = next((i for i, l in enumerate(lines) if l.startswith(b"## ")), len(lines))
    idx = old = None
    for i in range(end):
        k, sep, v = lines[i].decode("utf-8").partition(":")
        if sep and not k.startswith("#") and k.strip() == "Status":
            idx, old = i, v.strip()
            break
    if idx is None:
        sys.exit(f"status: {path.name} has no Status: line")
    if old == new:
        print(f"status: {path.name} already {new}; nothing to do")
        return
    obj, line = build_event(d, "status", canonical, actor, [f"old={old}", f"new={new}"])
    ending = lines[idx][len(lines[idx].rstrip(b"\r\n")):]
    lines[idx] = f"Status: {new}".encode() + ending
    path.write_bytes(b"".join(lines))
    write_event_line(d, line)
    print(f"status: {path.name} {old} -> {new}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, help="hub folder or its tickets/ folder (default: walk up from cwd)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open")
    o.add_argument("--owner")
    o.add_argument("--status")
    o.add_argument("--area")
    o.add_argument("--oneline", action="store_true", help="id, owner, title only (for sprint/rds status)")
    fr = sub.add_parser("frontier")
    fr.add_argument("--area")
    sub.add_parser("triage")
    sh = sub.add_parser("show")
    sh.add_argument("id")
    ni = sub.add_parser("next-id")
    ni.add_argument("--prefix")
    ev = sub.add_parser("event", help="append one validated line to tickets/events.jsonl")
    ev.add_argument("event", choices=sorted(EVENTS))
    ev.add_argument("ticket", help="canonical ticket id, e.g. AW-2 (brackets/lowercase/padded refused)")
    ev.add_argument("actor", help="who writes the event (herdr agent name, or lead)")
    ev.add_argument("payload", nargs="*", help="key=value fields for this event")
    ev.add_argument("--validate", action="store_true", help="validate the line without writing it")
    st = sub.add_parser("status", help="change a ticket's Status and record the transition")
    st.add_argument("id", help="canonical ticket id, e.g. AW-2")
    st.add_argument("new", choices=STATUSES)
    st.add_argument("--actor", default="lead", help="who records the transition (default: lead)")
    sub.add_parser("check")
    a = ap.parse_args()

    d = a.dir.resolve() if a.dir else find_dir(Path.cwd().resolve())
    if d.name != "tickets":
        d = d / "tickets"
    if not d.is_dir():
        sys.exit(f"no folder {d}")
    if a.cmd == "event":
        with log_lock(d):
            append_event(d, a.event, a.ticket, a.actor, a.payload, validate=a.validate)
        return
    if a.cmd == "status":
        with log_lock(d):
            cmd_status(d, a.id, a.new, a.actor)
        return
    ts = load(d)
    by_id = {t["id"]: t for t in ts}
    local = [t for t in ts if t["file_ok"] and not t["id"].startswith("JIRA-")]
    prefixes = sorted({t["id"].split("-")[0] for t in local})
    prefix = prefixes[0] if len(prefixes) == 1 else None

    def num(t):
        try:
            return (t["id"].startswith("JIRA-"), int(t["id"].rsplit("-", 1)[1]))
        except (IndexError, ValueError):
            return (True, 10**9)

    ts.sort(key=num)

    if a.cmd == "open":
        sel = [t for t in ts if t["status"] not in CLOSED]
        if a.owner:
            sel = [t for t in sel if t["owner"].lower() == a.owner.lstrip("@").lower()]
        if a.status:
            sel = [t for t in sel if t["status"] == a.status]
        if a.area:
            sel = [t for t in sel if t["area"] == a.area]
        for t in sel:
            if a.oneline:
                print(f"{t['label']} @{t['owner'] or '-'} {t['title']}")
            else:
                print(line(t, by_id, prefix))
    elif a.cmd == "frontier":
        for t in ts:
            if t["status"] == "ready-for-agent" and not t["owner"] and not blocking(t, by_id, prefix):
                if not a.area or t["area"] == a.area:
                    print(line(t, by_id, prefix))
    elif a.cmd == "triage":
        for t in ts:
            if t["status"] in ("needs-triage", "needs-info") or t["status"] not in STATUSES:
                print(line(t, by_id, prefix))
    elif a.cmd == "show":
        tid = norm_id(a.id, prefix)
        t = by_id.get(tid)
        if not t:
            sys.exit(f"no ticket {a.id}")
        print(t["path"])
        print(t["path"].read_text(encoding="utf-8"), end="")
    elif a.cmd == "next-id":
        p = (a.prefix or prefix or "").upper()
        if not p:
            sys.exit("no tickets yet (or several prefixes): pass --prefix, e.g. --prefix RDS")
        n = max([num(t)[1] for t in local if t["id"].startswith(p + "-")] or [0]) + 1
        print(f"{p}-{n:03d}")
    elif a.cmd == "check":
        bad = 0
        seen = {}
        for t in ts:
            probs = []
            if not t["file_ok"]:
                probs.append("file name is not <PREFIX>-NNN-<slug>.md or JIRA-<KEY>-<N>-<slug>.md")
            if t["id"] in seen:
                probs.append(f"duplicate id with {seen[t['id']].name}")
            seen[t["id"]] = t["path"]
            if t["status"] not in STATUSES:
                probs.append(f"Status '{t['fields'].get('Status', '')}' not one of {', '.join(STATUSES)}")
            cat = t["fields"].get("Category")
            if cat is not None and cat.lower() not in CATEGORIES:
                probs.append("Category not bug|enhancement")
            if "Owner" not in t["fields"]:
                probs.append("no Owner: line")
            for b in t["blockers"]:
                bid = norm_id(b, prefix)
                if bid and bid not in by_id and (bid.startswith("JIRA-") or bid.split("-")[0] in prefixes):
                    probs.append(f"blocker {b} has no ticket file")
            if t["status"] in ("needs-triage", "needs-info") and not t["fields"].get("Why"):
                probs.append(f"{t['status']} without a Why: line (what the human gets, for triage)")
            if t["status"] == "ready-for-agent" and "## Brief" not in t["path"].read_text(encoding="utf-8"):
                probs.append("ready-for-agent without a ## Brief section")
            for p in probs:
                print(f"{t['path'].name}: {p}")
                bad += 1
        # events.jsonl is an append-only log, not a ticket: load() skips it
        # (it globs *.md). Validate its lines here so a hand edit is caught.
        ev_path = d / "events.jsonl"
        if ev_path.is_file():
            for n, raw in enumerate(ev_path.read_text(encoding="utf-8").split("\n"), 1):
                if not raw.strip():
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError as e:
                    print(f"events.jsonl: line {n}: invalid JSON ({e})")
                    bad += 1
                    continue
                for p in event_problems(obj):
                    print(f"events.jsonl: line {n}: {p}")
                    bad += 1
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
