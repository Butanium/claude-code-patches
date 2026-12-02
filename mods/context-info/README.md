# context-info (Claude Mod)

Tells the agent how big its context is getting, lets it shorten the context by itself, and
compacts once for it when a turn ends past the window.

Stock Claude Code tells the model nothing about its context size, and only a person can type
`/compact`, `/clear` or `/resume`. A session with automatic compaction off then grows until a
request fails, and an agent that wants a smaller context has to type into its own tmux pane.

## Notices

When the main loop's context passes 300k, 500k, 700k or 900k tokens (70% and 90% of the window
on a model with less than 1M), the model reads one line, modelled on the AI Village harness:

> [Context info] Your context is now about 512,000 tokens (it passed 500,000) of a 1,000,000
> window. This is just fyi, feel free to continue what you're doing or plan a context
> adjustment (tools `mcp__context-info__compact`, `mcp__context-info__clear_with_handoff`,
> `mcp__context-info__hop` through ToolSearch; the successor-context skill). No need to mention
> it to the person.

- Each threshold is announced once. It is announced again only after the context fell more than
  50k tokens below it (10% of a small window), so after a compaction, a clear or a hop.
- The line is a transcript row, appended right after the tool result of the step that crossed
  the threshold. A crossing in a turn's final answer is announced at the next tool result.
- The highest announced threshold is kept per session id in the plugin store. A session the
  store does not know starts with nothing announced: a 600k session resumed after the install
  gets one notice, and a fork gets one repeat of its parent's.
- The person sees one dim transcript line per notice.

## Tools

Three deferred tools, allowed without a permission prompt, main conversation only. A call only
arms the action; it runs 200 ms after the turn ends.

| tool | what happens after the turn |
|---|---|
| `compact({ instructions?, then? })` | the conversation is compacted as `/compact` does, then the model is prompted with `then` (default "Continue what you were doing.") |
| `clear_with_handoff({ handoff_path, note? })` | `/clear`, then the fresh conversation is prompted to read the handoff file first; the prompt names the old session |
| `hop({ session_id, rest?, welcome?, force? })` | `/resume <session_id>` onto a successor written by `ctxplan apply` (successor-context skill), then a welcome prompt unless `rest` |

What stops an armed action, with the model told why in a row or a prompt:

- **A later tool call in the same turn** cancels a clear or a hop: the handoff or the successor
  would miss that work.
- **Anything that arrives** from the step of the arming call to the turn's end cancels a clear
  or a hop: a prompt (the person's or another mod's), a task notification, a team message.
- **A compaction** is withdrawn only by a prompt from the person. Past anything else it stays
  armed and runs at the next turn end.
- **Esc** drops any armed action, silently.

A turn that ends in an API error or a classifier refusal still runs the action. A Stop hook
that refuses to end the turn (`/goal`) delays it until the turn really ends.

Checks at the call: `compact` refuses under 20% of the window; `clear_with_handoff` refuses a
missing or empty handoff file; `hop` refuses a transcript that is not in the project's session
folder, and one without a `ctxplan` record written during the current turn from this session,
unless `force` is true.

While this mod has an action armed at a turn end, it vetoes compactions asked by other mods
(session-autocompact fires at the same moment).

## Past the window

A turn that ends with "Prompt is too long" (the API's context-limit error, or the CLI's own
"Context limit reached" block before sending) leaves the model unable to call any tool, and every
later wake fails the same way. The mod then compacts once, 200 ms after that turn, and prompts the
model with the input the failed turn started with: the engine drops that prompt, so a wake would
be lost. If the session is still past the window after this compaction, nothing more happens until
a turn ends normally. Terminal, desktop app and Remote Control sessions only, as for `compact`.

## Clear, hop and the rest of the session

- Background tasks keep running across a clear, and their notifications reach the new
  conversation after the handoff prompt (probed with jobs ending 1 to 4 s after the turn).
