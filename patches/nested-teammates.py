#!/usr/bin/env python3
"""CLI patch: let a pane (tmux) teammate spawn teammates of its own, which know who spawned them.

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

Not changed: permission and plan-approval requests still go to team-lead, which
is where the human answers them. In-process teammates still can't spawn
teammates. On 2.1.332+ the lead can't shut a nested teammate down itself (it
doesn't hold that teammate's key, so the request arrives unsigned and is dropped
as forged); its spawner can, and it closes when its spawner or the lead exits.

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


# (edit, byte string present once it is applied, byte string the binary must have for the edit to apply)
# A binary patched by an earlier version of this script gets just the missing edits.
EDITS = (
    (e1, MARKER, None), (e2, E2_NEW, None), (e3, b"{spawnedBy:" + SELF + b"})", None),
    (e4, b"{from:" + SELF + b"||", None), (e5, b"=" + PARENT + b"||", None), (e6, b"(" + PARENT + b"||", None),
    (e7, b"(`[Reconnection] team ctx ", None), (e8, re.compile(rb"\.length>0&&!!" + J + rb"\.teamContext *\)\{(?=" + J + rb"\(`\[InboxPoller\] Found \$\{" + J + rb"\.length\} shutdown approval)"), None), (e9, b"return " + SELF + b"&&", None),
    (e10, b"||!" + SELF + b"&&", None), (e11, b"failed idle notification not sent: ", None),
    (e12, b".to!=" + PARENT + b")return", None),
    (f12, b".from==" + PARENT + b")||", LEAD_VERIFY), (f3, b"'s spawner can shut it down. Nothing sent.`", LEAD_VERIFY),
    (f5, re.compile(J + rb"= {20,}(?P<yo>" + J + rb")\?\.from===" + J + rb"\.from\?(?P=yo):null"), LEAD_VERIFY),
)


def _applied(data: bytes, sig) -> bool:
    return sig in data if isinstance(sig, bytes) else sig.search(data) is not None


def missing(data: bytes) -> list:
    return [fn for fn, sig, needs in EDITS
            if (needs is None or needs in data) and not _applied(data, sig)]


def build(data: bytes) -> bytes:
    todo = missing(data)
    if MARKER not in data:
        for stash in (SELF, PARENT):
            if stash in data:
                raise Moved(f"{stash!r} already occurs in the stock binary; pick another stash name")
        # A signature already present in stock would make that edit look applied and skip it.
        for fn, sig, needs in EDITS:
            if (needs is None or needs in data) and _applied(data, sig):
                raise Moved(f"{fn.__name__}: its applied-signature already occurs in the stock binary")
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
            f"'shutdown approval(s)', 'cleanupSessionTeams' and 'Computed initial team context'."
        )

    def _verify(written: bytes) -> None:
        if len(written) != len(data) or written.count(MARKER) != 1 or missing(written):
            raise RuntimeError("post-write verification failed — live binary untouched")

    apply_patch(binp, data, patched, _verify)
    print(f"nested-teammates: applied to {binp} (backup {binp}.orig)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
