---
name: tickets
description: Ticket files in a project's tickets/ folder (tickets/<P>-NNN-*.md, Jira mirrors JIRA-*.md) - format, statuses, ownership, the query script for open work, and the append-only events.jsonl log. Use when reading, writing, claiming, commenting on or closing a ticket, recording a ticket event, or finding work - the frontier, what an agent owns, what waits on the human.
---

# Tickets

Each piece of work is one ticket file in the project's `tickets/` folder: a hub folder, or the main checkout of a single repo (there, `tickets/` is a local tracker, listed in `.git/info/exclude`). The folder is the tracker: there is no index file, and open work is found by **query**, never by a list kept by hand.

## Query

`tickets.py` in this skill's folder (stdlib, run with `python3 -I`; finds `tickets/` by walking up from the current folder, so it also works from a worktree under the main checkout, or `--dir <project>`):

| Want | Command |
|---|---|
| all open work | `tickets.py open` |
| one owner's open work | `tickets.py open --owner core-worker` (the human: `--owner thomas`) |
| the **frontier**: ready-for-agent, unclaimed, every blocker done | `tickets.py frontier` |
| triage queue | `tickets.py triage` |
| one ticket | `tickets.py show RDS-7` |
| id for a new ticket | `tickets.py next-id` (first ticket of a project: `--prefix RDS`) |
| format problems | `tickets.py check` (run after every write) |

**Every write goes through `tickets.py`**, never a hand edit: each command changes the file and appends the matching line to `events.jsonl` under one lock, so the log holds every ticket's whole history. That is what lets the tickets move into a database later (Kata, or SQLite behind `tickets.py`) without the agents' commands changing.

| change | command |
|---|---|
| new ticket | `tickets.py new --title "..." --field Why="..." --field Cost="..." [--field Decide=...] [--field Status=ready-for-agent --brief-file F] [--prefix RDS]` (prints the path) |
| a header field, Status included | `tickets.py set RDS-7 Owner core-worker --actor <you>` |
| a Comment | `tickets.py comment RDS-7 --actor <you> "text"`, or `--file report.md` (`-` for stdin) for a long one |
| the Brief | `tickets.py brief RDS-7 --file brief.md --actor <you>` (replaces the section) |
| tick a Brief checkbox | `tickets.py tick RDS-7 2 --actor <you>` (the 2nd `- [ ]` in the Brief) |
| Status, the short form | `tickets.py status RDS-7 review --actor <you>` |

Run them with `python3 -I ~/.agents/skills/tickets/tickets.py --dir <folder with tickets/>`. `--actor` is your herdr name, or `lead`. `check` warns about a ticket that changed without an event (`changed without an event`); if the hand edit is right, `tickets.py snapshot RDS-7` records the ticket as it is now. `tickets.py replay RDS-7` prints a ticket rebuilt from the log.

## File

Path: `tickets/<P>-<NNN>-<slug>.md`, e.g. `tickets/RDS-007-serialid-in-sat-deal-pos.md`. The prefix is short and fixed per project (a hub's `.sprint` `prefix=`, or noted in a repo's `CLAUDE.md`). Ids are three digits in the file, written short elsewhere (`RDS-7`). Never renumber or reuse an id.

A ticket mirrored from Jira takes `JIRA-` plus the Jira key as its id: `tickets/JIRA-RDS-1234-<slug>.md`, id `JIRA-RDS-1234`. Jira is one way, into the project: the mirror appends what changed in Jira as Comments, and every write on the Jira side stays with the human.

`tickets/rejected/` holds one note per rejected idea, linking the `wontfix` tickets that asked for it (triage skill, REJECTED.md). The tickets themselves stay in `tickets/`.

```markdown
# RDS-007: SerialId reaches IF_BPM

Why: BPM reports can follow one deal leg across systems; today they can't join on SerialId.
Cost: medium (one model, a backfill on DEV)
Decide: backfill all history, or only from 2026?
Status: in-progress
Category: enhancement
Owner: core-worker
Area: dbt-core
Blocked by: RDS-003, TST exists
Branch: agent/serialid
PR: -
Intent: docs/intent/serialid.md

## Problem

What is wrong or missing, in the domain's words, and why it matters. Context: commits, earlier decisions, what has been tried.

## Brief

The contract the worker works from (see the triage skill's AGENT-BRIEF.md): category, summary, current and desired behaviour, key interfaces, the files or objects that matter, acceptance criteria as `- [ ]` lines, out of scope.

## Comments

- 2026-11-03 rds-lead: created from TASKS.md.
```

