#!/usr/bin/env python3
"""Query and record a project's ticket files (tickets/<PREFIX>-NNN-<slug>.md). Stdlib only.

  tickets.py open     [--owner NAME] [--status S] [--area A] [--oneline]
  tickets.py frontier [--area A]          ready-for-agent, unclaimed, every blocker done
  tickets.py triage                       needs-triage, needs-info, files with a bad/missing Status
  tickets.py show ID                      print one ticket (ID: RDS-7, RDS-007, 7 or JIRA-RDS-1234)
  tickets.py next-id [--prefix P]         next free id, e.g. RDS-012
  tickets.py event EVENT TICKET ACTOR [k=v ...] [--validate]   append one validated line to events.jsonl
  tickets.py status ID NEW [--actor NAME] change a ticket's Status and record the transition
  tickets.py new --title T [--prefix P] [--field K=V ...] [--brief-file F | --body-file F] [--actor NAME]
                                          write a new ticket and record it
  tickets.py set ID FIELD VALUE [--actor NAME]       change one header field (Status included)
  tickets.py comment ID [TEXT | --file F] [--actor NAME]   append a dated Comment
  tickets.py brief ID --file F [--actor NAME]        replace the ## Brief section
  tickets.py tick ID N [--actor NAME]     tick the Nth checkbox (- [ ]) in the Brief
  tickets.py snapshot [ID ...] [--actor NAME]        record a ticket's whole text as the start of its history
  tickets.py replay ID                    print the ticket rebuilt from events.jsonl
  tickets.py check                        format problems (missing fields, unknown blockers, bad events.jsonl,
                                          tickets changed without an event, ...)

Queries are read-only. Every write goes through a command that changes the
ticket file and appends the matching line to tickets/events.jsonl under one
lock, so the log holds each ticket's full history and replay can rebuild it
(the base for moving tickets into a database later). All find the tickets/
folder by walking up from the current directory (or --dir).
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
    # v2: every write through tickets.py. created/snapshot carry the whole
    # file text (the start of a ticket's history); field, comment and brief
    # are the deltas replay applies on top, with the same functions the
    # commands use.
    "created": ("title", "text"),
    "snapshot": ("text",),
    "field": ("field", "old", "new"),
    "comment": ("text",),
    "brief": ("text",),
}
EMPTY_OK = {("field", "old")}  # a field that didn't exist before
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
        if k not in obj or obj[k] is None or (obj[k] == "" and (ev, k) not in EMPTY_OK):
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
    if ev == "field" and obj.get("field") not in FIELDS:
        probs.append(f"field {obj.get('field')!r} not one of {', '.join(FIELDS)}")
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


def build_event(d, event, ticket, actor, pairs, payload_obj=None):
    """Parse, normalise and validate one event; return (obj, json_line).
    pairs are key=value strings from the command line; payload_obj is a dict
    from the write commands (text may span lines). Exits on bad input,
    before anything is written."""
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
    for k, v in (payload_obj or {}).items():
        if k not in EVENTS[event]:
            sys.exit(f"event: unknown key {k!r} for {event}")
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


def today():
    return datetime.date.today().isoformat()


def header_end(lines):
    return next((i for i, l in enumerate(lines) if l.startswith("## ")), len(lines))


def field_index(lines, end, field):
    for i in range(end):
        k, sep, _ = lines[i].partition(":")
        if sep and not k.startswith("#") and k.strip().strip("*") == field:
            return i
    return None


def field_value(text, field):
    lines = text.splitlines(keepends=True)
    i = field_index(lines, header_end(lines), field)
    return None if i is None else lines[i].partition(":")[2].strip().strip("*").strip()


def apply_field(text, field, value):
    """Set one header line; a missing one goes after the last header field
    that comes before it in FIELDS, else after the title. Every other byte
    stays as it was, line endings included."""
    lines = text.splitlines(keepends=True)
    end = header_end(lines)
    i = field_index(lines, end, field)
    if i is not None:
        ending = lines[i][len(lines[i].rstrip("\r\n")):] or "\n"
        lines[i] = f"{field}: {value}{ending}"
        return "".join(lines)
    before = FIELDS[:FIELDS.index(field)]
    at = None
    for j in range(end):
        k = lines[j].partition(":")[0].strip().strip("*")
        if k in before:
            at = j
    if at is None:
        at = next((j for j in range(end) if lines[j].startswith("# ")), -1)
    if at >= 0 and not lines[at].endswith("\n"):
        lines[at] += "\n"
    lines.insert(at + 1, f"{field}: {value}\n")
    return "".join(lines)


def apply_comment(text, block):
    """Append one Comment block at the end, opening ## Comments if needed."""
    s = text if text.endswith("\n") else text + "\n"
    if not re.search(r"(?m)^## Comments\s*$", s):
        s += "\n## Comments\n\n"
    return s + block + "\n"


