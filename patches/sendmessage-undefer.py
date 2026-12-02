#!/usr/bin/env python3
"""CLI patch: load the SendMessage tool up front instead of behind ToolSearch.

SendMessage ships deferred, so an agent that wants to talk to a teammate must
first spend a turn on `ToolSearch select:SendMessage`. That cost lands exactly
where it hurts most: the first thing a lead does after spawning teammates is
message them, and the first thing a teammate does on waking is reply. Deferral
also makes the tool invisible to a model deciding *whether* to delegate at all —
the capability has to be remembered rather than seen.

Same mechanism as monitor-undefer.py. SendMessage's tool object sets
`shouldDefer:!0` inline (`Et({name:eo,searchHint:"send messages to agent
teammates",...,shouldDefer:!0,isReadOnly(e){...}` in 2.1.257's
chunk-yttmavg3.js). The deferral predicate is
`function npe(e){if(e.alwaysLoad===!0)return!1;if(jQn(e))return!1;if(e.isMcp===!0)return!tpe();return e.shouldDefer===!0}`,
and `.shouldDefer` is read at that one site and nowhere else in the bundle, so
flipping the flag to `!1` is both sufficient and side-effect-free — and
`!0`->`!1` is a same-length edit, which the Bun single-file executable requires.

Cost: SendMessage's description + input schema in every request of every
session, teams or not — measured at ~5.2 KB of text, roughly 1.3k tokens.

Why not the config route: `npe` consults an allowlist, `Atr()`, built from
`tengu_non_deferrable_builtins` (a feature value holding a list of tool names,
default empty) plus a server-delivered `non_deferrable_builtins`. Neither is
reachable locally in 2.1.257: the only local override path,
`getEnvironmentOverrides()` / `CLAUDE_INTERNAL_FC_OVERRIDES`, has been
dead-coded upstream — it returns unconditionally before the parse
(`return this.environmentOverridesParsed=!0,this.environmentOverrides;` with the
parsing code unreachable below it), and its sibling `readConfigOverrides()` is
an empty `return`. Reviving that early return is the patch to write if several
more builtins ever need undeferring; for one tool it is a far wider blast radius
than a flag flip.

Anchoring: `shouldDefer:!0` appears 46 times in the binary, so the pattern
carries the neighbouring property that identifies SendMessage specifically
(`isReadOnly` testing `<param>.message`). The parameter name is captured with
JSID rather than spelled out: it was `e` through 2.1.257 and `r` in 2.1.278,
and a literal `e` is exactly the kind of anchor that dies on a rename. To
re-derive after an update:
`scripts/cli-patches/clisrc.py --find 'searchHint:"send messages to agent'`
locates the tool literal and its shouldDefer flag.

2.1.332 rewrote the deferral predicate: a tool with `alwaysLoad` true is never
deferred, and before `shouldDefer` it now checks MCP, a "rare builtins" set
(`tengu_shiny_stardust`, not SendMessage) and a server-delivered defer list
(`tengu_snug_nautilus`, empty by default). SendMessage gained
`get alwaysLoad(){return iK()}`, which is true only for a session whose
messages go through the session service (`sendsViaSessionService`, a remote
transport gated on `tengu_resilient_waffle`); a local terminal session still
gets it deferred. The flag flip is unchanged and `.shouldDefer` still has the
one reader. 2.1.334 adds `classifierOnly:` after `alwaysLoad`, so the pattern
allows any short run of properties between `shouldDefer` and `isReadOnly`. It
also adds a second reader: an MCP server that serves a shipped tool's name
copies that tool's `alwaysLoad` / `shouldDefer`, so such a stand-in for
SendMessage would be loaded up front too.

Idempotency: the patched shape is unique and doubles as the applied-marker.

Contract (cli-patches): stderr reports applied/confirmed, exit 0.
Exit 1 if the patch can't be applied (runner relays the message to Claude).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _binpatch import JSID, apply_patch, candidate_binaries, read_binary, splice

# Properties keep landing between the two (2.1.332 `get alwaysLoad(){…}`, 2.1.334
# `classifierOnly:()=>…`), so the tail allows a short gap that stays inside the
# same tool literal: no statement end, no second `shouldDefer`.
_TAIL = (
    rb",(?:(?!shouldDefer)[^;]){0,300}?"
    rb"isReadOnly\((" + JSID + rb")\)\{return typeof \1\.message"
)
PATTERN = re.compile(rb"shouldDefer:!0" + _TAIL)
PATCHED = re.compile(rb"shouldDefer:!1" + _TAIL)


def main() -> int:
    target = None
    for binp in candidate_binaries():
        data = read_binary(binp)
        if PATCHED.search(data):
            print(f"sendmessage-undefer: confirmed already patched ({binp})", file=sys.stderr)
            return 0
        if PATTERN.search(data):
            target = (binp, data)
            break

    if target is None:
        print(
            f"pattern {PATTERN.pattern!r} not found in any candidate binary "
            f"({[str(p) for p in candidate_binaries()]}) — upstream code changed "
            f"or unknown install layout; re-investigate by unpacking the bundle "
            f"(scripts/cli-patches/clisrc.py --find 'searchHint:\"send messages to agent') "
            f"and reading the SendMessage tool literal for its shouldDefer flag",
            file=sys.stderr,
        )
        return 1

    binp, data = target
    hits = list(PATTERN.finditer(data))
    if len(hits) != 1:
        print(
            f"expected exactly 1 occurrence of the pattern, found {len(hits)} in {binp} "
            f"— upstream code changed; refusing to patch",
            file=sys.stderr,
        )
        return 1

    m = hits[0]
    new = m.group(0).replace(b"shouldDefer:!0", b"shouldDefer:!1")
    assert len(new) == len(m.group(0))
    patched = splice(data, m.start(), m.end(), new)
    assert len(patched) == len(data)

    def _verify(written: bytes) -> None:
        if len(written) != len(data) or not PATCHED.search(written) or PATTERN.search(written):
            raise RuntimeError("post-write verification failed — live binary untouched")

    apply_patch(binp, data, patched, _verify)

    print(
        f"sendmessage-undefer: applied patch to {binp} (pristine backup at {binp}.orig)",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
