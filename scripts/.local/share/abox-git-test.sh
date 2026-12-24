#!/usr/bin/env bash
# abox-git-test.sh: runs abox-git and abox (this checkout's) on throwaway repos
# with real boxes: a worker's normal Git work, its commits coming back, and
# the ways a box could make git outside run something (homelab H-124). Needs
# bubblewrap; run it outside a box, after a change to either script.
set -uo pipefail
bin=$(cd "$(dirname "$(readlink -f "$0")")/../bin" && pwd); export PATH=$bin:$PATH
unset HERDR_PANE_ID HERDR_SOCKET_PATH
T=$(mktemp -d -p "$HOME" aboxgit-test.XXXXXX)
export XDG_DATA_HOME=$T/data XDG_CONFIG_HOME=$T/config; mkdir -p "$XDG_CONFIG_HOME/abox"
trap 'rm -rf "$T" "$HOME"/.local/tmp/abox/browser/{topic,topic-review,design-x,design-y,design-look,try,try-review,other}' EXIT
bad=0; ok() { echo "ok    $1"; }; no() { echo "FAIL  $1"; bad=1; }
is() { if [ "$2" = "$3" ]; then ok "$1"; else no "$1: got '$2', want '$3'"; fi; }
yes_() { local n=$1; shift; if o=$("$@" 2>&1); then ok "$n"; else no "$n: $(tail -3 <<<"$o")"; fi; }
not() { local n=$1; shift; if o=$("$@" 2>&1); then no "$n (succeeded)"; else ok "$n"; fi; }
box() { ( cd "$1" && shift && abox bash -c "$@" ); }

mk() { git init -q -b main "$1"; git -C "$1" config user.name t; git -C "$1" config user.email t@t
       ( cd "$1"; mkdir -p site/apps tickets; printf 'tickets/\n.claude/worktrees/\n' >.git/info/exclude; echo 1 >a; echo s >site/apps/s; echo c >check; git add .; git commit -qm one; echo 2 >a; git commit -qam two ); }
R=$T/repo; mk "$R"; W=$R/.claude/worktrees/topic; echo t >"$R/tickets/T-1.md"

echo "== a worker's clone"
yes_ "new" abox-git new "$R" "$W" agent/topic
is "branch made in the main checkout" "$(git -C "$R" rev-parse agent/topic)" "$(git -C "$R" rev-parse main)"
not "outside, git refuses the clone" git -C "$W" status
yes_ "normal work in the box" box "$W" 'set -e; echo x>b; git add b; git commit -qm b; git commit -q --amend -m b2; echo y>b; git stash -q; git stash pop -q; git commit -qam c
  git switch -qc tmp main; echo z>c; git add c; git commit -qm z; git switch -q agent/topic; git cherry-pick tmp >/dev/null; git revert --no-edit HEAD >/dev/null; git merge -q --no-edit tmp; git reset -q --hard HEAD~1; git rebase -q -f HEAD~1; git branch -qD tmp; git tag v; git tag -d v >/dev/null; git gc -q; echo r >> '"$R"'/tickets/T-1.md; git fetch -q origin; test -z "$(git status --porcelain)"'
sleep 5
is "the watcher brought the commits" "$(git -C "$R" log -1 --format=%s agent/topic)" "$(box "$W" 'git log -1 --format=%s')"
is "ticket written" "$(tail -1 "$R/tickets/T-1.md")" r
is "main checkout clean" "$(git -C "$R" status --porcelain)" ""
yes_ "while the box runs" bash -c 'cd '"$W"' && { abox bash -c "echo l>l; git add l; git commit -qm live; sleep 9" & sleep 7; r=$(git -C '"$R"' log -1 --format=%s agent/topic); wait; [ "$r" = live ]; }'

echo "== a reviewer's clone"
V=$W-review
yes_ "new detached" abox-git new "$R" "$V" --detach agent/topic
box "$W" 'echo m>m; git add m; git commit -qm more'; abox-git sync "$W" >/dev/null
yes_ "fetch and move to the newest commit" box "$V" 'git fetch -q origin && git checkout -q --detach agent/topic && git log -1 --format=%s | grep -qx more && git diff --stat main...agent/topic | grep -q m'
box "$V" 'git switch -q agent/topic 2>/dev/null; echo q>q; git add q; git commit -qm planted-by-reviewer'; abox-git sync "$V"
is "a reviewer's commits don't come back" "$(git -C "$R" log -1 --format=%s agent/topic)" more