def apply_brief(text, body):
    """Replace the ## Brief section's body, or add the section before
    ## Comments (or at the end)."""
    lines = text.splitlines(keepends=True)
    new = ["## Brief\n", "\n"] + [l + "\n" for l in body.strip("\n").split("\n")] + ["\n"]
    start = next((i for i, l in enumerate(lines) if l.rstrip() == "## Brief"), None)
    if start is not None:
        stop = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        if stop == len(lines):
            new = new[:-1]
        return "".join(lines[:start] + new + lines[stop:])
    at = next((i for i, l in enumerate(lines) if l.rstrip() == "## Comments"), None)
    if at is None:
        s = "".join(lines)
        return (s if s.endswith("\n") else s + "\n") + "\n" + "".join(new[:-1])
    return "".join(lines[:at] + new + lines[at:])


def comment_block(actor, text):
    """`- <date> <actor>: <text>`, further lines indented by two spaces."""
    rows = text.strip("\n").split("\n")
    out = [f"- {today()} {actor}: {rows[0]}"] + [("  " + r) if r.strip() else "" for r in rows[1:]]
    return "\n".join(out)


def find_one(d, tid):
    canonical = norm_id(tid, None) or tid
    hits = [t for t in load(d) if t["id"] == canonical]
    if len(hits) != 1:
        sys.exit(f"expected one ticket for {tid}, found {len(hits)}")
    return canonical, hits[0]["path"]


def write(d, path, text, event, canonical, actor, payload):
    """Validate the event first, then write the file and append the line,
    all inside log_lock, so a refused event changes nothing."""
    obj, line = build_event(d, event, canonical, actor, [], payload)
    path.write_text(text, encoding="utf-8")
    write_event_line(d, line)
    return obj


def cmd_status(d, tid, new, actor):
    """Change the Status: line and record the transition in one path, so a
    hand edit of Status is never left unlogged."""
    canonical = norm_id(tid, None)
    if canonical is None or canonical != tid:
        sys.exit(f"status: {tid!r} is not a canonical ticket id like AW-2")
    canonical, path = find_one(d, canonical)
    text = path.read_text(encoding="utf-8")
    old = field_value(text, "Status")
    if old is None:
        sys.exit(f"status: {path.name} has no Status: line")
    if old == new:
        print(f"status: {path.name} already {new}; nothing to do")
        return
    write(d, path, apply_field(text, "Status", new), "status", canonical, actor, {"old": old, "new": new})
    print(f"status: {path.name} {old} -> {new}")


def cmd_set(d, tid, field, value, actor):
    if field not in FIELDS:
        sys.exit(f"set: {field!r} is not a header field ({', '.join(FIELDS)})")
    value = value.strip()
    if not value or "\n" in value:
        sys.exit("set: the value must be one non-empty line (use - for none)")
    if field == "Status":
        if value not in STATUSES:
            sys.exit(f"set: Status {value!r} not one of {', '.join(STATUSES)}")
        return cmd_status(d, norm_id(tid, None) or tid, value, actor)
    canonical, path = find_one(d, tid)
    text = path.read_text(encoding="utf-8")
    old = field_value(text, field)
    if old == value:
        print(f"set: {path.name} {field} already {value}; nothing to do")
        return
    write(d, path, apply_field(text, field, value), "field", canonical, actor,
          {"field": field, "old": old or "", "new": value})
    print(f"set: {path.name} {field}: {value}")


def cmd_comment(d, tid, text, actor):
    if not text.strip():
        sys.exit("comment: empty text")
    canonical, path = find_one(d, tid)
    block = comment_block(actor, text)
    write(d, path, apply_comment(path.read_text(encoding="utf-8"), block), "comment", canonical, actor, {"text": block})
    print(f"comment: {path.name}: {block.splitlines()[0][:100]}")


def cmd_brief(d, tid, body, actor):
    if not body.strip():
        sys.exit("brief: empty text")
    canonical, path = find_one(d, tid)
    body = body.strip("\n")
    write(d, path, apply_brief(path.read_text(encoding="utf-8"), body), "brief", canonical, actor, {"text": body})
    print(f"brief: {path.name}: Brief replaced")


