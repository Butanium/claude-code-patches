#!/bin/bash
# Is a shortening saved by 0.0.6 replayed onto another session's notice with the same text?
# Session 1 (0.0.6): its own python command changes f.txt; the short text is saved in $.store.
# Session 2 (this version, same plugin directory so same store, same cwd): f.txt is written
# again and an OUTSIDE process makes the same change, so the notice text is the same.
# Expected: session 2 sends the full notice. SECOND=old runs 0.0.6 in session 2 as well and
# shows the fault: the short text naming session 1's command.
set -u
HERE=$(pwd); P=$(cd "$(dirname "$0")" && pwd); PORT=18779; LOG=$HERE/collision-requests.jsonl; rm -f "$LOG"
OLD=7fd1dbf  # 0.0.6
PDIR=/var/tmp/bed-mod-collision-plugin; rm -rf "$PDIR"; mkdir -p "$PDIR"; cp -r "$P/.claude-plugin" "$P/hooks" "$PDIR/"
git -C "$P" show "$OLD:mods/own-bash-edit-notice/hooks/register.ts" > "$PDIR/hooks/register.ts"
export DISABLE_AUTOUPDATER=1
uv run --no-project --with httpx --with starlette --with uvicorn "$P/probe_logproxy.py" $PORT "$LOG" 2> "$HERE/collision-proxy.err" &
PROXY=$!; sleep 4
D=/var/tmp/bed-mod-collision-probe; rm -rf "$D"; mkdir -p "$D"; cd "$D"
BIN=$(readlink -f "$(command -v claude)")
OFF='{"enabledPlugins":{"own-bash-edit-notice@claude-code-patches":false}}'  # only the --plugin-dir copy runs
ENV=(env CLAUDE_CODE_ENABLE_FUNCTION_HOOKS=1 _CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL=1 ANTHROPIC_BASE_URL=http://127.0.0.1:$PORT)
EDIT="import pathlib; p=pathlib.Path('$D/f.txt'); p.write_text(p.read_text().replace('line 5\n','LINE FIVE\n'))"
W="Write tool: create $D/f.txt with 40 lines 'line 1' to 'line 40'."
"${ENV[@]}" timeout 300 "$BIN" -p --model haiku --dangerously-skip-permissions --settings "$OFF" --plugin-dir "$PDIR" \
  --debug-file "$HERE/collision-1-debug.log" "Do these steps with tools, one tool call each: 1) $W 2) Bash: python3 -c \"$EDIT\" 3) Bash: echo step3. Then reply ok." < /dev/null > "$HERE/collision-1.out" 2>&1
N1=$(wc -l < "$LOG")
[ "${SECOND:-}" = old ] || cp "$P/hooks/register.ts" "$PDIR/hooks/register.ts"
cd /; rm -rf "$D"; mkdir -p "$D"; cd "$D"
( for i in $(seq 600); do
    [ -e "$D/trigger" ] && [ ! -e "$D/done" ] && { python3 -c "$EDIT"; touch "$D/done"; }
    sleep 0.2; done ) &
WATCH=$!
"${ENV[@]}" timeout 300 "$BIN" -p --model haiku --dangerously-skip-permissions --settings "$OFF" --plugin-dir "$PDIR" \
  --debug-file "$HERE/collision-2-debug.log" "Do these steps with tools, one tool call each: 1) $W 2) Bash: touch $D/trigger; sleep 2 3) Bash: echo step3. Then reply ok." < /dev/null > "$HERE/collision-2.out" 2>&1
kill $PROXY $WATCH 2>/dev/null
python3 - "$LOG" "$N1" <<'PY'
import json, sys
reqs = [json.loads(l)["body"] for l in open(sys.argv[1])]
n1 = int(sys.argv[2])
def notes(b):
    s = json.dumps(b)
    return ("short" if "after your own Bash command" in s else "") + ("full" if "f.txt changed on disk since you last read it" in s else "")
print("session 1 notice form per request:", [notes(b) or "-" for b in reqs[:n1]])
print("session 2 notice form per request:", [notes(b) or "-" for b in reqs[n1:]])
PY
grep -ho "own-bash-edit-notice: /[^\"]*" "$HERE"/collision-*-debug.log | sort | uniq -c
