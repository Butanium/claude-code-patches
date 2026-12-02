# own-bash-edit-notice (Claude Mod)

After a session changes a file it had Written/Edited through its own Bash command
(`python3 - <<EOF` rewrites, `sed -i`, `cat >> f`), the engine injects an
`edited_text_file` notice with a diff snippet of up to 8 KB. The session made the
change, so the snippet is mostly repeated context: in the author's 2026-08/09 session
archive, 413 of 738 such notices (56%) followed a Bash call of the same session naming
the file, ~600k tokens.

Swallowing a real outside change (another session editing the file in this shared tree)
is worse than paying the tokens, so the notice is cut to one line only when all hold:
- a Bash command of the same loop ran **since the previous model request** (`turn.step`
  counts requests; the notice is computed for the first request after a change);
- it names the file by absolute path, `~` path or the path as the notice shows it, or by its
  path relative to `$.session.cwd()` or to a directory the command `cd`s into
  (`cd ~/x && python3 - <<EOF … Path("sub/f.py")`);
- it plausibly **wrote** it: a redirect into that path, or a writing verb (`sed -i`, `tee`,
  `mv`/`cp`, `patch`, `truncate`, `git checkout/restore/apply/stash/reset`, a
  python/node/perl/ruby script) in the command naming it. `cat`, `jq .`, `git diff`,
  `grep` don't count.
Everything else passes through untouched. The short text replaces the notice in the
transcript row itself (since 0.0.7); the row keeps the engine's snippet in its payload.
Residual risk: a writing command naming the file (e.g. `cp f /tmp/x`,
f being the source) in the same step as an outside edit of f.

Needs `CLAUDE_CODE_ENABLE_FUNCTION_HOOKS=1` (Claude Mods early access, 2.1.271+) and the
plugin installed from this repo's `mods/` marketplace (see `../README.md`): `claude plugin
install own-bash-edit-notice@claude-code-patches` (an installed plugin reaches tmux
teammates; `--plugin-dir` doesn't). Installs are version-keyed copies: bump `version` in
`.claude-plugin/plugin.json` and `claude plugin update` after editing the mod. API
constraints met along the way: no imports but relative files and `"claude-code"`;
`turn.step` needs an `async function*` that `return yield* next(e)`; `$` must be spelled
`$.noun.event(...)` at the call site (no `$.ui?.log`).

Probed 2026-09-25 on 2.1.280 (`probe.sh`: haiku, requests captured by
`probe_logproxy.py`, an outside editor process triggered by marker files):
f.txt `python3 -c "…f.txt…"` → one line; g.txt changed by `mod.sh` (not named) → full;
h.txt `cat h.txt` then an outside edit → full; k.txt `sed -i … k.txt` → one line;
n.txt `cp n.txt /tmp/…` two requests before an outside edit → full. Each decision saw
exactly one candidate command (the debug log's `own-bash-edit-notice:` lines), so
`turn.step` fires before the request's attachments resolve. `prompt.attachment` ~1.4 ms.

0.0.3 (2026-09-26): the `~` form never matched before, because a hooks module has no
`process` (HOME now comes from `$.env.get("HOME")`), so `cat >> ~/x/f <<EOF` kept the full
notice. Re-probed on 2.1.280 with a `~`-path heredoc append, with and without tmux-teammate
CLI flags (`--agent-id/--team-name`): shortened both times.

0.0.4 (2026-09-29): `replay.mts` runs `wrote()` over every archived notice. Over 176 notices
from 09-26 to 09-29, 0.0.3 shortened about 1 in 6. Most misses were `cd <dir> && python3 - <<EOF`
edits naming the file relative to that dir (or `~/dir` + basename, which the absolute-only
directory check missed). 0.0.4 resolves `cd` targets and the cwd instead, and shortens 122 of
the 176. Of the notices still kept, those with a same-request command naming the file are real
outside changes: Overleaf `git pull`s, background-task output files, the probe's outside
editor. The older basename+directory rule is gone: with the `~` form added it matched `c.py`
inside `xc.py`. `test_wrote.mts` holds the positive/negative naming cases; `probe.sh` gained
`sub/q.txt` (`cd` + relative `sed -i`), and passes on 2.1.283 with `--plugin-dir` and installed.

Also checked: the CLI's own "Bash edit diff" (`CLAUDE_CODE_BASH_EDIT_DIFF=1`,
`bashEditDiffEnabled`) records a `bashEditDiff` in the tool result but does not stop the
notice.

0.0.5 (2026-11-21): **forks and resumes now get the same short text.** The engine asks
`prompt.attachment` again for every attachment on resume, and a `--resume --fork-session`
fork is a fresh process with no Bash history, so 0.0.4 kept the full notice there. The fork's
request then differed from its parent's at the first shortened notice, and the fork rewrote
the whole context instead of reading the parent's cache. fable52's first 25 glances
(2026-11-09/10, porch `tools/senses/gate.py`) each rewrote 300-717k tokens this way, $201 of
cache writes, until the mod stopped running in that session. Each shortening is now saved in
`$.store` under a hash of the session cwd plus the original notice, and replayed whenever the
same notice is asked about again, capped at 4000 entries. `probe_fork.sh` tests it with the
installed copy turned off via `--settings`. On 2.1.321, 0.0.4 gave the parent `short` and the
fork `full` (the fork wrote 434 tokens of cache), and 0.0.5 gave `short` in both (the fork wrote
16 tokens and read the parent's whole prefix).

0.0.6 (2026-11-30): the per-notice decision line goes to the debug log alone. On 2.1.321
`$.ui.log` draws in the transcript by default, so every notice put a dim line in the
person's terminal.

0.0.7 (2026-12-02): **the short text is stored in the transcript row, not in `$.store`.**
0.0.5's store is one file for the whole machine, and its replay checked nothing but the
notice's text and the session cwd. A session that reverted a file with `git checkout` got the
short text another session had saved eight days earlier for the same diff, naming a `python3`
command it never ran. The same replay could hide an outside change: `probe_collision.sh` with
`SECOND=old` shows 0.0.6 answering an outside process's edit with "your own Bash command".
The mod now rewrites the notice in a `session.append` hook (door `attachment`), as the engine
stores the row. A resume or a fork reads the short text from its own transcript, and no other
session can get it. Timing differs from `prompt.attachment`: the row is appended before the
next request's `turn.step`, so the candidate commands are those tagged with the current step.
A build that appended it after `turn.step` would match no command and keep the full notice.
Rows stored in full by 0.0.5/0.0.6 still need their saved short text, or every session and
fork from before the update would rewrite its cache once. So the `prompt.attachment` replay
stays, read-only, and an entry is deleted the moment this version keeps the same notice in
full. The replay and the store file can go once sessions from before 2026-12-02 are no longer
resumed. Probed on 2.1.321: `probe.sh` (with the new m.txt case: `cp m.txt …` one request
before an outside edit → full), `probe_fork.sh` (fork wrote 16 tokens), `LEGACY=1
probe_fork.sh` (0.0.6 parent, 0.0.7 fork: short in both, same message prefix),
`probe_collision.sh` (full; `SECOND=old`: short), an interactive session and a subagent.