Header lines before the first `##`, in this order. `Status` and `Owner` are always there; the others when they apply.

The first three are the ticket's bottom line up front, for the human deciding at triage, who should not have to read the Brief to know what a ticket is for:

- **Why**: what the human gets when it's done, in one sentence of their own words: the situation and the benefit, not the change. "On the phone, the folders stay in view below the todos", not "limit the todo list to seven rows". Required while the ticket is `needs-triage` or `needs-info` (`check` flags it), and kept afterwards.
- **Cost**: `small`, `medium` or `large`, with a few words on what makes it so.
- **Decide**: what the human must decide before it can start, as a question; several are numbered (`1. … 2. …`). Leave the line out when there is nothing to decide. A question for the human never sits only in the Brief or the Comments.

Write these three lines with the unslop skill: plain words, the concrete situation and number, no AI phrasing. They are the part of the ticket the human reads; the Brief stays a precise work order for the worker and doesn't need that pass.

- **Status**, exactly one of:
  - `needs-triage`: new, not evaluated or not yet agreed with the human.
  - `needs-info`: waiting on an answer; Owner is who must answer (the human, or an outside party such as `front desk`).
  - `ready-for-agent`: has a Brief; a worker can take it.
  - `ready-for-human`: has a Brief that says why the human must do it (push, deploy, decision, credentials, a UI only they can reach).
  - `in-progress`: a worker is on it (Owner says who).
  - `review`: the change is done and under review (reviewer agent, pull request).
  - `done`, `wontfix`: closed.
- **Owner**: who acts next: an agent name, the human, or an outside party; `-` while unclaimed.
- **Category**: `bug` or `enhancement`.
- **Area**: the repo folder or part of the project (`dbt-core`, `ops`, `docs`); useful in hubs with several repos.
- **Blocked by**: ticket ids (local or `JIRA-…`), or a short condition outside the tracker (`TST exists`); `-` or absent when free. A blocker counts as cleared only when its ticket is `done`; edit conditions out once they hold.
- **Branch**, **PR**, **Intent**: the work branch, the pull request URL once opened, and the spec it follows (e.g. `docs/intent/<topic>.md`).

## Lifecycle

- **Create**: `tickets.py new`, then `check`. New requests start at `needs-triage` (the triage skill moves them on); a lead's own follow-up within a goal the human already agreed to, for a choice that's cheap to undo, and the small bugs and nits a repo-lead decides itself may start at `ready-for-agent`; tickets from an approved breakdown (to-tickets skill) start at `ready-for-agent` or `ready-for-human`.
- **Claim**: `set` `Owner` to the worker and `Status` to `in-progress`, before any work starts (`lead start` does it).
- **Comment**: `tickets.py comment`, which appends to `## Comments` as `- YYYY-MM-DD <who>: <text>`, newest last. Earlier comments stay as written; a correction is a new comment.
- **Progress**: `tickets.py tick` the acceptance criteria in the Brief as they are met and verified; `Status: review` when it's handed to review, with Branch and PR filled in.
- **Close**: `Status: done` plus a comment naming the commits (`dbt-core 285b8ca`) or the merged PR, and what was deployed where. A closed ticket stays in the folder: the folder is the history.
- **Split or merge**: new tickets for the parts, a comment on the old one pointing to them, old one `wontfix`.

## Event log

`tickets/events.jsonl` is an append-only log beside the ticket files, untracked like the tickets themselves (the whole `tickets/` folder is excluded from git). One JSON object per line, stdlib-parseable, no prose: the report reads it for exact review rounds, real times and the team behind each ticket. Never rewrite a line; append only. Every line carries:

- `ts`: ISO 8601 UTC, e.g. `2026-12-04T10:23:45Z`.
- `ticket`: the canonical short id, e.g. `AW-2`. Bracketed `[AW-2]`, lowercase `aw-2` and padded `AW-002` forms are refused by both the writer and `check`, so one ticket cannot get several keys.
- `event`: one of the v1 events below.
- `actor`: who wrote the line — a herdr agent name, or `lead`.

