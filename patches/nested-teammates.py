#!/usr/bin/env python3
"""CLI patch: let a teammate spawn teammates of its own, which know who spawned them.

Stock behavior (2.1.321 and 2.1.332): the team roster is flat. A teammate's Agent
call with `name` throws "Teammates cannot spawn other teammates — the team roster
is flat", and the Agent prompt tells teammates the `name` parameter is not
available. Everything below that gate already works from a teammate process: it
has the team in its app state, and spawnTeammate opens a pane in the same tmux
window, writes the member entry to the team config and registers the new pane
with the spawner's own task list.

What a nested teammate needs besides the gate, and what each edit does
(`spawner` = the teammate that made the Agent call):

  E1  Agent tool gate: only in-process teammates are refused now; pane teammates
      fall through to the normal teammate spawn. The same statement stashes this
      process's agent name in `Date.nTs` (undefined for the lead).
  E2  Agent tool prompt, the pane-teammate branch: says what `name` does for a
      teammate instead of "not available".
  E3  spawnTeammate's pane-id update of the new member entry also writes
      `spawnedBy: Date.nTs`. The team config is where the spawn tree lives;
      JSON drops the undefined key, so lead spawns write exactly what stock writes.
  E4  The spawn prompt goes into the new teammate's inbox `from` the spawner
      (stock: always "team-lead"), so it arrives as
      <teammate-message teammate_id="<spawner>"> and the teammate replies there.
  E7  At teammate startup (computeInitialTeamContext) the teammate reads its own
      member entry and stashes its spawner in `Date.nTp`.
  E5  A shutdown approval (`shutdown_approved` frame) goes to the spawner, read
      from the member entry right there (stock: team-lead). The confirmation
      text in the tool result no longer names team-lead.
  E6  A shutdown rejection goes to `Date.nTp || team-lead`.
  E12 SendMessage accepts a shutdown_response addressed to the spawner as well
      as to team-lead (stock rejects any `to` but team-lead). Either way the
      frame goes where E5/E6 send it.
  E11 The "turn failed" idle notification goes to `Date.nTp || team-lead`.
  E8  The inbox poller processes shutdown approvals in any team session, not only
      the lead's (stock drops them in teammates). It acts only on teammates in
      the session's own roster (the ones it spawned): kills the pane, removes the
      member from the team config, tells the spawner "<name> has shut down".
  E9  When a teammate exits, it closes the panes of the teammates it spawned and
      removes them from the roster, the way the lead's exit closes its own
      teammates' panes (stock cleanup returns early for a non-lead).
  E10 When the lead exits, its cleanup also closes the panes of nested members
      (any member with `spawnedBy`); stock only closes panes the lead spawned.

2.1.332 adds lead-signed teammate messages (gate `tengu_tranquil_rain`, on unless
the server turns it off). The spawning process generates an ed25519 key pair per
pane teammate and passes the public key as `--lead-verify-key`; the teammate
trusts a message "from team-lead" only with a valid signature, treats an unsigned
shutdown_request as forged, and only the lead may send shutdown requests. A
spawner already holds its teammates' private keys, so these edits make it their
lead (they apply only to binaries that have the mechanism):
  F12 Entries a spawner writes under its own name are signed, and a teammate
      accepts its spawner's name (`Date.nTp`) as a lead name when verifying.
  F3  A pane teammate may send a shutdown_request to a teammate whose key it
      holds, and records it as a lead request, so the approval is accepted.
  F5  The inbox poller classifies shutdown approvals in teammates too (2.1.332
      skips them there; E8 then processes them).

Phase 2 (2026-12-02) rewrites some of the output of the edits above, so a binary patched
by the first version of this script is upgraded in place; a fresh binary gets phase 1, then
phase 2. Every phase-2 edit keeps the phase-1 signature of the region it rewrites.
  G1  (E1) The gate is gone: in-process teammates (the desktop app runs every teammate
      in-process) spawn teammates too. Also stashes this process's own lead-verify key
      list, minus its timestamp, in `Date.nTk`.
  G2  Agent tool prompt, in-process-teammate branch: says what `name` does.
  G3  The in-process spawner records `spawnedBy` (the spawning teammate's name, from its
      tool-use context) in the member entry and passes it to the runner as the sender of
      the first message.
  G4  (E3) The pane-id update keeps a `spawnedBy` already in the entry when this process
      has no agent name (2.1.321's in-process spawner calls it after writing the entry).
  G5  (E5) Where a shutdown approval goes. In-process: to team-lead, whose process runs
      the teammate and removes it (phase 1 sent it to the spawner and left the spawner's
      name in the lead process's `Date.nTp`). Pane: to whoever sent the request (Z1),
      else to the spawner. When that isn't the spawner, the spawner also gets a plain
      "I have shut down." from the teammate. A failed team-config read is retried.
  G9  (E6) A shutdown rejection goes to whoever sent the request, else to the spawner.
  G10 (E12) An in-process teammate may address its shutdown_response to anyone, its
      spawner included (stock: team-lead only; G5 decides where the frame goes).
  Z1  A pane teammate records who sent the shutdown request it received in `Date.nTq`
      (2.1.332+: only a verified one).
  Z4  When a session's inbox poller processes a shutdown approval, it removes the member
      from the team config by name even when it isn't in its in-memory roster, and posts
      the usual "<name> has shut down." notice either way: the lead gets one from a nested
      teammate it asked to shut down itself.
  G11 When an in-process teammate approves its shutdown, the in-process teammates it
      spawned, and theirs (from the team config), are stopped too: their loops are aborted
      and each sends the lead's process a shutdown confirmation, which Z4 processes.
2.1.332+ only (lead-signed messages), so that the lead, and any spawner, can reach a
teammate further down the tree: a spawner passes its teammate a list of verify keys, the
one it generated for that teammate followed by its own list. A teammate trusts a signature
by any key in its list. A signer that holds no key for the recipient signs with its key
for the nearest ancestor it holds one for. Private keys never leave the process.
  G6  The key-list parser reads the first key (stock: the string must be exactly one key).
  G7  A spawner appends `Date.nTk` to the key it generates; the signer looks the
      recipient up in `Date.nTr` first; the verifier accepts any key in the list.
  G8  Before a write the signer would sign, the mailbox writer walks `spawnedBy` in the
      team config from the recipient up to a member whose key it holds and records that
      route in `Date.nTr` (the recipient itself when it holds its key).

Not changed: permission and plan-approval requests still go to team-lead, which is where
the human answers them (on 2.1.332+ the answer reaches a nested teammate through G8).
The in-process cascade (G11) runs when the teammate approves a shutdown request; an
in-process teammate that ends through its idle timeout leaves its teammates running.

Bytes: every edit pays for itself inside its own region, from log or error
strings in the same function (named in each builder below).

Upgrades: each edit has a byte string (or regex) that only its applied form
contains, checked absent from stock on first apply. A binary patched by an
older version of this script gets only the edits it lacks.

Contract (cli-patches): stderr reports applied/confirmed, exit 0.
Exit 1 if the patch can't be applied (runner relays the message to Claude).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _binpatch import JSID, apply_patch, candidate_binaries, read_binary

MARKER = b"/*nT5st"
SELF = b"Date.nTs"     # this process's agent name (teammates only)
PARENT = b"Date.nTp"   # this teammate's spawner (teammates only)
J = JSID


class Moved(RuntimeError):
    pass


def one(rx: re.Pattern, data: bytes, what: str, counts=(1,)) -> list[re.Match]:
    ms = list(rx.finditer(data))
    if len(ms) not in counts:
        raise Moved(f"{what}: expected {' or '.join(map(str, counts))} match(es), found {len(ms)}")
    return ms


def fit(region_len: int, parts: list[bytes], pad_at: int, what: str) -> bytes:
    """Join parts, inserting spaces at index pad_at so the result is region_len long."""
    fixed = sum(len(p) for p in parts)
    pad = region_len - fixed
    if pad < 0:
        raise Moved(f"{what}: replacement is {-pad} bytes too long")
    out = b"".join(parts[:pad_at]) + b" " * pad + b"".join(parts[pad_at:])
    assert len(out) == region_len
    return out


# --- E1: Agent tool gate -------------------------------------------------------
E1 = re.compile(
    rb"if\(\((?P<he>" + J + rb")\|\|!!(?P<u0>" + J + rb")\(\)\)&&(?P<nm>" + J + rb")&&!(?P<zn>" + J
    + rb")\(\)\)throw (?P<m>" + J + rb")\(\"subagent_launch\",\"subagent_nested_teammate\"\),new (?P<err>" + J
    + rb")\(\"Teammates cannot spawn other teammates \\u2014 the team roster is flat\. To spawn a "
    rb"subagent instead, omit the `name` parameter\.\"\);"
)
E1_MSG = b"In-process teammates cannot spawn teammates. To spawn a subagent instead, omit the `name` parameter."


def e1(data: bytes):
    (m,) = one(E1, data, "E1 Agent gate (subagent_nested_teammate)")
    g = m.group
    head = (b"if(" + SELF + b"=" + g("u0") + b"()?.agentName," + g("he") + b"&&" + g("nm") + b"&&!" + g("zn")
            + b"())throw " + g("m") + b'("subagent_launch","subagent_nested_teammate"),new ' + g("err")
            + b'("' + E1_MSG + b'");')
    return [(m.start(), m.end(), fit(m.end() - m.start(), [head, MARKER, b"*/"], 2, "E1"))]


# --- E2: Agent prompt, pane-teammate branch -------------------------------------
E2_OLD = (b"`\n- The name parameter is not available in this context \\u2014 teammates cannot spawn other "
          b"teammates. Omit it to spawn a subagent.`")
E2_NEW = (b"`\n- With name set, the agent joins your team as your own teammate: it reports to you and stops "
          b"when you exit.`")


def e2(data: bytes):
    if data.count(E2_OLD) != 1:
        raise Moved(f"E2 Agent prompt line: expected 1, found {data.count(E2_OLD)}")
    s = data.index(E2_OLD)
    return [(s, s + len(E2_OLD), fit(len(E2_OLD), [E2_NEW, b"/*", b"*/"], 2, "E2"))]


# --- E3: member entry gets spawnedBy ------------------------------------------
E3 = re.compile(rb"(?P<y>" + J + rb")\.tmuxPaneId=(?P<r>" + J + rb")\.tmuxPaneId,(?P=y)\.backendType=(?P=r)\.backendType\}")


def e3(data: bytes):
    (m,) = one(E3, data, "E3 member pane-id update (x.tmuxPaneId=r.tmuxPaneId,x.backendType=r.backendType)")
    new = b"Object.assign(" + m.group("y") + b"," + m.group("r") + b",{spawnedBy:" + SELF + b"})"
    return [(m.start(), m.end(), fit(m.end() - m.start(), [new, b"}"], 1, "E3"))]


# --- E4: spawn prompt from the spawner -----------------------------------------
E4 = re.compile(
    rb"\{from:(?P<bl>" + J + rb"),(?P<mid>text:" + J + rb",timestamp:new Date\(\)\.toISOString\(\)\}," + J + rb","
    + J + rb"\.storageV5\)===void 0\)throw " + J + rb"\(\"subagent_launch\",\"subagent_teammate_prompt_write_failed\"\),new "
    + J + rb"\(`Failed to write initial instructions to \$\{" + J + rb"\}'s inbox \\u2014 spawn aborted`,)"
    rb"\"spawnMultiAgent: failed to write initial teammate instructions \\u2014 spawn aborted\"\)"
)


def e4(data: bytes):
    # 2.1.321 has two pane spawners (split pane, separate window); 2.1.330+ has one.
    out = []
    for m in one(E4, data, "E4 spawn prompt inbox write (subagent_teammate_prompt_write_failed)", (1, 2)):
        parts = [b"{from:" + SELF + b"||" + m.group("bl") + b"," + m.group("mid"),
                 b'"spawnMultiAgent: initial instructions not written"', b")"]
        out.append((m.start(), m.end(), fit(m.end() - m.start(), parts, 2, "E4")))
    return out


# --- E5: shutdown approval to the spawner --------------------------------------
E5 = re.compile(
    rb"if\((?P<v>" + J + rb")\)(?P<y>" + J + rb")=(?P=v)\.tmuxPaneId,(?P<k>" + J + rb")=(?P=v)\.backendType\}\}"
    rb"(?P<mid1>let " + J + rb"=" + J + rb"\(\{requestId:" + J + rb",from:" + J + rb",paneId:(?P=y),backendType:(?P=k)\}\),"
    + J + rb"=await " + J + rb"\()(?P<bl>" + J + rb")(?P<mid2>,\{from:" + J + rb",text:" + J + rb"\(" + J
    + rb"\),timestamp:new Date\(\)\.toISOString\(\),color:" + J + rb"\(\)\}," + J + rb"," + J + rb"\.storageV5\),"
    + J + rb"=" + J + rb"===void 0\?)\"The confirmation could not be written to team-lead's inbox\.\":"
    rb"\"Sent confirmation to team-lead\.\""
)


def e5(data: bytes):
    (m,) = one(E5, data, "E5 shutdown approval (Sent confirmation to team-lead.)")
    g = m.group
    parts = [b"if(" + g("v") + b")" + g("y") + b"=" + g("v") + b".tmuxPaneId," + g("k") + b"=" + g("v")
             + b".backendType," + PARENT + b"=" + g("v") + b".spawnedBy}}" + g("mid1") + PARENT + b"||" + g("bl")
             + g("mid2") + b'"The confirmation could not be written.":"Sent confirmation."']
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "E5"))]


# --- E6: shutdown rejection to the spawner -------------------------------------
E6 = re.compile(
    rb"(?P<pre>await " + J + rb"\()(?P<bl>" + J + rb")(?P<mid>,\{from:" + J + rb",text:" + J + rb"\(" + J
    + rb"\),timestamp:new Date\(\)\.toISOString\(\),color:" + J + rb"\(\)\}," + J + rb"," + J
    + rb"\.storageV5\)===void 0\)return\{data:\{success:!1,message:)"
    rb"\"Failed to write the shutdown rejection to team-lead's inbox \\u2014 nothing was sent\. Try again\.\""
)


def e6(data: bytes):
    (m,) = one(E6, data, "E6 shutdown rejection (Failed to write the shutdown rejection)")
    parts = [m.group("pre") + PARENT + b"||" + m.group("bl") + m.group("mid")
             + b'"Failed to write the shutdown rejection \\u2014 nothing was sent. Try again."']
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "E6"))]


# --- E7: teammate startup stashes its spawner ----------------------------------
E7_LOG = re.compile(
    rb"return (?P<t>" + J + rb")\(`\[Reconnection\] Computed initial team context for \$\{(?P<m>" + J
    + rb")\?\"leader\":`teammate \$\{(?P<i>" + J + rb")\}`\} in team \$\{(?P<n>" + J + rb")\}`\),"
)
E7_DESTRUCT = re.compile(
    rb"let\{teamName:(?P<n>" + J + rb"),agentId:" + J + rb",agentName:(?P<i>" + J + rb")\}=" + J + rb",(?P<u>"
    + J + rb")=await " + J + rb"\((?P=n),"
)


def e7(data: bytes):
    (m,) = one(E7_LOG, data, "E7 computeInitialTeamContext log")
    ds = [d for d in E7_DESTRUCT.finditer(data, max(0, m.start() - 800), m.start())]
    if len(ds) != 1 or ds[0].group("n") != m.group("n") or ds[0].group("i") != m.group("i"):
        raise Moved("E7: team-file read before the computeInitialTeamContext log not found")
    u, i, n, t = ds[0].group("u"), m.group("i"), m.group("n"), m.group("t")
    parts = [b"return " + m.group("m") + b"||(" + PARENT + b"=" + u + b".members.find(x=>x.name==" + i
             + b")?.spawnedBy)," + t + b"(`[Reconnection] team ctx ${" + i + b"}@${" + n + b"}`)", b","]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "E7"))]


# --- E8: shutdown approvals processed outside the lead --------------------------
E8 = re.compile(
    rb"if\((?P<lo>" + J + rb")\.length>0&&" + J + rb"\((?P<rt>" + J + rb")\.teamContext\)\)\{(?=" + J
    + rb"\(`\[InboxPoller\] Found \$\{(?P=lo)\.length\} shutdown approval\(s\)`\))"
)


def e8(data: bytes):
    (m,) = one(E8, data, "E8 inbox poller shutdown-approval gate")
    parts = [b"if(" + m.group("lo") + b".length>0&&!!" + m.group("rt") + b".teamContext", b"){"]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "E8"))]


# --- E9: a teammate's exit closes the panes it spawned -------------------------
E9 = re.compile(
    rb"if\((?P<r>" + J + rb")\.size===0\)return;let (?P<n>" + J + rb")=Array\.from\((?P=r)\);(?P<t>" + J
    + rb")\(`cleanupSessionTeams: removing \$\{(?P=n)\.length\} orphan team dir\(s\): \$\{(?P=n)\.join\(\", \"\)\}`\)"
    rb"(?P<tail>,await Promise\.allSettled\((?P=n)\.map\(\((?P<o>" + J + rb")\)=>(?P<y>" + J + rb")\((?P=o),(?P<e>"
    + J + rb")\)\)\))"
)
# `if(!ac())return;let i=r??Mc(),o=zv();if(i&&o)await` names the current-team getter.
TEAM_GETTER = re.compile(rb"if\(!" + J + rb"\(\)\)return;let (?P<a>" + J + rb")=" + J + rb"\?\?(?P<mc>" + J
                         + rb")\(\),(?P<b>" + J + rb")=" + J + rb"\(\);if\((?P=a)&&(?P=b)\)await")


def e9(data: bytes):
    (m,) = one(E9, data, "E9 cleanupSessionTeams early return")
    tg = [x for x in TEAM_GETTER.finditer(data, max(0, m.start() - 4000), m.start())]
    if len(tg) != 1:
        raise Moved(f"E9: expected 1 current-team getter (setMemberMode wrapper) before cleanupSessionTeams, found {len(tg)}")
    g = m.group
    parts = [b"if(" + g("r") + b".size===0)return " + SELF + b"&&" + g("y") + b"(" + tg[0].group("mc") + b"()," + g("e")
             + b");let " + g("n") + b"=Array.from(" + g("r") + b");" + g("t") + b"(`cleanupSessionTeams: ${" + g("n") + b"}`)",
             g("tail")]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "E9"))]


# --- E10: pane cleanup covers nested members ----------------------------------
E10_HEAD = re.compile(
    rb"async function (?P<fn>" + J + rb")\((?P<te>" + J + rb"),(?P<st>" + J + rb")\)\{let (?P<f>" + J + rb")=await "
    + J + rb"\((?P=te),(?P=st)\);if\(!(?P=f)\)return;let (?P<a>" + J + rb")=" + J + rb"\(\),(?P<o>" + J
    + rb")=(?P=f)\.members\.filter\(\((?P<s>" + J + rb")\)=>"
)
E10_FILTER_END = re.compile(
    rb"&&(?P<has>(?P<a>" + J + rb")\.has\((?P<R>" + J + rb")\((?P<s>" + J + rb")\.backendType,(?P=s)\.tmuxPaneId\)\))\);"
)
E10_KILL = re.compile(
    rb"let (?P<w>" + J + rb")=await " + J + rb"\((?P<s>" + J + rb")\.backendType\)\.killPane\((?P=s)\.tmuxPaneId,"
    + J + rb"\);" + J + rb"\(`cleanupSessionTeams: killPane \$\{(?P=s)\.name\} \(\$\{(?P=s)\.backendType\} "
    rb"\$\{(?P=s)\.tmuxPaneId\}\) \\u2192 \$\{(?P=w)\}`\)"
)
# removeMemberByAgentId(team, agentId, opts, storage): logs "Removed member ${id} from team ${team}"
REMOVE_FN = re.compile(rb"async function (?P<fn>" + J + rb")\(" + J + rb"," + J + rb"," + J + rb"," + J + rb"\)\{let "
                       + J + rb"=!1;try\{let " + J + rb"=await " + J + rb"\(" + J + rb",\(" + J + rb"\)=>\{let "
                       + J + rb"=" + J + rb"\.members\.findIndex\(")


def e10(data: bytes):
    (h,) = one(E10_HEAD, data, "E10 cleanupSessionTeams pane killer head")
    kills = [k for k in E10_KILL.finditer(data, h.end(), h.end() + 1500)]
    if len(kills) != 1:
        raise Moved(f"E10: expected 1 'cleanupSessionTeams: killPane' log after the pane killer head, found {len(kills)}")
    fe = E10_FILTER_END.search(data, h.end(), h.end() + 300)
    if not fe or fe.group("s") != h.group("s") or fe.group("a") != h.group("a"):
        raise Moved("E10: member filter (…&&a.has(R(s.backendType,s.tmuxPaneId))) not found")
    rem = [r for r in REMOVE_FN.finditer(data, max(0, h.start() - 6000), h.start())
           if b"Removed member ${" in data[r.end(): r.end() + 600]]
    if len(rem) != 1:
        raise Moved(f"E10: expected 1 removeMemberByAgentId before the pane killer, found {len(rem)}")
    k = kills[0]
    start, end = fe.start("has"), k.end()
    s = h.group("s")
    mid = data[fe.end("has"): k.start()]
    kill_head = data[k.start(): data.index(b";", k.start()) + 1]  # let w=await l(s.backendType).killPane(s.tmuxPaneId,p);
    parts = [b"(" + fe.group("has") + b"||!" + SELF + b"&&" + s + b".spawnedBy)" + mid + kill_head + SELF + b"&&await "
             + rem[0].group("fn") + b"(" + h.group("te") + b"," + k.group("s") + b".agentId,void 0," + h.group("st") + b")"]
    return [(start, end, fit(end - start, parts, 1, "E10"))]


# --- E11: failed-turn notification to the spawner ------------------------------
E11 = re.compile(
    rb"(?P<we>" + J + rb")=(?P<bl>" + J + rb"),(?P<mid>" + J + rb"=" + J + rb"\(" + J + rb",\{idleReason:\"failed\",[^`]{0,400}?`)"
    rb"\[TeammateInit\] Failed to send failed idle notification to team leader: (?P<rest>\$\{" + J + rb"\(" + J
    + rb"\)\}`,\{level:\"error\"\})"
)


def e11(data: bytes):
    (m,) = one(E11, data, "E11 failed idle notification (Failed to send failed idle notification to team leader)")
    parts = [m.group("we") + b"=" + PARENT + b"||" + m.group("bl") + b"," + m.group("mid")
             + b"[TeammateInit] failed idle notification not sent: " + m.group("rest")]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "E11"))]


# --- E12: SendMessage lets a shutdown_response go to the spawner ------------------
E12 = re.compile(
    rb"(?P<pre>message:)\"structured messages cannot be sent cross-session \\u2014 only plain text\""
    rb"(?P<mid>,errorCode:9\};if\((?P<e>" + J + rb")\.message\.type===\"shutdown_response\"&&(?P=e)\.to!==)(?P<bl>"
    + J + rb")\)return\{result:!1,message:`shutdown_response must be sent to \"\$\{(?P=bl)\}\"`,errorCode:9\};"
)


def e12(data: bytes):
    (m,) = one(E12, data, "E12 SendMessage validateInput (shutdown_response must be sent to)")
    g = m.group
    parts = [g("pre") + b'"structured messages cannot be sent cross-session"' + g("mid") + g("bl") + b"&&" + g("e")
             + b".to!=" + PARENT + b")return{result:!1,message:`send shutdown_response to \"${" + PARENT + b"||"
             + g("bl") + b"}\"`,errorCode:9}", b";"]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "E12"))]


# Each edit with a byte string present only once it is applied, so a binary
# patched by an earlier version of this script gets just the missing edits.
# --- Lead-signed teammate messages (2.1.332+, gate tengu_tranquil_rain, on by default) ---
# A pane teammate trusts a message "from team-lead" only when it carries a signature
# made with the private key its spawner's process generated at spawn time, and a
# shutdown_request that isn't signed counts as forged. The spawner already holds
# that key for each teammate it spawns; these edits let it act as their lead.
LEAD_VERIFY = b'"claude-team-lead-entry-v1"'

# F1+F2: sign entries the spawner writes under its own name; accept the spawner's name when verifying.
F12 = re.compile(
    rb"(?P<err>\"Claude Code couldn't create the signing key that a teammate in its own terminal pane needs, so the "
    rb"teammate was not started\. To run teammates without panes, restart Claude Code with --teammate-mode in-process, "
    rb"or set teammateMode to in-process in your settings and restart\.\")(?P<mid1>.{0,1500}?)typeof (?P<e>" + J
    + rb")===\"string\"&&(?P<R>" + J + rb")\.has\((?P<n>" + J + rb")\.from\)\?(?P<mid2>.{0,9000}?)\|\|!(?P=R)\.has\((?P<v>"
    + J + rb")\.from\)\|\|(?P=v)\.msg_id===void 0",
    re.S,
)
F12_ERR = b"\"Claude Code couldn't create a teammate's signing key. Run teammates in-process (--teammate-mode in-process).\""


def f12(data: bytes):
    (m,) = one(F12, data, "F12 lead-entry signing/verifying (claude-team-lead-entry-v1)")
    g = m.group
    parts = [F12_ERR, g("mid1") + b"typeof " + g("e") + b'==="string"&&(' + g("R") + b".has(" + g("n") + b".from)||"
             + g("n") + b".from==" + SELF + b")?" + g("mid2") + b"||!(" + g("R") + b".has(" + g("v") + b".from)||"
             + g("v") + b".from==" + PARENT + b")||" + g("v") + b".msg_id===void 0"]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "F12"))]


# F3: a pane teammate may send a shutdown_request to a teammate it holds the key for, and tracks it as lead.
F3 = re.compile(
    rb"if\((?P<mk>" + J + rb")\(\)&&\((?P<ka>" + J + rb")\(\)\?\.leadVerifyKey!==void 0\|\|(?P<k>" + J + rb")!==(?P<bd>"
    + J + rb")&&(?P<dt>" + J + rb")\((?P<nl>" + J + rb")\((?P<n>" + J + rb"),(?P<y>" + J + rb")\)\)\)\)return\{data:\{"
    rb"success:!1,message:`Only the team lead can ask a teammate to shut down\. Nothing was sent to \$\{(?P<h>" + J
    + rb")\}\. Ask the team lead to do it\.`,(?P<mid>request_id:" + J + rb",target:(?P=h)\},degradedClass:"
    rb"\"shutdown_refused\"\};)if\(!(?P=ka)\(\)\)(?P<avo>" + J + rb")\((?P<C>" + J + rb"),(?P=n),(?P=k)===(?P=bd)\);"
)


def f3(data: bytes):
    (m,) = one(F3, data, "F3 shutdown_request lead check (Only the team lead can ask a teammate to shut down)")
    g = m.group
    key = g("dt") + b"(" + g("nl") + b"(" + g("n") + b"," + g("y") + b"))"
    parts = [b"if(" + g("mk") + b"()&&(" + g("ka") + b"()?" + g("ka") + b"().leadVerifyKey!==void 0&&!" + key + b":"
             + g("k") + b"!==" + g("bd") + b"&&" + key + b"))return{data:{success:!1,message:`Only the lead or ${" + g("h")
             + b"}'s spawner can shut it down. Nothing sent.`," + g("mid")
             + b"if(!" + g("ka") + b"()||" + key + b")" + g("avo") + b"(" + g("C") + b"," + g("n") + b"," + g("k")
             + b"===" + g("bd") + b"||!!" + g("ka") + b"());"]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "F3"))]


# F5: the inbox poller classifies shutdown approvals in teammates too (2.1.332 skips them there).
F5 = re.compile(
    rb"(?P<kn>" + J + rb")=" + J + rb"\.identity\.kind!==\"teammate\"&&(?P<rest>(?P<yo>" + J + rb")\?\.from===" + J
    + rb"\.from\?(?P=yo):null)"
)


def f5(data: bytes):
    (m,) = one(F5, data, "F5 poller shutdown-approval classification (identity.kind!==\"teammate\")")
    return [(m.start(), m.end(), fit(m.end() - m.start(), [m.group("kn") + b"=", m.group("rest")], 1, "F5"))]


# --- Phase 2 (2026-12-02): in-process teammates nest; the lead reaches a nested teammate on 2.1.332+ ---
# These edits rewrite the output of phase 1 (the edits above), so a binary patched by the first
# version of this script is upgraded in place and a fresh one gets phase 1, then phase 2. Each keeps
# the phase-1 signature of the region it rewrites.
INPROC = b"Date.nTk"   # this teammate's own lead-verify key list minus its timestamp (pane teammates, 2.1.332+)
TARGET = b"Date.nTv"   # where this approval goes (set per approval)
ASKER = b"Date.nTq"    # who sent the last verified shutdown request (pane teammates, 2.1.332+)
ROUTE = b"Date.nTr"    # inbox path -> inbox path whose signing key to use (signers, 2.1.332+)


def _ids_free(names: list[bytes], local: list[bytes], what: str) -> None:
    clash = set(names) & set(local)
    if clash:
        raise Moved(f"{what}: captured name(s) {sorted(clash)} clash with the new code's locals")


# G1: the Agent tool gate goes (in-process teammates spawn teammates too); the same statement
# stashes this process's agent name and its lead-verify key list.
G1 = re.compile(
    rb"if\(" + SELF + rb"=(?P<u0>" + J + rb")\(\)\?\.agentName," + J + rb"&&" + J + rb"&&!" + J + rb"\(\)\)throw " + J
    + rb"\(\"subagent_launch\",\"subagent_nested_teammate\"\),new " + J + rb"\(\"" + re.escape(E1_MSG) + rb"\"\);"
    + re.escape(MARKER) + rb" *\*/"
)


def g1(data: bytes):
    (m,) = one(G1, data, "G1 Agent gate (phase-1 form)")
    u0 = m.group("u0")
    new = (SELF + b"=" + u0 + b"()?.agentName," + INPROC + b"=" + u0 + b'()?.leadVerifyKey?.replace(/^\\d+/,"");'
           + MARKER)
    return [(m.start(), m.end(), fit(m.end() - m.start(), [new, b"*/"], 1, "G1"))]


# G2: the Agent tool prompt, in-process-teammate branch.
G2_OLD = (b"`\n- The run_in_background and name parameters are not available in this context. Only synchronous "
          b"subagents are supported.`")
G2_NEW = (b"`\n- No run_in_background here. With name set, the agent joins your team as your own teammate: it "
          b"reports to you.`")


def g2(data: bytes):
    if data.count(G2_OLD) != 1:
        raise Moved(f"G2 in-process Agent prompt line: expected 1, found {data.count(G2_OLD)}")
    s = data.index(G2_OLD)
    return [(s, s + len(G2_OLD), fit(len(G2_OLD), [G2_NEW, b"/*", b"*/"], 2, "G2"))]


# G3: the in-process spawner records spawnedBy (the spawning teammate's name, read from its
# tool-use context) in the member entry and hands it to the runner as the initial message's sender.
# Pays with its own debug log and spawn-failure error text; keeps the `[handleSpawnInProcess]`
# tag, which teammate-cwd.py uses to find this spawner.
G3 = re.compile(
    rb"if\((?P<at>" + J + rb")\)(?P<tl>" + J + rb")\(`\[handleSpawnInProcess\] agent_type=\$\{(?P=at)\}, found=\$\{!!"
    + J + rb"\}`\);return (?P<W>" + J + rb")\((?P<wa>" + J + rb"," + J + rb"),\{agentType:(?P=at),"
    rb"(?P<mid>[^`]{0,1500}?)(?P=tl)\(`\[handleSpawnInProcess\] spawn failed: \$\{(?P<P>" + J + rb")\.error\}`\),"
    rb"Error\(\"Failed to spawn in-process teammate\"\);(?P<cv>" + J + rb"\(\)," + J + rb"\(\{)identity:"
)
G3_CTX = re.compile(rb"\},(?P<n>" + J + rb")\.teammateColors,async\(")


def g3(data: bytes):
    (m,) = one(G3, data, "G3 in-process spawner ([handleSpawnInProcess] spawn failed)")
    g = m.group
    ctx = G3_CTX.search(g("mid"))
    if not ctx:
        raise Moved("G3: the spawner's context argument (<n>.teammateColors) not found")
    who = ctx.group("n") + b".teammateContext?.agentName"
    parts = [g("tl") + b'("[handleSpawnInProcess]");return ' + g("W") + b"(" + g("wa") + b",{spawnedBy:" + who
             + b",agentType:" + g("at") + b"," + g("mid") + b"Error(`in-process spawn failed: ${" + g("P")
             + b".error}`);" + g("cv") + b"initialFrom:" + who + b",", b"identity:"]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "G3"))]


# G4: the pane-id update keeps a spawnedBy already in the entry when this process has no agent name.
G4 = re.compile(rb"Object\.assign\((?P<y>" + J + rb"),(?P<r>" + J + rb"),\{spawnedBy:" + SELF + rb"\}\) *\}")


def g4(data: bytes):
    (m,) = one(G4, data, "G4 member pane-id update (phase-1 form)")
    new = (b"Object.assign(" + m.group("y") + b"," + m.group("r") + b"," + SELF + b"&&{spawnedBy:" + SELF + b"})")
    return [(m.start(), m.end(), fit(m.end() - m.start(), [new, b"}"], 1, "G4"))]


# G5: where a shutdown approval goes. In-process teammates: to team-lead, whose process runs them
# and cleans them up (phase 1 sent it to the spawner and left the spawner's name in Date.nTp for the
# whole lead process). Pane teammates: to whoever sent the request (2.1.332+, Date.nTq), else to the
# spawner. The spawner comes from the team config, read again 300 ms later when the first read
# returns nothing (in tests about one approval in four found no entry, probably a read that
# overlapped a write), and from the startup read (Date.nTp) when both fail. When the approval doesn't go to the spawner, the
# spawner gets a plain message. Pays with the error a non-teammate gets when it tries to approve,
# and the debug log.
SPAWNER = b"Date.nTw"   # the approving teammate's spawner (set per approval)
_G5_HEAD = (
    rb"\"Only a teammate can approve a shutdown request(?:, and this session is not running as one\. Nothing was sent\. "
    rb"To shut down a teammate, send that teammate a shutdown_request message\. The teammate is the one that approves "
    rb"it)?\.\"(?P<b1>.{0,700}?let (?P<e>" + J + rb")=" + J + rb"\(\),(?P<g>" + J + rb")=" + J + rb"\(\),(?P<a>" + J
    + rb")=" + J + rb"\(\)\|\|\"teammate\";)"
)
_G5_LK = (
    rb"let (?P<y>" + J + rb"),(?P<k>" + J + rb");if\((?P=e)\)\{let (?P<R>" + J + rb")=await (?P<VE>" + J
    + rb")\((?P=e),(?P<h>" + J + rb")\.storageV5\);if\((?P=R)&&(?P=g)\)\{let (?P<V>" + J + rb")=(?P=R)\.members\.find\(\((?P<ne>"
    + J + rb")\)=>(?P=ne)\.agentId===(?P=g)\);"
)
_G5_TAIL = (
    rb"(?P<mid1>let " + J + rb"=" + J + rb"\(\{requestId:" + J + rb",from:(?P=a),paneId:(?P=y),backendType:(?P=k)"
    rb"(?:,[^{}]{0,40})?\}\)," + J + rb"=await (?P<MM>" + J + rb")\()(?:" + PARENT + rb"|" + TARGET + rb")\|\|(?P<bl>" + J
    + rb")(?P<mid2>,\{from:(?P=a),text:" + J + rb"\(" + J + rb"\),timestamp:(?P<ts>[^,]{1,40}),color:" + J
    + rb"\(\)\},(?P=e),(?P=h)\.storageV5\)," + J + rb"=" + J + rb"===void 0\?)"
    rb"\"The confirmation could not be written\.\":\"Sent confirmation\.\" *"
)
G5 = re.compile(  # phase-1 form
    _G5_HEAD + J + rb"\(`\[SendMessageTool\] handleShutdownApproval: teamName=\$\{(?P=e)\}, agentId=\$\{(?P=g)\}, "
    rb"agentName=\$\{(?P=a)\}`\);" + _G5_LK + rb"if\((?P=V)\)(?P=y)=(?P=V)\.tmuxPaneId,(?P=k)=(?P=V)\.backendType,"
    + PARENT + rb"=(?P=V)\.spawnedBy\}\}" + _G5_TAIL.replace(rb"(?:" + PARENT + rb"|" + TARGET + rb")", PARENT),
    re.S,
)
G5_EARLY = re.compile(  # a development form that went live briefly on 2026-12-02
    _G5_HEAD + TARGET + rb"=[^;]{1,60};" + _G5_LK + rb"if\((?P=V)\)[^;]{1,500}?\}\}" + _G5_TAIL.replace(
        rb"(?:" + PARENT + rb"|" + TARGET + rb")", TARGET),
    re.S,
)


def g5(data: bytes):
    ms = list(G5.finditer(data)) or list(G5_EARLY.finditer(data))
    if len(ms) != 1:
        raise Moved(f"G5 shutdown approval (handleShutdownApproval, phase-1 form): expected 1 match, found {len(ms)}")
    m = ms[0]
    g = m.group
    V, k, bl, a, e, h = g("V"), g("k"), g("bl"), g("a"), g("e"), g("h")
    rv = b"r$"
    _ids_free([g("VE"), e, h], [rv], "G5")
    read = b"await " + g("VE") + b"(" + e + b"," + h + b".storageV5)"
    parts = [b'"Only a teammate can approve."' + g("b1") + SPAWNER + b"=" + PARENT + b";let " + g("y")
             + b"," + k + b";if(" + e + b"){let " + g("R") + b"=" + read + b"||await new Promise(" + rv + b"=>setTimeout("
             + rv + b",300)).then(()=>" + read[len(b"await "):] + b");if(" + g("R") + b"&&" + g("g") + b"){let " + V + b"="
             + g("R") + b".members.find((" + g("ne") + b")=>" + g("ne") + b".agentId===" + g("g") + b");if(" + V + b")"
             + g("y") + b"=" + V + b".tmuxPaneId," + k + b"=" + V + b".backendType," + SPAWNER + b"=" + V + b".spawnedBy}}"
             + TARGET + b"=" + k + b'=="in-process"?' + bl + b":" + ASKER + b"||(" + PARENT + b"=" + SPAWNER + b")||" + bl
             + b";" + SPAWNER + b"&&" + SPAWNER + b"!=" + TARGET + b"&&await " + g("MM") + b"(" + SPAWNER + b",{from:" + a
             + b',text:"I have shut down.",timestamp:' + g("ts") + b"}," + e + b"," + h + b".storageV5);" + g("mid1")
             + TARGET + b"||" + bl + g("mid2") + b'"The confirmation could not be written.":"Sent confirmation."', b""]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "G5"))]


# G9: a shutdown rejection goes to whoever sent the request (2.1.332+), like the approval (G5).
G9 = re.compile(rb"(?P<pre>await " + J + rb"\()" + PARENT + rb"\|\|(?P<rest>" + J + rb",\{from:" + J + rb",text:" + J
                + rb"\(" + J + rb"\),timestamp:new Date\(\)\.toISOString\(\),color:" + J + rb"\(\)\}," + J + rb"," + J
                + rb"\.storageV5\)===void 0\)return\{data:\{success:!1,message:\"Failed to write the shutdown rejection "
                rb"\\u2014 nothing was sent\. Try again\.\") *")


def g9(data: bytes):
    (m,) = one(G9, data, "G9 shutdown rejection (phase-1 form)")
    parts = [m.group("pre") + ASKER + b"||" + PARENT + b"||" + m.group("rest"), b""]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "G9"))]


# Z4: when a session's inbox poller processes a shutdown approval, it removes the member from the
# team config by name even when it isn't in this session's roster, and posts the usual "<name> has
# shut down." notice either way. The lead gets such approvals from a nested teammate it asked to
# shut down itself (after the lead's own request check) and, for the teammates of an in-process
# teammate that shut down, from G11. Pays with the poller's "Removed" debug log and the
# roster-membership returns. Upgrades the first phase-2 form (Z3, the same function with two
# statements swapped).
Z4 = re.compile(
    rb"async function (?P<fn>" + J + rb")\((?P<h>" + J + rb"),(?P<H>" + J + rb"),(?P<z>" + J + rb"),(?P<J>" + J + rb")\)\{"
    rb"if\(!(?P=h)\|\|!(?P=H)\.teamContext\?\.teammates\)return;let (?P<oe>" + J + rb")=Object\.entries\((?P=H)\.teamContext"
    rb"\.teammates\)\.find\(\(\[,(?P<fv>" + J + rb")\]\)=>(?P=fv)\.name===(?P=h)\)\?\.\[0\];(?:if\(!(?P=oe)\)return;)?let (?P<te>"
    + J + rb")=(?P=H)\.teamContext\?\.teamName;if\((?P=te)\)await (?P<rk>" + J + rb")\((?P=te),\{agentId:(?P=oe),name:(?P=h)\},"
    rb"(?P=J)\);(?:if\(!(?P=oe)\)return;)?let\{notificationMessage:(?P<We>" + J + rb")\}=(?P=te)\?await (?P<gut>" + J
    + rb")\((?P=te),(?P=oe),(?P=h),\"shutdown\",(?P=J)\):\{notificationMessage:`\$\{(?P=h)\} has shut down\.`\};(?P=z)\(\((?P<Ve>"
    + J + rb")\)=>\{if\(!(?P=Ve)\.teamContext\?\.teammates\)return (?P=Ve);if\(!\((?P=oe) in (?P=Ve)\.teamContext\.teammates\)\)"
    rb"return (?P=Ve);(?P<body>let\{\[(?P=oe)\]:" + J + rb",\.\.\." + J + rb"\}=(?P=Ve)\.teamContext\.teammates," + J + rb"=\{\.\.\."
    rb"(?P=Ve)\.tasks\};for\(let\[" + J + rb",(?P<gt>" + J + rb")\]of Object\.entries\(" + J + rb"\)\)if\(" + J + rb"\((?P=gt)\)&&"
    rb"(?P=gt)\.identity\.agentId===(?P=oe)\))(?P<rest>" + J + rb"\[" + J + rb"\]=\{[^`]{0,600}?\}\)),(?P<t>" + J + rb")\("
    rb"`\[InboxPoller\] Removed \$\{(?P=h)\} \(\$\{(?P=oe)\}\) from teamContext`\)\}"
)


def z4(data: bytes):
    (m,) = one(Z4, data, "Z4 poller member removal on shutdown (Removed ... from teamContext)")
    g = m.group
    h, H, z, Jv, oe, te = g("h"), g("H"), g("z"), g("J"), g("oe"), g("te")
    parts = [b"async function " + g("fn") + b"(" + h + b"," + H + b"," + z + b"," + Jv + b"){if(!" + h + b"||!" + H
             + b".teamContext?.teammates)return;let " + oe + b"=Object.entries(" + H + b".teamContext.teammates).find(([,"
             + g("fv") + b"])=>" + g("fv") + b".name===" + h + b")?.[0]," + te + b"=" + H + b".teamContext?.teamName;if(" + te
             + b")await " + g("rk") + b"(" + te + b",{agentId:" + oe + b",name:" + h + b"}," + Jv + b");let " + g("We") + b"="
             + oe + b"&&" + te + b"?(await " + g("gut") + b"(" + te + b"," + oe + b"," + h + b',"shutdown",' + Jv
             + b")).notificationMessage:`${" + h + b"} has shut down.`;" + z + b"((" + g("Ve") + b")=>{if(!" + g("Ve")
             + b".teamContext?.teammates)return " + g("Ve") + b";" + g("body") + g("rest"), b"}"]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "Z4"))]


# --- 2.1.332+ only: lead-signed teammate messages reach nested teammates ---
# A spawner passes its teammate a list of verify keys: the key it generated for that teammate,
# then its own list. A teammate trusts a signature by any key in its list, so whoever holds a
# key for an ancestor (the lead holds one for each of its own teammates) can sign for it; a
# signer that holds no key for the recipient signs with its key for the nearest ancestor that it
# holds one for, found through the team config's spawnedBy. Private keys stay in memory.

# G6: the key-list parser takes the first key (stock: the whole string must be one key).
_KEY_CLASS = b"([\\" + b"w-]+)"  # the JS regex's key class, split so lint_patches.py doesn't take it for a Python regex
G6_OLD = b"=/^(\\d+)\\." + _KEY_CLASS + b"$/;"
G6_NEW = b"=/^(\\d+)\\." + _KEY_CLASS + b"/ ;"


def g6(data: bytes):
    if data.count(G6_OLD) != 1:
        raise Moved(f"G6 lead-verify key regex: expected 1, found {data.count(G6_OLD)}")
    s = data.index(G6_OLD)
    return [(s, s + len(G6_OLD), G6_NEW)]


# G7: (a) a spawner appends its own key list to the key it generates for a teammate; (b) the signer
# looks the recipient's inbox up in Date.nTr first; (c) the verifier accepts a signature by any key
# in the list. Pays with the key-generation error text (phase 1 already shortened it).
G7 = re.compile(
    re.escape(F12_ERR) + rb" *"
    rb"(?P<s1>,\{cause:" + J + rb"\}\)\}(?P<Br>" + J + rb")\(\)\.mailbox\.leadEntryKeys\.set\((?P<Ee>" + J + rb")\(" + J
    + rb"\)," + J + rb"\.privateKey\);let (?P<o>" + J + rb")=" + J + rb"\.publicKey\.export\(\{format:\"der\",type:\"spki\"\}\)"
    rb"\.toString\(\"base64url\"\);return`\$\{Date\.now\(\)\}\.\$\{(?P=o)\})`\}"
    rb"(?P<s2>function " + J + rb"\(" + J + rb"\)\{(?P=Br)\(\)\.mailbox\.leadEntryKeys\.delete\((?P=Ee)\(" + J + rb"\)\)\}"
    rb"function (?P<dTl>" + J + rb")\((?P<dp>" + J + rb")\)\{return (?P=Br)\(\)\.mailbox\.leadEntryKeys\.has\((?P=Ee)\((?P=dp)\)\)\}"
    rb"function " + J + rb"\((?P<de>" + J + rb"),(?P<dn>" + J + rb")\)\{let " + J + rb"=typeof (?P=de)===\"string\"&&\((?P<R1r>"
    + J + rb")\.has\((?P=dn)\.from\)\|\|(?P=dn)\.from==" + SELF + rb"\)\?(?P=Br)\(\)\.mailbox\.leadEntryKeys\.get\()"
    rb"(?P=Ee)\((?P=de)\)"
    rb"(?P<s3>\):void 0;return " + J + rb"&&" + J + rb"\(null," + J + rb"\((?P=dn)\)," + J + rb"\)\.toString\(\"base64url\"\)\}"
    rb".{0,600}?)"
    rb"function (?P<lt>" + J + rb")\((?P<le>" + J + rb"),(?P<ln>" + J + rb")\)\{let (?P<lo>" + J + rb")=(?P<en>" + J
    + rb")\((?P=le)\);if\((?P=lo)===void 0\|\|typeof (?P=ln)\.lead_sig!==\"string\"\)return!1;try\{return (?P<Jt>" + J
    + rb")\(null,(?P<ot>" + J + rb")\((?P=ln)\),(?P=lo),Buffer\.from\((?P=ln)\.lead_sig,\"base64url\"\)\)\}catch\{return!1\}\}",
    re.S,
)
G7_ERR = b'"Could not create a teammate signing key."'


def g7(data: bytes):
    (m,) = one(G7, data, "G7 lead-entry keys (phase-1 form of the signing-key error)")
    g = m.group
    kv = b"k$"
    _ids_free([g("Jt"), g("ot"), g("ln"), g("en")], [kv], "G7")
    ee, de = g("Ee"), g("de")
    new_lt = (b"function " + g("lt") + b"(" + g("le") + b"," + g("ln") + b"){return typeof " + g("ln")
              + b'.lead_sig=="string"&&' + g("le") + b'.split(".").slice(1).some(' + kv + b"=>{try{return " + g("Jt")
              + b"(null," + g("ot") + b"(" + g("ln") + b")," + g("en") + b'("0."+' + kv + b"),Buffer.from(" + g("ln")
              + b'.lead_sig,"base64url"))}catch{}})}')
    parts = [G7_ERR, g("s1") + b"${" + INPROC + b'||""}`}' + g("s2") + ROUTE + b"?.[" + ee + b"(" + de + b")]||" + ee
             + b"(" + de + b")" + g("s3") + new_lt]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "G7"))]


# G8: before a write that the signer would sign but holds no key for, the mailbox writer walks
# spawnedBy in the team config up to a member it holds a key for and records the route in
# Date.nTr. Pays with its own log and schema-refusal texts.
G8 = re.compile(
    rb"async function (?P<MM>" + J + rb")\((?P<e>" + J + rb"),(?P<n>" + J + rb"),(?P<o>" + J + rb"),(?P<a>" + J + rb")\)\{"
    rb"if\(await (?P<Rt>" + J + rb")\((?P=o)\)\)\{" + J + rb"\(`\[TeammateMailbox\] writeToMailbox: nothing written to "
    rb"\"\$\{(?P=e)\}\": team \"\$\{(?P=o)\|\|" + J + rb"\(\)\}\" was deleted \(its config\.json is gone\)`\);return\}"
    rb"(?P<sp>let (?P<f>" + J + rb")=" + J + rb"\(\)\.safeParse\((?P=n)\);if\(!(?P=f)\.success\)\{let (?P<w>" + J + rb")=" + J
    + rb"\((?P=n),(?P=f)\.error\.issues\);)(?P<t>" + J + rb")\(`\[TeammateMailbox\] writeToMailbox: refusing schema-invalid "
    rb"message for \$\{(?P=e)\} \(\$\{(?P=w)\}\)`,\{level:\"warn\"\}\),(?P<i>" + J + rb")\(typeof " + J
    + rb"\((?P=n),\"text\"\)!==\"string\"\?new (?P<T>" + J + rb")\(`\[TeammateMailbox\] refused mailbox write \(\$\{(?P=w)\}\)`,"
    rb"\"TeammateMailbox: refused mailbox write with non-string text\"\):new (?P=T)\(`\[TeammateMailbox\] refused mailbox "
    rb"write \(\$\{(?P=w)\}\)`,\"TeammateMailbox: refused mailbox write failing schema validation\"\)\);return\}"
)
# Module-local names the route walk calls, each found by a stable string next to it.
NAMES = {
    "nL": re.compile(rb"function (?P<v>" + J + rb")\(" + J + rb"," + J + rb"\)\{let " + J + rb"=" + J + rb"\|\|" + J
                     + rb"\(\)\|\|\"default\"," + J + rb"=" + J + rb"\(" + J + rb"\)," + J + rb"=" + J + rb"\(" + J + rb"\),"
                     + J + rb"=(?P<Re>" + J + rb")\(" + J + rb"\(\)," + J + rb",\"inboxes\"\)"),
    "Xn": re.compile(rb"else " + J + rb"=await (?P<v>" + J + rb")\(\)\.read\(" + J + rb"\);let\{valid:" + J
                     + rb",droppedCount:" + J + rb"\}="),
}


def _name(data: bytes, key: str, group: str = "v") -> bytes:
    ms = list(NAMES[key].finditer(data))
    if len(ms) != 1:
        raise Moved(f"G8: expected 1 definition site for {key}, found {len(ms)}")
    return ms[0].group(group)


def g8(data: bytes):
    (m,) = one(G8, data, "G8 mailbox writer head (writeToMailbox: nothing written to)")
    (k,) = one(G7_KEYS, data, "G8 lead-entry key functions")
    g = m.group
    nL, Re, Xn = _name(data, "nL"), _name(data, "nL", "Re"), _name(data, "Xn")
    R1r, dTl, Ee = k.group("R1r"), k.group("dTl"), k.group("Ee")
    x, c, j, mm = b"x$", b"c$", b"j$", b"m$"
    _ids_free([nL, Re, Xn, R1r, dTl, Ee, g("e"), g("n"), g("o")], [x, c, j, mm], "G8")
    e, n, o = g("e"), g("n"), g("o")
    walk = (b"if(" + R1r + b".has(" + n + b".from)||" + n + b".from==" + SELF + b"){let " + x + b"=" + e + b"," + c
            + b";try{for(let " + j + b"=9;" + x + b"&&" + j + b"--&&!" + dTl + b"(" + nL + b"(" + x + b"," + o + b"));)"
            + x + b"=(" + c + b"||=JSON.parse(await " + Xn + b"().read(" + Re + b"(" + nL + b"(" + e + b"," + o
            + b'),"../../config.json"))).members).find(' + mm + b"=>" + mm + b".name==" + x + b")?.spawnedBy}catch{"
            + x + b"=0}(" + ROUTE + b"||={})[" + Ee + b"(" + nL + b"(" + e + b"," + o + b"))]=" + x + b"&&" + Ee + b"("
            + nL + b"(" + x + b"," + o + b"))}")
    parts = [b"async function " + g("MM") + b"(" + e + b"," + n + b"," + o + b"," + g("a") + b"){if(await " + g("Rt")
             + b"(" + o + b"))return;" + g("sp") + g("t") + b"(`[TeammateMailbox] refused mailbox write for ${" + e
             + b"} (${" + g("w") + b"})`),", b"" + g("i") + b"(new " + g("T") + b"(`[TeammateMailbox] refused mailbox write (${"
             + g("w") + b"})`,\"TeammateMailbox: refused mailbox write\"));return}" + walk]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "G8"))]


# The lead-entry key functions after G7 (the names G8 needs).
G7_KEYS = re.compile(
    rb"function (?P<dTl>" + J + rb")\((?P<dp>" + J + rb")\)\{return " + J + rb"\(\)\.mailbox\.leadEntryKeys\.has\((?P<Ee>"
    + J + rb")\((?P=dp)\)\)\}function " + J + rb"\((?P<de>" + J + rb"),(?P<dn>" + J + rb")\)\{let " + J + rb"=typeof (?P=de)"
    rb"===\"string\"&&\((?P<R1r>" + J + rb")\.has\("
)


# Z1: a pane teammate records who sent the shutdown request it received (2.1.332+: verified), so
# the approval goes back there (G5). Pays with the poller's team_permission_update drop log.
_Z1_TAIL = (rb"(?P<mid>;else if\(" + J + rb"\)" + J + rb"\.push\((?P=Go)\);else if\(" + J + rb"\((?P=Go)\.text\)\)" + J
            + rb"\()\"\[InboxPoller\] Dropping team_permission_update message: permission rules are never accepted from "
            rb"the inbox\"")
Z1 = re.compile(  # 2.1.332+
    rb"(?P<head>else if\((?P<Dn>" + J + rb")\)\{if\(" + J + rb"\(\)\?\.leadVerifyKey!==void 0&&" + J + rb"\.get\((?P<Go>"
    + J + rb")\)===\"verified\"\)" + J + rb"\((?P=Dn)\.requestId," + J + rb",!0\))(?P<push>;" + J + rb"\.push\((?P=Go)\)\})"
    + _Z1_TAIL.replace(rb"(?P<mid>;", rb"(?P<mid>")
)
Z1_UNSIGNED = re.compile(  # 2.1.321: the request branch only queues the message
    rb"(?P<head>else if\(" + J + rb"\)" + J + rb"\.push\((?P<Go>" + J + rb")\))(?P<push>)" + _Z1_TAIL
)


def z1(data: bytes):
    ms = list(Z1.finditer(data)) if LEAD_VERIFY in data else list(Z1_UNSIGNED.finditer(data))
    if len(ms) != 1:
        raise Moved(f"Z1 poller shutdown-request branch (Dropping team_permission_update message): expected 1, found {len(ms)}")
    m = ms[0]
    parts = [m.group("head") + b"," + ASKER + b"=" + m.group("Go") + b".from" + m.group("push") + m.group("mid")
             + b'"[InboxPoller] Dropping team_permission_update message"', b""]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "Z1"))]


# G11: when an in-process teammate approves its shutdown, the in-process teammates it spawned (and
# theirs, read from the team config) are stopped too: their loops are aborted and the lead's
# process gets a shutdown confirmation from each, written by this process, so the lead's inbox
# poller removes them from the roster and posts its notice (Z4). Pays with the in-process
# branches' debug logs.
G11 = re.compile(
    rb"if\((?P<h>" + J + rb")\.teammateContext!==void 0\)" + J + rb"\(`\[SendMessageTool\] In-process teammate \$\{(?P<a>" + J
    + rb")\} approving shutdown - aborting its own loop`\),(?P=h)\.teammateContext\.abortController\.abort\(\);"
    rb"else if\((?P<k>" + J + rb")===\"in-process\"\)\{if\(" + J + rb"\(`\[SendMessageTool\] In-process teammate \$\{(?P=a)\} "
    rb"approving shutdown - signaling abort`\),(?P<g>" + J + rb")\)\{let (?P<R>" + J + rb")=(?P=h)\.resolverState\(\),(?P<V>" + J
    + rb")=(?P<IHe>" + J + rb")\((?P=g),(?P=R)\.tasks\);if\((?P=V)\?\.abortController\)(?P=V)\.abortController\.abort\(\),"
    + J + rb"\(`\[SendMessageTool\] Aborted controller for in-process teammate \$\{(?P=a)\}`\);else " + J
    + rb"\(`\[SendMessageTool\] Warning: Could not find task/abortController for \$\{(?P=a)\}`\)\}\}"
)
# The approval's config read and confirmation write (stock, phase-1 or G5 form) name the functions G11 calls.
G11_NAMES = re.compile(
    rb"let " + J + rb"=await (?P<VE>" + J + rb")\((?P<e>" + J + rb"),(?P<h>" + J + rb")\.storageV5\).{0,1200}?let " + J
    + rb"=(?P<Wji>" + J + rb")\(\{requestId:" + J + rb",from:" + J + rb",paneId:" + J + rb",backendType:" + J
    + rb"(?:,[^{}]{0,40})?\}\)," + J + rb"=await (?P<MM>" + J + rb")\((?:Date\.nT[pv]\|\|)?(?P<bl>" + J + rb"),\{from:" + J
    + rb",text:(?P<str>" + J + rb")\(",
    re.S,
)


def g11(data: bytes):
    (m,) = one(G11, data, "G11 in-process shutdown approval (approving shutdown - aborting its own loop)")
    ns = list(G11_NAMES.finditer(data, max(0, m.start() - 3000), m.start()))
    if len(ns) != 1 or ns[0].group("h") != m.group("h"):
        raise Moved("G11: the G5 form of the approval (config read and confirmation write) not found before it")
    n, g = ns[0].group, m.group
    d, mm = b"d$", b"m$"
    _ids_free([n("VE"), n("e"), g("h"), g("a"), g("IHe"), n("MM"), n("str"), n("Wji"), n("bl")], [d, mm], "G11")
    h, e = g("h"), n("e")
    frame = (n("str") + b"(" + n("Wji") + b'({requestId:"",from:' + mm + b'.name,paneId:"in-process",backendType:"in-process"}))')
    parts = [b"if(" + h + b".teammateContext!==void 0){let " + d + b"=[" + g("a") + b"];for(let " + mm + b" of(await " + n("VE")
             + b"(" + e + b"," + h + b".storageV5))?.members??[])" + d + b".includes(" + mm + b".spawnedBy)&&(" + d + b".push("
             + mm + b".name)," + g("IHe") + b"(" + mm + b".agentId," + h + b".resolverState().tasks)?.abortController?.abort(),"
             + b"await " + n("MM") + b"(" + n("bl") + b",{from:" + mm + b".name,text:" + frame + b",timestamp:new Date()"
             + b".toISOString()}," + e + b"," + h + b".storageV5));" + h + b".teammateContext.abortController.abort()}else if("
             + g("k") + b'==="in-process")' + g("g") + b"&&" + g("IHe") + b"(" + g("g") + b"," + h
             + b".resolverState().tasks)?.abortController?.abort();", b""]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "G11"))]


# G10: (E12) an in-process teammate may address its shutdown_response to anyone, its spawner
# included; G5 decides where the confirmation goes. Pays with the cross-session error text.
G10 = re.compile(
    rb"message:\"structured messages cannot be sent cross-session\"(?P<mid>,errorCode:9\};if\((?P<e>" + J
    + rb")\.message\.type===\"shutdown_response\"&&(?P=e)\.to!==(?P<bl>" + J + rb")&&(?P=e)\.to!=" + PARENT + rb")"
    rb"(?P<rest>\)return\{result:!1,message:`send shutdown_response to \"\$\{" + PARENT + rb"\|\|(?P=bl)\}\"`,errorCode:9\}) *;"
)
# `let r=resolve(<tool context>,<call context>)` opens validateInput; r.teammateContext is the
# calling in-process teammate's context (the call-context argument itself doesn't carry it).
VALIDATE = re.compile(rb"validateInput\((?P<e>" + J + rb")," + J + rb"\)\{let (?P<g>" + J + rb")=" + J + rb"\(" + J + rb","
                      + J + rb"\)[,;]")


def g10(data: bytes):
    (m,) = one(G10, data, "G10 SendMessage validateInput (phase-1 form of the shutdown_response check)")
    heads = [v for v in VALIDATE.finditer(data, max(0, m.start() - 6000), m.start()) if v.group("e") == m.group("e")]
    if not heads:
        raise Moved("G10: SendMessage validateInput(<input>,<context>) not found before the shutdown_response check")
    ctx = heads[-1].group("g")
    parts = [b'message:"only plain text cross-session"' + m.group("mid") + b"&&!" + ctx + b".teammateContext"
             + m.group("rest"), b";"]
    return [(m.start(), m.end(), fit(m.end() - m.start(), parts, 1, "G10"))]


# (edit, byte string or regex present once it is applied, byte string the binary must have for the edit to apply)
EDITS = (
    (e1, MARKER, None), (e2, E2_NEW, None), (e3, b"{spawnedBy:" + SELF + b"})", None),
    (e4, b"{from:" + SELF + b"||", None),
    (e5, b'"The confirmation could not be written.":"Sent confirmation."', None),
    (e6, b'"Failed to write the shutdown rejection \\u2014 nothing was sent. Try again."', None),
    (e7, b"(`[Reconnection] team ctx ", None), (e8, re.compile(rb"\.length>0&&!!" + J + rb"\.teamContext *\)\{(?=" + J + rb"\(`\[InboxPoller\] Found \$\{" + J + rb"\.length\} shutdown approval)"), None), (e9, b"return " + SELF + b"&&", None),
    (e10, b"||!" + SELF + b"&&", None), (e11, b"failed idle notification not sent: ", None),
    (e12, b'send shutdown_response to "${' + PARENT + b"||", None),
    (f12, b".from==" + PARENT + b")||", LEAD_VERIFY), (f3, b"'s spawner can shut it down. Nothing sent.`", LEAD_VERIFY),
    (f5, re.compile(J + rb"= {20,}(?P<yo>" + J + rb")\?\.from===" + J + rb"\.from\?(?P=yo):null"), LEAD_VERIFY),
)
EDITS2 = (
    (g1, INPROC + b"=", None), (g2, G2_NEW, None),
    (g3, re.compile(rb"\{spawnedBy:" + J + rb"\.teammateContext\?\.agentName,agentType:"), None),
    (g4, b"," + SELF + b"&&{spawnedBy:", None), (g5, b"=" + SPAWNER + b")||", None),
    (g9, b"(" + ASKER + b"||" + PARENT + b"||", None),
    (z4, re.compile(J + rb"&&" + J + rb"\?\(await " + J + rb"\(" + J + rb"," + J + rb"," + J + rb",\"shutdown\","), None), (z1, b"," + ASKER + b"=", None),
    (g11, b".spawnedBy)&&(", None),
    (g10, re.compile(rb"&&!" + J + rb"\.teammateContext\)return\{result:!1,message:`send shutdown_response"), None),
    (g6, G6_NEW, LEAD_VERIFY), (g7, b'.split(".").slice(1).some(', LEAD_VERIFY),
    (g8, b"(" + ROUTE + b"||={})[", LEAD_VERIFY),
)
PHASES = (EDITS, EDITS2)


def _applied(data: bytes, sig) -> bool:
    return sig in data if isinstance(sig, bytes) else sig.search(data) is not None


def missing(data: bytes, edits=None) -> list:
    return [fn for es in ((edits,) if edits is not None else PHASES) for fn, sig, needs in es
            if (needs is None or needs in data) and not _applied(data, sig)]


def _apply(data: bytes, todo: list) -> bytes:
    spans = []
    for fn in todo:
        spans += fn(data)
    spans.sort()
    for (s1, e1_, _), (s2, _e2, _n) in zip(spans, spans[1:]):
        if s2 < e1_:
            raise Moved(f"two edits overlap at offset {s2}")
    out = bytearray(data)
    for s, e, new in spans:
        assert len(new) == e - s
        out[s:e] = new
    assert len(out) == len(data)
    return bytes(out)


def build(data: bytes) -> bytes:
    if MARKER not in data:
        for stash in (SELF, PARENT, INPROC, TARGET, ASKER, ROUTE, SPAWNER):
            if stash in data:
                raise Moved(f"{stash!r} already occurs in the stock binary; pick another stash name")
        # A signature already present in stock would make that edit look applied and skip it.
        for es in PHASES:
            for fn, sig, needs in es:
                if (needs is None or needs in data) and _applied(data, sig):
                    raise Moved(f"{fn.__name__}: its applied-signature already occurs in the stock binary")
    fresh = MARKER not in data
    for es in PHASES:  # phase 2 rewrites phase 1's output
        todo = missing(data, es)
        if fresh and es is EDITS2:
            # A phase-2 signature that phase 1's output already contains would skip that edit.
            for fn, sig, needs in es:
                if (needs is None or needs in data) and fn not in todo:
                    raise Moved(f"{fn.__name__}: its applied-signature occurs in phase 1's output")
        data = _apply(data, todo)
    return data


def fail(msg: str) -> int:
    print(f"nested-teammates: {msg}", file=sys.stderr)
    return 1


def main() -> int:
    cands = candidate_binaries()
    if not cands:
        return fail("no claude binary found")
    binp = cands[0]
    data = read_binary(binp)
    if not missing(data):
        print(f"nested-teammates: confirmed already patched ({binp})", file=sys.stderr)
        return 0
    try:
        patched = build(data)
    except Moved as e:
        return fail(
            f"{e}. Re-investigate from the stable strings 'subagent_nested_teammate', "
            f"'subagent_teammate_prompt_write_failed', 'Sent confirmation to team-lead', "
            f"'shutdown approval(s)', 'cleanupSessionTeams', 'Computed initial team context', "
            f"'handleSpawnInProcess', 'handleShutdownApproval' and 'claude-team-lead-entry-v1'."
        )

    def _verify(written: bytes) -> None:
        if len(written) != len(data) or written.count(MARKER) != 1 or missing(written):
            raise RuntimeError("post-write verification failed — live binary untouched")

    apply_patch(binp, data, patched, _verify)
    print(f"nested-teammates: applied to {binp} (backup {binp}.orig)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
