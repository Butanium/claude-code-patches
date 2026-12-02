#!/usr/bin/env python3
"""CLI patch: drop an agent's interim task-notifications to the main session.

A background agent that ends a turn while its own background work (a Bash job
run in the background, a Monitor) is still running sends the session a
task-notification, and does so again every time that work wakes it and it stops
again. Each one starts a new turn of the main session, so an agent babysitting
an upload or a training run can wake the lead dozens of times with results like
"Upload running at about 165 MB/s". The CLI marks these with the note "This
agent stopped with background work of its own still running ... the result
below may be interim." (2.1.293, `enqueueAgentNotification`):

    Ne=a_t({ownerAgentId:Ue,keepaliveReason:`agent:${e}`,delivering:Ce,taskRegistry:w}); ...
    let Ye=Ue===void 0||Ne===Ue, ... ,
        $t=s==="completed"&&VVr(xe)?"This agent stopped with background work ...":"A task-notification fires ...",
        zt=aa({...body:`<note>${$t}</note>${Rt}...`});
    ea({value:Ye?zt:rEn(zt),mode:"task-notification",...,agentId:Ne,...},{turnAttribution:"inherit"})

`Ue` is the agent's owner. For an agent the main session started it holds the
main session's id, which is not a task in the registry `w`; an agent started by
another agent has that agent's task there. `a_t` routes on the same distinction.
The edit skips the enqueue for the interim kind when the owner is not a task:

    $t=s==="completed"&&VVr(xe)?"<shorter interim note>":"A task-notification fires ...",zt=...;
    s==="completed"&&VVr(xe)&&!w.get(Ue)||/*marker*/ea({value:...

Since 2.1.299 the condition is bound once, right after the owner check
(`pt=s==="completed"&&WZr(Be),` … `Yt=pt?"This agent stopped…"`), and the guard
reuses that variable: `pt&&!w.get(tt)||/*marker*/rl({value:...`. The interim
note also grew to two sentences, which pays for the edit on its own.

Since 2.1.304 the enqueue is the body of an arrow that runs at once or is
deferred while a hook holds the main session (`let vo=()=>Ya({...}),dn=...,
wo=()=>dn()?eW(wo):vo();wo()`). The guard goes at the head of that body:
`let vo=()=>mt&&!w.get(Ye)||/*marker*/Ya({value:...`, so a deferred interim
notification is dropped when its turn comes. Nothing reads `vo`'s return value.

2.1.317 adds a `...toolsUsed` spread before `mode:`, and a `waitingNoticeRecipient`
update before the arrow that turns a repeated "waiting on background work"
placeholder into a non-waking handback pointer. That update stays above the
guard. The field's only reader is that enqueue's handback check, which the guard
skips along with the rest of the call.

2.1.326 moves the enqueue and its defer loop into a helper shared with the
takeover notice (`function ZNs(e,n,r){...Ya({...r(),mode:"task-notification",...})}`),
called last in the notification function as `ZNs(e,St,()=>({value:At?Hn:mFo(Hn),...}))`.
The guard goes on that call: `Pt&&!N.get(kt)||/*marker*/ZNs(e,St,...)`. The
skipped part of the helper only reads two registries (spawn provenance, unnamed
steered agents) before the enqueue, so an interim notification is now dropped
before the defer loop instead of when its turn comes.

2.1.330 can address one notification to several recipients: the owner and the
task's `askers` (earlier owners still waiting on it, kept when another caller
resumes the agent). The owner's route is bound first (`let Gt=jt?ot():sn,Jt=
g==="completed"&&zTe(vt);`, `ot()` being the main session's id), and the end of
the function enqueues once per recipient:
`for(let ls of Rs)if(ls!==ct)MZr(e,ls,()=>Ps(ls));`. The guard moves onto that
`if`, per recipient: `if(ls!==ct&&!(Jt&&ls===ot())/*marker*/)MZr(...)`. So the
main session's copy of an interim notification is dropped and an agent
recipient's copy is kept. One case changed: an interim notification from an
agent whose owning agent is gone used to be routed to the main session and kept
(the owner was still a task in the registry); it is now dropped like any other
interim notification to the main session. The non-waking pointer the main
session gets when one of its agents now reports to another agent (gated on the
`tengu_moonlit_peacock` flag and on interactive mode) is left alone.

2.1.332 can deliver an agent's report to the main session as a chat message
from the agent instead of inside the notification (`asMessage`, gated on a
flag; the notification then says "Its result was sent to you as a message from
this agent."). The message object is built before the loop and passed to the
enqueue helper as a fourth argument (`mdn(e,ys,()=>qn(ys),Lo)`), which enqueues
it inside the same deferred callback as the notification. The guard is
unchanged and skips both, so an interim report is dropped in either form. The
auto-mode review bookkeeping of a flagged report runs while the message is
built, above the guard, as in stock.

What still arrives:
- The notification an agent sends when it stops with no background work left,
  and failure / stop notifications. These are byte-identical to stock.
- Interim notifications of an agent started by another agent (a subagent or an
  in-process teammate). That notification is what wakes the owner, so it is kept
  (with the shorter note).
- Anything the agent sends with SendMessage.

What is lost: everything an agent says by ending a turn in plain text while a
child of its own is alive. "Interim" only means "a background child is still
running", not "the agent isn't done". An agent that finishes its work but
leaves a child behind (a dev server, a persistent Monitor, an upload it doesn't
wait for) sends only interim notifications, so its completion report is dropped
too, and the session hears from it only through SendMessage.

Task state is untouched: the notified stamp (`r3`) and the keepalive release
(`a_t`) run before this code, and nothing after the enqueue touches the
registry. A skipped interim enqueue also skips its handback pointer (`tdt`),
which only matters for a notification the session would not have woken for.

Dropping was chosen over delivering without a wake. Marking the command
`passive:!0` or `shouldQuery:!1` instead did not stop the wake in a stream-json
session (the Desktop app's mode) on 2.1.293. For `passive`, the print runtime's
fallback head-taking (`dequeueOrphansFirst`) seems to take the item anyway;
the `shouldQuery` failure was not traced. Delivering every interim result on
the next turn would also pile up stale progress lines. A cleaner variant
(deliver without waking, keep only the latest interim per agent) is in IDEAS.md.

Bytes: the interim note is shortened (same meaning) to pay for the guard; the
remainder is the marker comment and space padding, outside any string. The
marker is the idempotency signal.

Re-investigation anchor if this stops applying after an update: the string
"This agent stopped with background work of its own still running" and the
`ea({value:...,mode:"task-notification",...})` call after it (since 2.1.326 a
call to the helper that builds that object, since 2.1.330 inside a loop over
recipients).

Contract (cli-patches): stderr reports applied/confirmed, exit 0.
Exit 1 if the patch can't be applied (runner relays the message to Claude).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _binpatch import JSID, apply_patch, candidate_binaries, read_binary, splice

MARKER = b"[itn5K interim notif dropped]"
NOTE_HEAD = b"This agent stopped with background work of its own still running"
SHORT_NOTE = (
    b"This agent stopped with background work of its own still running and may notify again"
    b" later; the result below may be interim."
)

_HEAD = (
    rb"(?P<ne>" + JSID + rb")=" + JSID + rb"\(\{ownerAgentId:(?P<ue>" + JSID + rb"),keepaliveReason:.{0,80}?"
    rb",taskRegistry:(?P<reg>" + JSID + rb")\}\);.{0,600}?"
    rb"let (?P<ye>" + JSID + rb")=(?P=ue)===void 0\|\|(?P=ne)===(?P=ue),"
)
# ≤ 2.1.299 the call is a statement after `);`. Since 2.1.304 it is the body of
# an arrow (`let vo=()=>Ya({...})`, run now or deferred by `wo()`), and a
# `...hook&&{scheduledByPlugin:…}` spread sits before skipAttachments. 2.1.317
# adds a `...tools&&{toolsUsed:…}` spread before `mode:`.
_NOTE = (
    rb'"(?P<note>' + re.escape(NOTE_HEAD) + rb'[^"]*)"'
    rb':"A task-notification fires each time[^"]*",.{0,1500}?(?:\);|;let ' + JSID + rb"=\(\)=>)"
)
_CALL = (
    rb"(?P<call>" + JSID + rb"\(\{value:(?P=ye)\?" + JSID + rb":" + JSID + rb"\(" + JSID + rb"\),(?:\.\.\.[^;]{0,120}?\},)?"
    rb'mode:"task-notification",[^;]{0,300}?skipAttachments:!0,priority:' + JSID + rb",agentId:(?P=ne),)"
)
# 2.1.299: the interim condition is bound to a variable right after the owner
# check (`pt=s==="completed"&&WZr(Be),`) and the note is `Yt=pt?"…"`. The guard
# then reuses that variable. Tried first.
SITE_HOISTED = re.compile(
    _HEAD
    + rb"(?P<cond>" + JSID + rb")=" + JSID + rb'==="completed"&&' + JSID + rb"\(" + JSID + rb"\),.{0,1500}?"
    rb",(?P<t>" + JSID + rb")=(?P=cond)\?" + _NOTE + _CALL,
    re.DOTALL,
)
# ≤ 2.1.295: the condition is inline in the note's ternary.
SITE_INLINE = re.compile(
    _HEAD + rb".{0,1500}?"
    rb",(?P<t>" + JSID + rb")=(?P<cond>" + JSID + rb'==="completed"&&' + JSID + rb"\(" + JSID + rb"\))\?"
    + _NOTE + _CALL,
    re.DOTALL,
)
# 2.1.326: the enqueue lives in a helper shared with the takeover notice; the
# notification function's last statement calls it with the value as an arrow
# (`});ZNs(e,St,()=>({value:At?Hn:mFo(Hn),...}))`). The guard goes on that call.
SITE_HELPER = re.compile(
    _HEAD
    + rb"(?P<cond>" + JSID + rb")=" + JSID + rb'==="completed"&&' + JSID + rb"\(" + JSID + rb"\),.{0,2500}?"
    rb",(?P<t>" + JSID + rb")=(?P=cond)\?"
    rb'"(?P<note>' + re.escape(NOTE_HEAD) + rb'[^"]*)"'
    rb':"A task-notification fires each time[^"]*",.{0,2500}?\}\);'
    rb"(?P<call>" + JSID + rb"\(" + JSID + rb",(?P=ne),\(\)=>\(\{value:(?P=ye)\?" + JSID + rb":" + JSID
    + rb"\(" + JSID + rb"\),)",
    re.DOTALL,
)
# 2.1.330: one enqueue per recipient (owner + askers). The guard goes inside the
# loop's `if`, so the match ends right after `if(<r>!==<id>` and the guard is
# appended there.
SITE_ASKERS = re.compile(
    rb"let " + JSID + rb"=" + JSID + rb"\?(?P<main>" + JSID + rb")\(\):" + JSID + rb","
    rb"(?P<cond>" + JSID + rb")=" + JSID + rb'==="completed"&&' + JSID + rb"\(" + JSID + rb"\);.{0,3000}?"
    rb",(?P<t>" + JSID + rb")=(?P=cond)\?"
    rb'"(?P<note>' + re.escape(NOTE_HEAD) + rb'[^"]*)":.{0,4000}?'
    rb"for\(let (?P<r>" + JSID + rb") of " + JSID + rb"\)if\((?P=r)!==" + JSID
    + rb"(?=\)" + JSID + rb"\(" + JSID + rb",(?P=r),\(\)=>" + JSID + rb"\((?P=r)\)(?:," + JSID + rb")?\))",
    re.DOTALL,
)
SITES = (SITE_ASKERS, SITE_HELPER, SITE_HOISTED, SITE_INLINE)
# Every site contains the note as a JS string literal and spans well under this
# many bytes on each side of it; scanning only these windows takes the search
# from ~11 s per site over the whole binary to milliseconds.
WINDOW = 8000


def site_matches(site: re.Pattern, data: bytes) -> list[re.Match]:
    seen: dict[int, re.Match] = {}
    i = data.find(b'"' + NOTE_HEAD)
    while i != -1:
        for m in site.finditer(data, max(0, i - WINDOW), i + WINDOW):
            seen.setdefault(m.start(), m)
        i = data.find(b'"' + NOTE_HEAD, i + 1)
    return list(seen.values())


def build(m: re.Match) -> bytes:
    old = m.group(0)
    o = m.start()
    if "r" in m.re.groupindex:  # per-recipient loop (2.1.330+): skip the main session's copy
        guard = b"&&!(" + m["cond"] + b"&&" + m["r"] + b"===" + m["main"] + b"())"
        ins = m.end()
    else:  # single enqueue: skip it when the owner is not a task (main-started agent)
        guard = m["cond"] + b"&&!" + m["reg"] + b".get(" + m["ue"] + b")||"
        ins = m.start("call")
    head = old[: m.start("note") - o] + SHORT_NOTE + old[m.end("note") - o : ins - o] + guard
    tail = old[ins - o :]
    pad = len(old) - len(head) - len(b"/*") - len(MARKER) - len(b"*/") - len(tail)
    if pad < 0:
        raise RuntimeError(f"replacement is {-pad} bytes longer than the site; shorten SHORT_NOTE")
    new = head + b"/*" + MARKER + b" " * pad + b"*/" + tail
    assert len(new) == len(old), (len(new), len(old))
    return new


def main() -> int:
    target = None
    for binp in candidate_binaries():
        data = read_binary(binp)
        if MARKER in data:
            print(f"interim-task-notif: confirmed already patched ({binp})", file=sys.stderr)
            return 0
        matches = next((ms for ms in (site_matches(s, data) for s in SITES) if ms), [])
        if not matches:
            continue
        if len(matches) != 1:
            print(
                f"expected exactly 1 enqueue-site match, found {len(matches)} in {binp} — upstream "
                f"code changed; re-investigate around {NOTE_HEAD.decode()!r} in the binary",
                file=sys.stderr,
            )
            return 1
        target = (binp, data, matches[0])
        break

    if target is None:
        print(
            f"enqueue site not found in any candidate binary "
            f"({[str(p) for p in candidate_binaries()]}) — upstream code changed or unknown "
            f"install layout; re-investigate around {NOTE_HEAD.decode()!r} and the "
            f'ea({{value:...,mode:"task-notification",...}}) call after it',
            file=sys.stderr,
        )
        return 1

    binp, data, m = target
    try:
        new = build(m)
    except RuntimeError as e:
        print(f"interim-task-notif: {e}", file=sys.stderr)
        return 1
    patched = splice(data, m.start(), m.end(), new)
    assert len(patched) == len(data)

    def _verify(written: bytes) -> None:
        still = any(site_matches(s, written) for s in SITES)
        if len(written) != len(data) or MARKER not in written or still:
            raise RuntimeError(
                f"post-write verification failed (len={len(written)} want={len(data)}, "
                f"marker={MARKER in written}, site_still_present={still})"
                f" — live binary untouched"
            )

    apply_patch(binp, data, patched, _verify)
    print(
        f"interim-task-notif: applied patch to {binp} (interim notifications from agents the "
        f"main session started are no longer enqueued; pristine backup at {binp}.orig)",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
