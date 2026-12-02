#!/usr/bin/env python3
"""nested-teammates: the lead's answer to a nested teammate's permission request reaches it.

Interactive lead in tmux in the default permission mode, against the mock Messages API, no
tokens spent. Script:
  lead  -> Agent(name=alice)
  alice -> Agent(name=carol)
  carol -> Write(nt-perm.txt), which needs permission: the request goes to the lead, the test
           approves it in the lead's pane, and the answer goes back to carol
  patched: the file is written and carol sees the Write result (on 2.1.332+ the answer must
           carry a signature carol trusts, made with the lead's key for alice)
  stock:   alice's Agent call fails with "Teammates cannot spawn other teammates"
Against the first version of the patch (44737cc) on 2.1.332, which nests but has no signing
routes, it fails: the lead is never prompted and the file is not written (checked 2026-12-02).
tmux only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import INCONCLUSIVE, PATCHED, STOCK, MockMessagesAPI, Sandbox, Verdict, main, wait_for
from test_nested_teammates import API_KEY, STOCK_ERR, _answered, _call, _last_tool, _msgs, _spawn, _text

NEEDS_TMUX = True
COVERS = ("nested-teammates",)  # `--only nested-teammates` runs this test too

LEAD_MARK = "NTP-LEAD-GO"
ALICE_TASK = "NTP-ALICE-TASK"
CAROL_TASK = "NTP-CAROL-TASK"
PERM_MARK = "NTP-PERMISSION-GRANTED"
FILE_NAME = "nt-perm.txt"


def _role(body: dict) -> str:
    first = next((_text(m.get("content")) for m in _msgs(body) if m.get("role") == "user"), "")
    for mark, role in ((LEAD_MARK, "lead"), (CAROL_TASK, "carol"), (ALICE_TASK, "alice")):
        if mark in first:
            return role
    return "other"


def _replier(target: dict):
    """The mock's reply function for one run; `target["path"]` is that run's file (run_tests.py runs the
    patched and stock arms of a test in parallel threads, so it can't be module state)."""
    def _reply(body: dict) -> list[dict]:
        role = _role(body)
        ok = [{"type": "text", "text": "ok"}]
        if _answered(body):
            return ok
        if role == "lead":
            return _spawn("alice", ALICE_TASK)
        if role == "alice":
            return _spawn("carol", CAROL_TASK)
        if role == "carol":
            return _call("Write", file_path=target["path"], content=PERM_MARK)
        return ok
    return _reply


def _requests(mock: MockMessagesAPI, role: str) -> list[str]:
    bodies = [b["body"] for b in list(mock.bodies) if b["path"].split("?")[0].endswith("/v1/messages")]
    return ["\n".join(_text(m.get("content")) for m in _msgs(b)) for b in bodies if _role(b) == role]


def run(binary: Path) -> Verdict:
    notes: list[str] = []
    seen: dict = {}
    holder: dict = {}
    with MockMessagesAPI(_replier(holder)) as mock, Sandbox(binary, "nested-teammates-permission", credentials=False) as sb:
        g = json.loads((sb.config / ".claude.json").read_text())
        g["customApiKeyResponses"] = {"approved": [API_KEY[-20:]], "rejected": []}
        (sb.config / ".claude.json").write_text(json.dumps(g))
        target = sb.cwd / FILE_NAME
        holder["path"] = str(target)
        try:
            env = {"ANTHROPIC_BASE_URL": mock.url, "ANTHROPIC_API_KEY": API_KEY}
            if os.environ.get("NT_DEBUG_LOGS_DIR"):
                env["CLAUDE_CODE_DEBUG_LOGS_DIR"] = os.environ["NT_DEBUG_LOGS_DIR"]
            sb.start_interactive(["--model", "claude-sonnet-4-5"], env=env)
            try:
                sb.send(f"{LEAD_MARK}: run the probe.")
            except RuntimeError:
                if not _requests(mock, "lead"):
                    raise

            def alice_called_agent():
                return any(STOCK_ERR in t or CAROL_TASK in t for t in _requests(mock, "alice"))
            if not wait_for(alice_called_agent, timeout=120):
                notes.append("alice never called Agent")
            elif any(STOCK_ERR in t for t in _requests(mock, "alice")):
                seen["stock_error"] = True
            else:
                # Approve every permission prompt the lead's pane shows until carol's file appears.
                prompts = 0
                deadline = time.time() + 120
                while time.time() < deadline and not target.exists():
                    screen = re.sub(r"\s+", " ", sb.capture("lead"))
                    if "Do you want" in screen or "Yes, allow" in screen:
                        prompts += 1
                        sb.keys("Enter")
                        time.sleep(2)
                    time.sleep(1)
                seen["prompted_lead"] = prompts > 0
                seen["file_written"] = bool(wait_for(lambda: target.exists() and PERM_MARK in target.read_text(), 15))
                if not seen["file_written"]:
                    notes.append(f"lead pane: {re.sub(chr(10) + '+', ' | ', sb.capture('lead'))[-600:]}")
                    later = _requests(mock, "carol")[1:]
                    notes.append(f"carol's next request: {later[-1][-400:] if later else None}")
                # A dropped answer leaves carol waiting on the prompt: no request after her first.
                seen["carol_saw_result"] = bool(wait_for(lambda: len(_requests(mock, "carol")) >= 2, 30))
        except Exception as e:
            notes.append(f"scenario error: {e!r}")
    detail = f"{seen} {notes}".strip()
    if seen.get("stock_error"):
        return Verdict(STOCK, f"alice's Agent call was refused: {STOCK_ERR}")
    if not seen:
        return Verdict(INCONCLUSIVE, detail)
    want = {"prompted_lead": True, "file_written": True, "carol_saw_result": True}
    bad = {k: seen.get(k) for k, v in want.items() if seen.get(k) != v}
    if bad:
        return Verdict(STOCK, f"nested spawn ran but these checks failed: {bad} ({detail})")
    return Verdict(PATCHED, "the lead approved carol's (alice's teammate) Write and carol got the answer")


if __name__ == "__main__":
    sys.exit(main(run, __doc__))
