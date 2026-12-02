#!/usr/bin/env python3
"""nested-teammates, in-process teammates (the desktop app's mode): a teammate spawns its own teammates.

Interactive lead in tmux with --teammate-mode in-process, against the mock Messages API,
no tokens spent. Every agent runs inside the lead's process. Script:
  lead  -> Agent(name=alice)
  alice -> Agent(name=bob); bob messages alice; alice sends bob a shutdown_request;
           bob approves, addressing his answer to alice; bob tells alice he has shut down
  alice -> Agent(name=carol), Agent(name=dave), tells the lead
  lead  -> a plain message to carol, which she answers, then a shutdown_request; carol
           approves; the lead is told carol has shut down and shuts alice down
  patched: bob's first message comes from alice and his config entry says spawnedBy
           alice; his answer to alice is accepted, he leaves the roster and alice hears it
           from him; carol's entry says spawnedBy alice, she gets the lead's message, and
           the lead's shutdown request removes her (the lead gets the usual notice);
           alice's exit closes dave, and the lead gets his shutdown confirmation
  stock:   alice's Agent call fails with "Teammates cannot spawn other teammates"
           (the first version of the patch: "In-process teammates cannot spawn teammates")
tmux only.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import INCONCLUSIVE, PATCHED, STOCK, MockMessagesAPI, Sandbox, Verdict, main, wait_for
from test_nested_teammates import (API_KEY, RosterLog, _answered, _approve, _call, _from, _last_tool, _last_user,
                                   _member, _msgs, _prev_tool_input, _shutdown_request, _spawn, _team_config, _text)

NEEDS_TMUX = True
COVERS = ("nested-teammates",)  # `--only nested-teammates` runs this test too

LEAD_MARK = "NTI-LEAD-GO"
ALICE_TASK = "NTI-ALICE-TASK"
BOB_TASK = "NTI-BOB-TASK"
CAROL_TASK = "NTI-CAROL-TASK"
DAVE_TASK = "NTI-DAVE-TASK"
BOB_DONE = "NTI-BOB-DONE"
ALICE_READY = "NTI-ALICE-READY"
LEAD_HELLO = "NTI-LEAD-HELLO"
CAROL_ACK = "NTI-CAROL-ACK"
REFUSED = ("Teammates cannot spawn other teammates", "In-process teammates cannot spawn teammates")


def _role(body: dict) -> str:
    first = next((_text(m.get("content")) for m in _msgs(body) if m.get("role") == "user"), "")
    for mark, role in ((LEAD_MARK, "lead"), (BOB_TASK, "bob"), (CAROL_TASK, "carol"), (DAVE_TASK, "dave"),
                       (ALICE_TASK, "alice")):
        if mark in first:
            return role
    return "other"


def _reply(body: dict) -> list[dict]:
    role, last, tool = _role(body), _last_user(body), _last_tool(body)
    ok = [{"type": "text", "text": "ok"}]
    if role == "lead":
        if "carol has shut down" in last:
            return _shutdown_request("alice")
        if _from(last, "alice", ALICE_READY):
            return _call("SendMessage", to="carol", message=LEAD_HELLO, summary="hello carol")
        if _from(last, "carol", CAROL_ACK):
            return _shutdown_request("carol")
    if role == "alice":
        if _from(last, "team-lead", "shutdown_request"):
            return _approve(last, "team-lead")
        if _from(last, "bob", "shut down"):
            return _spawn("carol", CAROL_TASK)
        if _from(last, "bob", BOB_DONE):
            return _shutdown_request("bob")
    if role == "bob" and _from(last, "alice", "shutdown_request"):
        return _approve(last, "alice")  # addressed to the spawner, not team-lead
    if role == "carol" and _from(last, "team-lead", "shutdown_request"):
        return _approve(last, "team-lead")
    if role == "carol" and _from(last, "team-lead", LEAD_HELLO):
        return _call("SendMessage", to="team-lead", message=CAROL_ACK, summary="carol ack")
    if not _answered(body):
        first = {"lead": lambda: _spawn("alice", ALICE_TASK), "alice": lambda: _spawn("bob", BOB_TASK),
                 "bob": lambda: _call("SendMessage", to="alice", message=BOB_DONE, summary="bob done")}
        return first.get(role, lambda: ok)()
    if tool is not None:
        inp = _prev_tool_input(body)
        if role == "alice" and tool == "Agent" and CAROL_TASK in inp.get("prompt", ""):
            return _spawn("dave", DAVE_TASK)
        if role == "alice" and tool == "Agent" and DAVE_TASK in inp.get("prompt", ""):
            return _call("SendMessage", to="team-lead", message=ALICE_READY, summary="alice ready")
    return ok


def _requests(mock: MockMessagesAPI, role: str) -> list[str]:
    bodies = [b["body"] for b in list(mock.bodies) if b["path"].split("?")[0].endswith("/v1/messages")]
    return ["\n".join(_text(m.get("content")) for m in _msgs(b)) for b in bodies if _role(b) == role]


def run(binary: Path) -> Verdict:
    notes: list[str] = []
    seen: dict = {}
    with MockMessagesAPI(_reply) as mock, Sandbox(binary, "nested-teammates-inprocess", credentials=False) as sb:
        g = json.loads((sb.config / ".claude.json").read_text())
        g["customApiKeyResponses"] = {"approved": [API_KEY[-20:]], "rejected": []}
        (sb.config / ".claude.json").write_text(json.dumps(g))
        roster = RosterLog(sb)
        try:
            env = {"ANTHROPIC_BASE_URL": mock.url, "ANTHROPIC_API_KEY": API_KEY}
            if os.environ.get("NT_DEBUG_LOGS_DIR"):
                env["CLAUDE_CODE_DEBUG_LOGS_DIR"] = os.environ["NT_DEBUG_LOGS_DIR"]
            sb.start_interactive(["--model", "claude-sonnet-4-5", "--dangerously-skip-permissions",
                                  "--teammate-mode", "in-process"], env=env)
            try:
                sb.send(f"{LEAD_MARK}: run the probe.")
            except RuntimeError:
                if not _requests(mock, "lead"):
                    raise

            def alice_called_agent():
                return any(any(r in t for r in REFUSED) or BOB_TASK in t for t in _requests(mock, "alice"))
            if not wait_for(alice_called_agent, timeout=120):
                notes.append("alice never called Agent")
            elif any(any(r in t for r in REFUSED) for t in _requests(mock, "alice")):
                seen["refused"] = True
            else:
                seen["bob_from_alice"] = bool(wait_for(
                    lambda: any('teammate_id="alice"' in t and BOB_TASK in t for t in _requests(mock, "bob")), 90))
                seen["bob_spawnedBy"] = roster.settled("bob", 30).get("spawnedBy")
                seen["alice_told_by_bob"] = bool(wait_for(
                    lambda: any('teammate_id="bob"' in t and "shut down" in t for t in _requests(mock, "alice")), 90))
                seen["bob_left_roster"] = bool(wait_for(lambda: _member(_team_config(sb), "bob") is None, 30))
                seen["bob_answer_accepted"] = not any("send shutdown_response to" in t for t in _requests(mock, "bob"))
                seen["carol_spawnedBy"] = roster.settled("carol", 90).get("spawnedBy")
                seen["dave_spawnedBy"] = roster.settled("dave", 90).get("spawnedBy")
                seen["carol_got_lead_message"] = bool(wait_for(
                    lambda: any('teammate_id="team-lead"' in t and LEAD_HELLO in t for t in _requests(mock, "carol")), 60))
                seen["carol_left_roster"] = bool(wait_for(lambda: _member(_team_config(sb), "carol") is None, 60))
                seen["lead_told_carol"] = bool(wait_for(
                    lambda: any("carol has shut down" in t for t in _requests(mock, "lead")), 60))
                seen["alice_left_roster"] = bool(wait_for(lambda: _member(_team_config(sb), "alice") is None, 60))
                seen["dave_left_roster"] = bool(wait_for(lambda: _member(_team_config(sb), "dave") is None, 30))
                # The lead sees dave's confirmation frame. (The "has shut down" notice for an in-process
                # teammate whose confirmation arrives this way doesn't reach the lead's model even on
                # stock 2.1.334, for the lead's own teammate alice either, so it isn't required here.)
                seen["lead_told_dave"] = bool(wait_for(
                    lambda: any("dave has shut down" in t or ('teammate_id="dave"' in t and "shutdown_approved" in t)
                                for t in _requests(mock, "lead")), 30))
        except Exception as e:
            notes.append(f"scenario error: {e!r}")
        roster.stop()
    detail = f"{seen} {notes}".strip()
    if seen.get("refused"):
        return Verdict(STOCK, "alice's Agent call was refused (in-process teammates cannot spawn teammates)")
    if not seen:
        return Verdict(INCONCLUSIVE, detail)
    want = {"bob_from_alice": True, "bob_spawnedBy": "alice", "alice_told_by_bob": True, "bob_left_roster": True,
            "bob_answer_accepted": True, "carol_spawnedBy": "alice", "dave_spawnedBy": "alice",
            "carol_got_lead_message": True, "carol_left_roster": True, "lead_told_carol": True,
            "alice_left_roster": True, "dave_left_roster": True, "lead_told_dave": True}
    bad = {k: seen.get(k) for k, v in want.items() if seen.get(k) != v}
    if bad:
        return Verdict(STOCK, f"nested in-process spawn ran but these checks failed: {bad} ({detail})")
    return Verdict(PATCHED, "in-process alice spawned bob and shut him down; the lead shut down her teammate carol "
                            "directly; alice's exit closed dave")


if __name__ == "__main__":
    sys.exit(main(run, __doc__))
