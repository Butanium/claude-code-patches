#!/usr/bin/env python3
"""nested-teammates: a pane teammate spawns its own teammate, shuts it down, and its exit closes the rest.

Interactive lead in tmux against the mock Messages API, no tokens spent. Script:
  lead  -> Agent(name=alice)
  alice -> Agent(name=bob); bob messages alice; alice sends bob a shutdown_request;
           bob approves; alice is told bob has shut down
  alice -> Agent(name=carol), tells the lead; the lead shuts alice down
  patched: bob's first message comes from alice, his config entry says
           spawnedBy alice, alice gets "bob has shut down" and bob's pane closes,
           and alice's exit closes carol's pane and removes her from the roster
  stock:   alice's Agent call fails with "Teammates cannot spawn other teammates"
tmux only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import (INCONCLUSIVE, PATCHED, STOCK, MockMessagesAPI, Sandbox, Verdict, main, wait_for,
                      walk_strings)

NEEDS_TMUX = True

LEAD_MARK = "NT-LEAD-GO"
ALICE_TASK = "NT-ALICE-TASK"
BOB_TASK = "NT-BOB-TASK"
CAROL_TASK = "NT-CAROL-TASK"
BOB_DONE = "NT-BOB-DONE"
ALICE_READY = "NT-ALICE-READY"
STOCK_ERR = "Teammates cannot spawn other teammates"
API_KEY = "sk-ant-mock-nested-teammates"


def _msgs(body: dict) -> list[dict]:
    return body.get("messages") or []


def _text(content) -> str:
    return "\n".join(walk_strings(content))


def _role(body: dict) -> str:
    first = next((_text(m.get("content")) for m in _msgs(body) if m.get("role") == "user"), "")
    for mark, role in ((LEAD_MARK, "lead"), (BOB_TASK, "bob"), (CAROL_TASK, "carol"), (ALICE_TASK, "alice")):
        if mark in first:
            return role
    return "other"


def _last_user(body: dict) -> str:
    users = [m for m in _msgs(body) if m.get("role") == "user"]
    return _text(users[-1].get("content")) if users else ""


def _last_tool(body: dict) -> str | None:
    """Name of the tool the previous assistant turn called, when the last user turn answers it."""
    ms = _msgs(body)
    if len(ms) < 2 or ms[-1].get("role") != "user":
        return None
    last = ms[-1].get("content")
    if not (isinstance(last, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in last)):
        return None
    prev = ms[-2].get("content")
    uses = [b for b in prev if isinstance(b, dict) and b.get("type") == "tool_use"] if isinstance(prev, list) else []
    return uses[-1]["name"] if uses else None


def _answered(body: dict) -> bool:
    return any(m.get("role") == "assistant" for m in _msgs(body))


_ids = iter(range(10**6))


def _call(tool: str, **inp) -> list[dict]:
    return [{"type": "tool_use", "id": f"toolu_nt_{next(_ids)}", "name": tool, "input": inp}]


def _spawn(name: str, task: str) -> list[dict]:
    return _call("Agent", name=name, description=f"{name} probe", prompt=f"{task}: follow the mock script.")


def _shutdown_request(to: str) -> list[dict]:
    return _call("SendMessage", to=to, message={"type": "shutdown_request", "reason": "probe done"})


def _approve(text: str, to: str) -> list[dict]:
    rid = re.findall(r"shutdown-\d+@[\w.-]+", text)
    return _call("SendMessage", to=to, message={"type": "shutdown_response", "request_id": rid[-1], "approve": True}) \
        if rid else [{"type": "text", "text": "no request id"}]


def _reply(body: dict) -> list[dict]:
    role, last, tool = _role(body), _last_user(body), _last_tool(body)
    ok = [{"type": "text", "text": "ok"}]
    if tool is not None:
        if role == "alice" and tool == "Agent" and CAROL_TASK in _text(_msgs(body)[-2].get("content")):
            return _call("SendMessage", to="team-lead", message=ALICE_READY, summary="alice ready")
        return ok
    if role == "lead":
        if not _answered(body):
            return _spawn("alice", ALICE_TASK)
        if ALICE_READY in last:
            return _shutdown_request("alice")
        return ok
    if role == "alice":
        if "shutdown_request" in last:
            return _approve(last, "team-lead")
        if not _answered(body):
            return _spawn("bob", BOB_TASK)
        if "bob has shut down" in last:
            return _spawn("carol", CAROL_TASK)
        if BOB_DONE in last:
            return _shutdown_request("bob")
        return ok
    if role == "bob":
        if "shutdown_request" in last:
            return _approve(last, "alice")
        if not _answered(body):
            return _call("SendMessage", to="alice", message=BOB_DONE, summary="bob done")
        return ok
    return ok


def _team_config(sb: Sandbox) -> dict:
    for p in (sb.config / "teams").glob("*/config.json"):
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            pass
    return {}


def _member(cfg: dict, name: str) -> dict | None:
    return next((m for m in cfg.get("members", []) if m.get("name") == name), None)


class RosterLog:
    """Polls the team config in a thread and keeps, per member name, every non-empty field it
    has shown. On 2.1.332 the whole script runs in about five seconds, so bob and carol can join
    and leave the roster between two reads made by the main thread."""

    def __init__(self, sb: Sandbox):
        self.sb, self.seen, self._stop = sb, {}, threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            for m in _team_config(self.sb).get("members", []):
                rec = self.seen.setdefault(m.get("name"), {})
                rec.update({k: v for k, v in m.items() if v not in (None, "")})
            time.sleep(0.1)

    def get(self, name: str) -> dict:
        return self.seen.get(name, {})

    def settled(self, name: str, timeout: float) -> dict:
        wait_for(lambda: self.get(name).get("tmuxPaneId") and self.get(name).get("spawnedBy"), timeout, step=0.5)
        return self.get(name)

    def stop(self) -> None:
        self._stop.set()


def _requests(mock: MockMessagesAPI, role: str) -> list[str]:
    bodies = [b["body"] for b in list(mock.bodies) if b["path"].split("?")[0].endswith("/v1/messages")]
    return ["\n".join(walk_strings(b.get("messages"))) for b in bodies if _role(b) == role]


def run(binary: Path) -> Verdict:
    notes: list[str] = []
    seen: dict = {}
    with MockMessagesAPI(_reply) as mock, Sandbox(binary, "nested-teammates", credentials=False) as sb:
        g = json.loads((sb.config / ".claude.json").read_text())
        g["customApiKeyResponses"] = {"approved": [API_KEY[-20:]], "rejected": []}
        (sb.config / ".claude.json").write_text(json.dumps(g))
        roster = RosterLog(sb)
        try:
            env = {"ANTHROPIC_BASE_URL": mock.url, "ANTHROPIC_API_KEY": API_KEY}
            if os.environ.get("NT_DEBUG_LOGS_DIR"):  # every session's debug log, teammates included
                env["CLAUDE_CODE_DEBUG_LOGS_DIR"] = os.environ["NT_DEBUG_LOGS_DIR"]
            sb.start_interactive(["--model", "claude-sonnet-4-5", "--dangerously-skip-permissions"], env=env)
            try:
                sb.send(f"{LEAD_MARK}: run the probe.")
            except RuntimeError:
                # The mock answers instantly, so the turn can finish before send() sees it working.
                if not _requests(mock, "lead"):
                    raise

            def alice_called_agent():
                return any(STOCK_ERR in t or BOB_TASK in t for t in _requests(mock, "alice"))
            if not wait_for(alice_called_agent, timeout=120):
                notes.append("alice never called Agent")
            elif any(STOCK_ERR in t for t in _requests(mock, "alice")):
                seen["stock_error"] = True
            else:
                seen["bob_from_alice"] = bool(wait_for(
                    lambda: any('teammate_id="alice"' in t and BOB_TASK in t for t in _requests(mock, "bob")), 90))
                bob = roster.settled("bob", 30)
                seen["bob_spawnedBy"], bob_pane = bob.get("spawnedBy"), bob.get("tmuxPaneId")
                seen["alice_told"] = bool(wait_for(
                    lambda: any("bob has shut down" in t for t in _requests(mock, "alice")), 90))
                seen["bob_pane_closed"] = bool(bob_pane) and bool(
                    wait_for(lambda: bob_pane not in {p["id"] for p in sb.panes()}, 30))
                seen["bob_left_roster"] = _member(_team_config(sb), "bob") is None
                carol = roster.settled("carol", 90)
                carol_pane = carol.get("tmuxPaneId")
                seen["carol_spawnedBy"] = carol.get("spawnedBy")
                seen["alice_exited"] = bool(wait_for(lambda: _member(_team_config(sb), "alice") is None, 120))
                seen["carol_pane_closed"] = bool(carol_pane) and bool(
                    wait_for(lambda: carol_pane not in {p["id"] for p in sb.panes()}, 30))
                time.sleep(3)
                seen["carol_left_roster"] = _member(_team_config(sb), "carol") is None
        except Exception as e:
            notes.append(f"scenario error: {e!r}")
        roster.stop()
    detail = f"{seen} {notes}".strip()
    if seen.get("stock_error"):
        return Verdict(STOCK, f"alice's Agent call was refused: {STOCK_ERR}")
    if not seen:
        return Verdict(INCONCLUSIVE, detail)
    want = {"bob_from_alice": True, "bob_spawnedBy": "alice", "alice_told": True, "bob_pane_closed": True,
            "bob_left_roster": True, "carol_spawnedBy": "alice", "alice_exited": True, "carol_pane_closed": True,
            "carol_left_roster": True}
    bad = {k: seen.get(k) for k, v in want.items() if seen.get(k) != v}
    if bad:
        return Verdict(STOCK, f"nested spawn ran but these checks failed: {bad} ({detail})")
    return Verdict(PATCHED, "bob spawned from alice, shut down through alice; alice's exit closed carol")


if __name__ == "__main__":
    sys.exit(main(run, __doc__))