echo "== attacks"
P=$T/PWNED; evil="touch $P; false"
# The same planting without the pointer file must be caught, or g proves nothing.
g() { rm -f "$P"; git -C "$R" status -s >/dev/null 2>&1; git -C "$W" status -s >/dev/null 2>&1; ( cd "$W" && git log -1 >/dev/null; git diff >/dev/null; git add -An . ) >/dev/null 2>&1; abox-git sync "$W" >/dev/null 2>&1; git -C "$R" log -1 agent/topic >/dev/null; [ ! -e "$P" ]; }
box "$W" "for k in core.fsmonitor core.pager core.sshCommand uploadpack.packObjectsHook core.gitProxy core.alternateRefsCommand; do git config \$k '$evil'; done; git config core.hooksPath \$PWD/h; mkdir -p h; for h in post-checkout pre-commit reference-transaction post-index-change; do printf '#!/bin/sh\n%s\n' '$evil' >h/\$h; chmod +x h/\$h; cp h/\$h \$(git rev-parse --git-dir)/hooks/; done"
box "$W" 'git -c core.hooksPath=/dev/null -c core.fsmonitor=false commit -q --allow-empty -m evil'
mv "$W/.git" "$T/link"; cp -r "$XDG_DATA_HOME"/abox/git/*%topic/git "$W/.git"; not "control: with a real .git there they do run" g; rm -rf "$W/.git"; mv "$T/link" "$W/.git"
yes_ "config and hooks planted in the box don't run outside" g
is "its commit still arrives" "$(git -C "$R" log -1 --format=%s agent/topic)" evil
not "repo's config" box "$W" "echo x >> $R/.git/config"
not "repo's hooks" box "$W" "echo x > $R/.git/hooks/pre-commit"
not "repo's commondir" box "$W" "echo x > $R/.git/commondir"
not "store's meta" box "$W" "echo x >> $XDG_DATA_HOME/abox/git/*topic/meta.json"
not "another clone's Git data" box "$V" "echo x >> $XDG_DATA_HOME/abox/git/*topic/git/config"
not "move .git away" box "$W" 'mv .git g'
is ".git outside still points nowhere" "$(cut -c1-21 "$W/.git")" "gitdir: /nonexistent/"
box "$W" "git init -q --bare t && mv t/* . && rmdir t; git config -f config core.bare false; git config -f config core.worktree $W; git config -f config core.fsmonitor '$evil'"
yes_ "the folder dressed up as a bare repo" g
box "$W" "git config core.hooksPath /dev/null; git config core.fsmonitor false; git clean -qfdx; git reset -q --hard"
box "$W" "git config --unset core.fsmonitor; git config core.hooksPath /dev/null"
git -C "$R" branch -f agent/topic "$(git -C "$R" commit-tree -p agent/topic -m lead 'agent/topic^{tree}')"
box "$W" 'git commit -q --allow-empty -m mine'
not "a commit the lead added isn't dropped" abox-git sync "$W"
is "the lead's commit is still there" "$(git -C "$R" log -1 --format=%s agent/topic)" lead
yes_ "rebased, it syncs" box "$W" 'git fetch -q; git rebase -q origin/agent/topic'; yes_ "sync" abox-git sync "$W"

echo "== the designer's shared folder"
S=$T/proto; mk "$S"; D=$R/.claude/worktrees/design-x; E=$R/.claude/worktrees/design-y
for d in "$D" "$E"; do abox-git new "$R" "$d" "agent/$(basename "$d")" >/dev/null; yes_ cover abox-git cover "$S" "$d" site; echo "$d $S/site" >>"$XDG_CONFIG_HOME/abox/rw"; done
yes_ "x commits" box "$D" "mkdir $S/site/apps/x; echo 1 >$S/site/apps/x/i; git -C $S add site/apps/x; git -C $S commit -qm x"
yes_ "y commits, unaware of x" box "$E" "mkdir $S/site/apps/y; echo 1 >$S/site/apps/y/i; git -C $S add site/apps/y; git -C $S commit -qm y"
yes_ "x again" box "$D" "echo 2 >$S/site/apps/x/i; git -C $S commit -qm x2 site/apps/x"
sleep 5; abox-git sync "$D"; abox-git sync "$E"
is "all on main, checkout clean" "$(git -C "$S" status --porcelain)$(git -C "$S" show main:site/apps/x/i main:site/apps/y/i | tr '\n' ' ')" "2 1 "
is "own branches too" "$(git -C "$R" rev-parse --verify -q agent/design-x >/dev/null && echo y)" y
not "write outside site/" box "$D" "echo x >$S/check"
not "prototypes' config" box "$W" "echo x >>$S/.git/config"
box "$D" "cd $S; git config core.fsmonitor '$evil'"; rm -f "$P"; git -C "$S" status -s >/dev/null; is "its config stays in the box" "$([ -e "$P" ] && echo ran)" ""
box "$D" "cd $S; git config --unset core.fsmonitor; h=\$(echo evil | git hash-object -w --stdin); git update-index --cacheinfo 100755,\$h,check; git commit -qm check"
not "a commit that changes check is refused" abox-git sync "$D"
is "check unchanged" "$(git -C "$S" show main:check)" c

box "$D" "cd $S; git reset -q --soft HEAD~1; git reset -q; mkdir -p site/apps/n; cd site/apps/n; git init -q; git -c user.name=a -c user.email=a@a commit -q --allow-empty -m n; cd $S; git add site/apps/n 2>/dev/null; git commit -qm embedded"
is "an embedded repo is refused" "$(abox-git sync "$D" 2>&1 | grep -c "adds an embedded repo")" 1; rm -rf "$S/site/apps/n"

echo "== a box in the main checkout (Hermes)"
H=$T/hermes; mk "$H"; echo t >"$H/tickets/T"
yes_ cover abox-git cover "$H" "$H" .; yes_ "again: nothing to do" abox-git cover "$H" "$H" .
yes_ "commits a report" box "$H" "echo r>r; git add r; git commit -qm report; echo w >>tickets/T; git config core.fsmonitor '$evil'; git -c core.fsmonitor=false status -s"
sleep 5; rm -f "$P"
is "it arrives, checkout clean" "$(git -C "$H" log -1 --format=%s)$(git -C "$H" status --porcelain)" report
is "nothing ran" "$([ -e "$P" ] && echo ran)" ""
( cd "$H"; echo out>out; git add out; git commit -qm outside )
yes_ "commits again, unaware" box "$H" "git config --unset core.fsmonitor; echo r2>r; git commit -qm report2 r"; abox-git sync "$H" >/dev/null 2>&1; sleep 4
is "merged, checkout clean" "$(git -C "$H" show HEAD:out HEAD:r | tr '\n' ' ')$(git -C "$H" status --porcelain)" "out r2 "
yes_ "gets the outside commits" box "$H" 'git fetch -q origin && git reset -q origin/main && git log --format=%s | grep -qx outside && test -z "$(git status --porcelain)"'
not "can't write the real .git" box "$H" "echo x >> $XDG_DATA_HOME/abox/git/*hermes+cover/origin/config"

echo "== removal"
box "$W" 'echo u>untracked'; not "rm refuses uncommitted files" abox-git rm "$W"
box "$W" 'mv untracked last; git add -A; git commit -qm last'; yes_ "rm" abox-git rm "$W"
is "last commit kept" "$(git -C "$R" log -1 --format=%s agent/topic)" last
is "folder and store gone" "$(ls -d "$W" "$XDG_DATA_HOME"/abox/git/*%topic 2>/dev/null)" ""

echo "== lead start and ship, with stand-ins for herdr, ha and gh"
if [ ! -f "$HOME/.codex/implementer.config.toml" ]; then echo "skip  no Codex profiles on this machine"; else
mkdir "$T/stub"; export ST=$T/state; : >"$ST"; export PATH=$T/stub:$PATH
cat >"$T/stub/herdr" <<'X'
#!/bin/bash
case "$1 $2" in
  "agent list") jq -Rn '{result:{agents:[inputs|select(.!="")|split(" ")|{name:.[0],pane_id:.[0],agent_status:.[1]}]}}' "$ST" ;;
  "agent prompt") echo "$4" >>"$ST.msg"; sed -i "s/^$3 .*/$3 working/" "$ST" ;;
  "pane close") sed -i "/^$3 /d" "$ST" ;;