- The switch itself takes about 0.1 s. A prompt the engine submits in it (typed, a task
  notification, a team message) is dropped and submitted again in the new conversation as the
  person's (the engine also leaves a typed one in the prompt box as a draft). Seen for typed
  prompts; for notifications and team messages it follows from the code, as none arrived inside
  the window in the probes.
- `/goal`: a hop keeps the goal (resume restores it from the successor's transcript, a ctxplan
  successor's too); a clear drops it. This rarely matters: an armed action waits for the turn's
  real end, which with a goal set comes when its check finds the condition met, which clears the
  goal. A goal outlives such a turn end only when its check failed, and then a clear loses it.
  While the check says "not met", the model goes on, and its next tool call cancels a clear or
  hop as usual.

## Where it works

| session | notices | compact | clear | hop |
|---|---|---|---|---|
| terminal, in or out of tmux; lead or pane teammate | yes | yes | yes | yes |
| Claude desktop app (`CLAUDE_CODE_ENTRYPOINT=claude-desktop`) | yes | yes | yes | refused |
| started by `claude rc`, Remote Control (`CLAUDE_CODE_ENVIRONMENT_KIND=bridge`) | yes | yes | yes | refused |
| `-p` run, Agent SDK | yes | refused | refused | refused |
| subagent, in-process teammate | no | refused | refused | refused |

The desktop app and Remote Control sessions have no `/resume`, and the app only opens sessions
it created itself (its host tools answer "No session with id …" for a ctxplan successor). A
`-p` run is meant to end with its turn, so nothing may run after it.

## Prompt cache

Everything the model reads from the mod is a transcript row, a submitted prompt or a tool
result, stored where the live request reads it. A `--resume` or `--fork-session` process
rebuilds the parent's request, with or without the mod loaded. The tools are deferred and
registered in every session, so sessions started before the install keep their system prompt
and tools, and a headless fork sends the same tools as its parent. One exception: a fork run
without the mod cannot offer a mod tool its parent had loaded, so its `tools` differ.

## Files

- `hooks/register.ts`: the module. `hooks/register.test.ts`: `claude plugin test .` (thresholds,
  re-arming, environments, notice text).
- `probe.py`: end to end against the mock Messages API of `../../tests/_harness.py`, no tokens.
  An interactive session in a sandboxed config plays scripted turns with scripted context
  sizes. Phases: `notice`, `compact`, `compact_wait`, `cancel_tool`, `cancel_prompt`, `clear`,
  `hop`, `hop_ctxplan` (the real path: `ctxplan apply` in the turn, then the tool, unforced), `goal` (a Stop hook blocks the turn end once), `headless` (`-p`, and a stream-json host
  with the desktop app's or Remote Control's environment; `--host-binaries` adds the desktop
  app's CLI build), `team` (a lead and a pane teammate clear and hop, then exchange messages),
  `goal_real` (a real `/goal` across a clear, a forced hop and a ctxplan hop), `past_window`
  (the mock answers the context-limit error), `switch_arrivals` (background jobs finishing
  around a clear; prints where each notification landed, no checks).
  `--beside midturn-team-messages,session-autocompact,prompt-queue` loads other mods with it;
  `--permission-mode acceptEdits` runs without skipping permissions. After notices, compactions
  and clears it forks the session with and without the mod and diffs the fork's first request
  against the parent's last.
- `test_live.py`: the real API, Haiku, a few small requests. A real model clears itself through
  the tool and its continuation reads the handoff; forks taken after a tool load read the
  parent's cache.

Results on 2.1.321 (and the desktop app's 2.1.332 for `headless`), 2026-12-01: every probe
check passes, alone and beside the three mods above, and `test_live.py` passes (forks after a
tool load read 56.7k tokens from cache and wrote 1.7k, with and without the mod).
2026-12-02, 2.1.321, after the past-the-window change: `goal_real` and `past_window` pass, the
default phases plus `compact_wait`, `goal` and `hop_ctxplan` pass (40 checks), `test_live.py` passes.

## Not covered

- Hop in the desktop app and in Remote Control sessions.
- A compaction past the window whose summariser request is itself over the window (the mock
  answers it); it fails, is logged, and no prompt follows.