v1 events and their payload fields:

| event | written by | payload |
|---|---|---|
| `claimed` | `lead start` | `worker`, `role`, `engine`, `model`, `agent_hash` (sha256 of the role file the worker was started with), `branch`, `worktree` |
| `review-round` | the reviewer, alongside its report | `round` (auto-numbered when omitted), `commit`, `important` (>= 0), `nit` (>= 0), `verdict` (`approved` or `changes-requested`) |
| `pr-opened` | `lead ship` | `url` |
| `merged` | `lead ship`, only when it merged here | `url`, `merge_commit` |
| `status` | `tickets.py status`, or `set ... Status` | `old`, `new` |

v2 events, written by the write commands (`tickets.py event` can't write them by hand):

| event | written by | payload |
|---|---|---|
| `created` | `tickets.py new` | `title`, `text` (the whole new file) |
| `snapshot` | `tickets.py snapshot` | `text`: the whole file, as the start of a history (a ticket older than the log, or a hand edit accepted) |
| `field` | `tickets.py set`, for any header field but Status | `field`, `old` (empty when the line is new), `new` |
| `comment` | `tickets.py comment` | `text`: the block exactly as appended, `- <date> <who>: ...` |
| `brief` | `tickets.py brief`, `tickets.py tick` | `text`: the Brief section's new body |

A ticket's text is its last `created` or `snapshot` line with every `field`, `status`, `comment` and `brief` line after it applied in order, by the same functions the commands use, so `replay` gives back the file byte for byte.

Append with `tickets.py event EVENT TICKET ACTOR k=v ...`, which validates one line and refuses a malformed one (so no half-written event), e.g. a review round:

    python3 -I ~/.agents/skills/tickets/tickets.py --dir <tickets-folder> event review-round AW-2 rev-x commit=abc1234 important=0 nit=1 verdict=approved

Omit `round=` and the script numbers it, one past the highest round logged for this ticket, under a lock, so two reviewers writing at once get different numbers; `round` must be >= 1 when given, and any key outside the event's payload is refused. `--validate` checks a line without writing it. `round`, `important` and `nit` are integers; the verdict follows from `important`: `changes-requested` when it is above 0, `approved` when it is 0 (nits alone don't hold a branch back). The writer and `check` refuse any other pair.

For a Status change outside `lead`, use the Brief's status helper, which edits the `Status:` line (every other byte of the file stays as it was) and records the transition in one path:

    python3 -I ~/.agents/skills/tickets/tickets.py --dir <tickets-folder> status AW-2 review --actor core-worker

`lead start`, `lead ship` and the reviewer call `event` themselves, and `lead` makes its Status, Owner, Branch, PR and Comment changes through `set` and `comment`. Each event is appended after the step it describes succeeds; `--dry-run` prints the event commands and writes nothing. A `merged` event's `merge_commit` is the short sha of the pull request's own merge commit, asked of GitHub right after the merge (`-` only if that lookup fails). `lead ship` writes it, the Status and the Comment before its `git pull`, so a failing pull cannot lose them, and a rerun on a merged pull request adds only what is missing. `tickets.py check` ignores events.jsonl as a ticket (it globs `*.md`) but validates every line of it. No-op status transitions (old == new) write nothing. A hand edit of any part of a ticket is not logged; `check` warns about it once the ticket has a `created` or `snapshot` line.

## Writers

One writer per ticket at a time: the lead, or the worker named in `Owner:`. A worker that owns a ticket changes its Status with `tickets.py status ID NEW --actor <name>`, ticks the Brief with `tickets.py tick` and writes Comments with `tickets.py comment`; everything else goes back to the lead. Every message or request about a ticket starts with its id in brackets (`[RDS-7] ...`), so usage and transcripts can be traced back to it.

A worker reports through its ticket: the result goes into a dated Comment, written with `tickets.py comment ... --file <report file>` (findings, commits, paths of files it wrote), and the reply to the lead is one line, `[RDS-7] <worker>: done | blocked | question, see Comments`, sent by herdr agent name the way the brief says (`hmail send <lead> "..."`, in sprint hubs and repo-lead setups alike), never with SendMessage, which doesn't know herdr's names. The ticket outlives the worker's session; the reply only wakes the lead. A worker in a worktree writes to the ticket in the main checkout, by the absolute path the lead gave it.