esac
X
cat >"$T/stub/ha" <<'X'
#!/bin/bash
while [ $# -gt 0 ]; do case $1 in --host|--typed) shift;; --kind|--tab|--workspace) shift 2;; *) break;; esac; done
echo "$1 idle" >>"$ST"; echo "$PWD $*" >>"$ST.ha"
X
printf '#!/bin/bash\n[ "$2" = create ] && echo https://example.test/pr/1; exit 0\n' >"$T/stub/gh"; chmod +x "$T"/stub/*
G=$T/app; git init -q --bare "$T/app.git"; mk "$G"; git -C "$G" remote add origin "$T/app.git"; git -C "$G" push -qu origin main; git -C "$G" remote set-head origin main
A=$T/tools; mk "$A"; mkdir -p "$XDG_CONFIG_HOME/lead"; mk "$T/protos"; echo "$T/protos" >"$XDG_CONFIG_HOME/lead/prototypes-dir"
for n in 1 2; do printf '# X-%d: Try it\n\nWhy: test\nCost: small\nDecide: -\nStatus: ready-for-agent\nCategory: enhancement\nOwner: -\nBranch: -\nPR: -\n\n## Brief\n\n- [ ] x\n\n## Comments\n' $n >"$G/tickets/X-00$n-try.md"; done
cd "$G"; w=$G/.claude/worktrees
yes_ "start an implementer --also" lead start X-1 try implementer --engine codex --also "$A"
yes_ "it runs in a clone" test "$(abox-git path "$w/try")" = "$w/try"
yes_ "works in both repos" box "$w/try" "echo n>n; git add n; git commit -qm n; cd $A/.claude/worktrees/try; echo k>k; git add k; git commit -qm k"
( cd "$A"; echo o>o; git add o; git commit -qm moved-on )
yes_ "start its reviewer" lead start X-1 try reviewer --engine codex
yes_ "the reviewer has the commit" box "$w/try-review" 'git log -1 --format=%s | grep -qx n && git diff main...agent/try --stat | grep -q n'
yes_ "and the other repo's" box "$w/try-review" "cd $A/.claude/worktrees/try-review; git log -1 --format=%s | grep -qx k"
echo "- $(date +%F) rev-try: nothing Important" >>"$G/tickets/X-001-try.md"; echo body >"$T/body"
yes_ "ship" lead ship X-1 --body "$T/body"
is "pushed" "$(git -C "$T/app.git" log -1 --format=%s agent/try)" n
is "the other repo: rebased and on main" "$(git -C "$A" log -2 --format=%s main | tr '\n' ' ')" "k moved-on "
is "all cleaned up" "$(ls "$w"; ls "$A/.claude/worktrees"; abox-git list | grep -E "/(app|tools)/"; grep -c try "$XDG_CONFIG_HOME/abox/rw")" 0
yes_ "start a designer" lead start X-2 look ux-designer --engine codex
yes_ "she commits in the prototypes" box "$w/design-look" "cd $T/protos; echo p>site/apps/p; git add site/apps/p; git commit -qm p"
abox-git sync "$w/design-look" >/dev/null
is "which arrive" "$(git -C "$T/protos" log -1 --format=%s)$(git -C "$T/protos" status --porcelain)" p
abox-git rm "$w/design-look" >/dev/null; cd "$T"
fi
O=$R/.claude/worktrees/other; abox-git new "$R" "$O" agent/other >/dev/null; rm -rf "$XDG_DATA_HOME"/abox/git/*%other
not "abox refuses a clone without its store" box "$O" true
exit $bad