def brief_body(text):
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.rstrip() == "## Brief"), None)
    if start is None:
        return None
    stop = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start + 1:stop]).strip("\n")


def cmd_tick(d, tid, n, actor):
    canonical, path = find_one(d, tid)
    body = brief_body(path.read_text(encoding="utf-8"))
    if body is None:
        sys.exit(f"tick: {path.name} has no ## Brief section")
    rows = body.split("\n")
    boxes = [i for i, r in enumerate(rows) if re.match(r"^\s*- \[[ xX]\] ", r)]
    if not 1 <= n <= len(boxes):
        sys.exit(f"tick: the Brief has {len(boxes)} checkbox(es); {n} is out of range")
    i = boxes[n - 1]
    if re.match(r"^\s*- \[[xX]\] ", rows[i]):
        print(f"tick: box {n} is already ticked")
        return
    rows[i] = rows[i].replace("- [ ] ", "- [x] ", 1)
    cmd_brief(d, canonical, "\n".join(rows), actor)


def slugify(title):
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return "-".join(s.split("-")[:6]) or "ticket"


def cmd_new(d, prefix, title, pairs, brief, actor, body=""):
    title = title.strip()
    if not title or "\n" in title:
        sys.exit("new: the title must be one non-empty line")
    fields = {"Status": "needs-triage", "Owner": "-"}
    for p in pairs:
        k, sep, v = p.partition("=")
        k, v = k.strip(), v.strip()
        if not sep or k not in FIELDS or not v or "\n" in v:
            sys.exit(f"new: --field {p!r} must be FIELD=value with FIELD one of {', '.join(FIELDS)}")
        fields[k] = v
    if fields["Status"] not in STATUSES:
        sys.exit(f"new: Status {fields['Status']!r} not one of {', '.join(STATUSES)}")
    if fields["Status"] in ("needs-triage", "needs-info") and "Why" not in fields:
        sys.exit("new: a needs-triage or needs-info ticket needs --field Why=... (what the human gets)")
    if brief and body:
        sys.exit("new: give --brief-file or --body-file, not both")
    if body and not re.search(r"(?m)^## ", body):
        sys.exit("new: --body-file holds whole sections, each starting with '## '")
    if fields["Status"] == "ready-for-agent" and not brief and not re.search(r"(?m)^## Brief\s*$", body):
        sys.exit("new: a ready-for-agent ticket needs --brief-file, or a ## Brief in --body-file")
    local = [t for t in load(d) if t["file_ok"] and not t["id"].startswith("JIRA-")]
    prefixes = sorted({t["id"].split("-")[0] for t in local})
    p = (prefix or (prefixes[0] if len(prefixes) == 1 else "")).upper()
    if not p:
        sys.exit("new: no tickets yet (or several prefixes): pass --prefix")
    n = max([int(t["id"].rsplit("-", 1)[1]) for t in local if t["id"].startswith(p + "-")] or [0]) + 1
    label, canonical = f"{p}-{n:03d}", f"{p}-{n}"
    path = d / f"{label}-{slugify(title)}.md"
    lines = [f"# {label}: {title}", ""] + [f"{k}: {fields[k]}" for k in FIELDS if k in fields]
    text = "\n".join(lines) + "\n"
    if brief:
        text = apply_brief(text, brief)
    if body:
        text += "\n" + body.strip("\n") + "\n"
    text = (text if text.endswith("\n\n") else text + "\n") + "## Comments\n\n"
    obj, line = build_event(d, "created", canonical, actor, [], {"title": title, "text": text})
    with path.open("x", encoding="utf-8") as f:
        f.write(text)
    write_event_line(d, line)
    print(path)


def read_events(d):
    path = d / "events.jsonl"
    out = []
    for raw in path.read_text(encoding="utf-8").split("\n") if path.is_file() else []:
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("ticket"), str):
            out.append(obj)
    return out


def replay(events):
    """A ticket's text rebuilt from its events: the last created or snapshot
    line, then every field, status, comment and brief line after it. None
    when the log holds no start for it."""
    text = None
    for e in events:
        ev = e.get("event")
        if ev in ("created", "snapshot"):
            text = e.get("text")
        elif text is None:
            continue
        elif ev == "field":
            text = apply_field(text, e["field"], e["new"])
        elif ev == "status":
            text = apply_field(text, "Status", e["new"])
        elif ev == "comment":
            text = apply_comment(text, e["text"])
        elif ev == "brief":
            text = apply_brief(text, e["text"])
    return text


