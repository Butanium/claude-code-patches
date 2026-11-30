# midturn-team-messages (Claude Mod)

A team message that reaches a busy session reaches its model at the next step of the
running turn, and only once.

Stock Claude Code holds a teammate's message until the receiving session ends its turn,
then starts a new turn with it, so a "stop, the plan changed" lands after the work is
done. A PostToolUse hook in the author's setup (`hooks/midturn_messages.py` of
claude-code-hooks) injected such messages mid-turn, but could not stop the engine's own
delivery at the end of the turn. Sessions then got every mid-turn message twice and
answered the second copy with a turn of its own ("Already landed: this is a repeat").

What the mod does, for the main loop of each interactive session (lead or pane teammate;
`-p` and stream-json hosts such as the desktop app deliver team messages through another
queue and are left alone, untested):
- A plain-text team message that arrives while a turn runs is taken at `session.receive`,
  so the engine never queues it.
- When the last tool result of the running step is stored, the held messages are appended
  as one user row, `<teammate-message teammate_id="...">` blocks as the engine writes
  them. The next request carries them. The row is not drawn, so each message also gets one
  dim transcript line: `Message from @name, delivered mid-turn: <first 200 characters>`.
- A message still held when the turn ends goes out as a turn of its own through
  `$.prompt.submit`. It is drawn as "Message from @name", as the engine draws its own.
- A message that arrives while the session is idle is left to the engine.
- Protocol frames (JSON with a `type`: idle pings, shutdown requests) and deliveries to
  subagents or in-process teammates pass through untouched.
- If `midturn_messages.py` is still wired, its copy is replaced by a one-line stub in the
  row the model reads, so the message is read once, from this mod.

## Prompt cache

Every change the model sees is a transcript row: the taken message never becomes one, the
appended row and the submitted turn are stored as the live request reads them, and the
hook's rewritten context is stored in the row's rendering. A `--resume` or
`--fork-session` process rebuilds the parent's request exactly and reads its cache, with or
without the mod loaded. The probe checks this.

The append has to happen while the step's last tool result is being stored. A row appended
later in the step (at `turn.step`) is written to the transcript at once, after that result,
but the running loop only picks it up after the next tool batch. The live request and the
transcript then disagree, and the live session reads the message one step late (observed
on 2.1.321).

## Files

- `hooks/register.ts`: the module. `hooks/register.test.ts`: `claude plugin test .`.
- `probe.py`: end to end, against the mock Messages API of `../../tests/_harness.py`, no
  tokens. An interactive lead spawns a pane teammate, runs a turn of two `sleep`s and a
  slow answer, and the probe writes three messages into the lead's inbox file: during the
  first sleep, during the answer, and while idle. It prints the requests, the transcript
  rows and the mod's log, then forks the lead with `-p --resume --fork-session`, with and
  without the mod, and diffs the fork's first request against the parent's last one.
  `--with-hook` also wires `midturn_messages.py` and feeds its side channel. `--no-mod`
  runs the lead stock.

Result on 2.1.321, both arms: the first message is in the request right after the first
sleep's result, the second arrives as one turn after the busy turn, the third is delivered
by the engine, each appears once in the last request, and both forks repeat the parent's
conversation message for message.

Needs `CLAUDE_CODE_ENABLE_FUNCTION_HOOKS=1` and an install from this marketplace
(`claude plugin install midturn-team-messages@claude-code-patches`), which reaches pane
teammates. Installs are version-keyed copies: bump `version` and `claude plugin update`
after an edit.
