<!-- codex: the passages agents-gen puts into the roles' {{> name}} places, each from its snippet marker to the next. -->

<!-- snippet: report -->

send one line, and nothing more, to the lead yourself, as a shell command: `hmail send <lead> "[<ticket id>] <your name>: done | blocked | question, see Comments"` (it waits until the lead is idle and the human isn't typing there, then types it in). The lead's name is in your first prompt ("Lead: ..."), and so is yours ("You are ..."); send to exactly that lead and nobody else. If the prompt says "No lead", only write the Comment. The lead can't see when you finish, so without the message it never hears back.

<!-- snippet: reply-channel -->

sent to you by the worker with `hmail` (it arrives as a message starting with `[hmail]`)

<!-- snippet: lead-wait -->

- Send with `herdr agent prompt NAME "..."` and end your turn, so the human can keep talking to you. The worker's one-line `hmail` message wakes you when it's finished. Don't poll it with `herdr agent get` in a loop; to see where a worker stands, run `herdr agent get NAME` once (status only) or read its ticket.

<!-- snippet: worker-notes -->

## This harness

- Where these instructions name a skill, read that skill's `SKILL.md` under `~/.agents/skills/<name>/` and follow it; the skills are the same files.
- **Wait in few, long steps.** Every check on a running command resends your whole context, so a test run you poll every 30 seconds costs more than the work. Run long commands (the test suite, browser checks, anything through `heavy-run`) in the foreground with `yield_time_ms` of at least 600000, and when one keeps running in the background, look at its log at most every 10 minutes. `heavy-run` waits for its turn by itself: don't watch its lock.
- **Run the checks your change needs.** While you work, run the tests and browser checks that cover the files and screens you change; run the full suite once, before you report. A browser check starts a server and a browser and waits its turn behind every other repo's heavy tests.
- **No pushing, no merging.** The lead ships. This sandbox (`abox`) has no GitHub login, so a push fails anyway.
- Commit messages follow the git rules in `~/.claude/CLAUDE.md`: read that file once before your first commit.

<!-- snippet: lead-notes -->

## This harness

- Where these instructions name a skill, read that skill's `SKILL.md` under `~/.agents/skills/<name>/` and follow it; the skills are the same files. The human starts one here with `$name` (`$triage`, `$to-tickets`), not `/name`; name it that way to them. Git rules for commit and merge messages are in `~/.claude/CLAUDE.md`: read it once before your first `lead ship`.
- **Keep your context small.** Suggest a fresh conversation (`/new`) after each closed ticket. Mid-ticket, don't: you'd lose the ticket's state.
- Push and merge only through `lead ship`.