def by_ticket(events):
    out = {}
    for e in events:
        out.setdefault(e["ticket"], []).append(e)
    return out


def cmd_snapshot(d, ids, actor):
    """Record the whole text of tickets whose history has no start yet (all
    of them, or the IDs given, which are re-recorded even if they have one:
    that accepts a hand edit as the new start)."""
    logged = by_ticket(read_events(d))
    n = 0
    for t in load(d):
        if not t["file_ok"]:
            continue
        if ids:
            if t["id"] not in ids:
                continue
        elif any(e.get("event") in ("created", "snapshot") for e in logged.get(t["id"], [])):
            continue
        obj, line = build_event(d, "snapshot", t["id"], actor, [], {"text": t["path"].read_text(encoding="utf-8")})
        write_event_line(d, line)
        n += 1
    print(f"snapshot: {n} ticket(s) recorded")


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
    nw = sub.add_parser("new", help="write a new ticket and record it")
    nw.add_argument("--title", required=True)
    nw.add_argument("--prefix")
    nw.add_argument("--field", action="append", default=[], metavar="FIELD=VALUE")
    nw.add_argument("--brief-file", type=Path)
    nw.add_argument("--body-file", type=Path, help="whole sections (## Problem, ## Brief, ...) above ## Comments")
    nw.add_argument("--actor", default="lead")
    se = sub.add_parser("set", help="change one header field and record it")
    se.add_argument("id")
    se.add_argument("field", choices=FIELDS)
    se.add_argument("value")
    se.add_argument("--actor", default="lead")
    co = sub.add_parser("comment", help="append a dated Comment and record it")
    co.add_argument("id")
    co.add_argument("text", nargs="?")
    co.add_argument("--file", type=Path, help="read the comment from a file ('-' for stdin)")
    co.add_argument("--actor", default="lead")
    br = sub.add_parser("brief", help="replace the ## Brief section and record it")
    br.add_argument("id")
    br.add_argument("--file", type=Path, required=True, help="the new Brief ('-' for stdin)")
    br.add_argument("--actor", default="lead")
    sn = sub.add_parser("snapshot", help="record tickets' whole text as the start of their history")
    sn.add_argument("ids", nargs="*")
    sn.add_argument("--actor", default="lead")
    tk = sub.add_parser("tick", help="tick the Nth checkbox in the Brief and record it")
    tk.add_argument("id")
    tk.add_argument("n", type=int)
    tk.add_argument("--actor", default="lead")
    rp = sub.add_parser("replay", help="print a ticket rebuilt from events.jsonl")
    rp.add_argument("id")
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

    def text_of(f, inline=None):
        if f is None:
            return inline or ""
        return sys.stdin.read() if str(f) == "-" else f.read_text(encoding="utf-8")

    if a.cmd in ("new", "set", "comment", "brief", "tick", "snapshot"):
        with log_lock(d):
            if a.cmd == "new":
                cmd_new(d, a.prefix, a.title, a.field, text_of(a.brief_file) if a.brief_file else "", a.actor,
                        text_of(a.body_file) if a.body_file else "")
            elif a.cmd == "set":
                cmd_set(d, a.id, a.field, a.value, a.actor)
            elif a.cmd == "comment":
                if (a.text is None) == (a.file is None):
                    sys.exit("comment: give the text or --file (one of them)")
                cmd_comment(d, a.id, text_of(a.file, a.text), a.actor)
            elif a.cmd == "brief":
                cmd_brief(d, a.id, text_of(a.file), a.actor)
            elif a.cmd == "tick":
                cmd_tick(d, a.id, a.n, a.actor)
            else:
                cmd_snapshot(d, {norm_id(i, None) or i for i in a.ids}, a.actor)
        return
    if a.cmd == "replay":
        text = replay(by_ticket(read_events(d)).get(norm_id(a.id, None) or a.id, []))
        if text is None:
            sys.exit(f"replay: no created or snapshot event for {a.id}")
        print(text, end="")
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
        # Drift: a ticket whose history has a start but whose file differs
        # from the replay was changed by hand. A warning, not a failure, so
        # lead's check of its own ticket still passes; `snapshot ID` accepts
        # the hand edit as the new start.
        logged = by_ticket(read_events(d))
        for t in ts:
            want = replay(logged.get(t["id"], []))
            if want is not None and want != t["path"].read_text(encoding="utf-8"):
                print(f"warning: {t['path'].name}: changed without an event (hand edit?); "
                      f"record it with: tickets.py snapshot {t['id']}")
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
