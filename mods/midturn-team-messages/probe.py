#!/usr/bin/env python3
"""End-to-end probe of the midturn-team-messages mod against the mock Messages API.

An interactive lead (tmux, mock model, no tokens spent) spawns one pane teammate so
its team exists, then runs a scripted busy turn: Bash `sleep 8`, Bash `sleep 4`, a
final answer that takes 5 s. The probe writes team messages straight into the
lead's inbox file, the way a pane teammate's SendMessage does:
  ONE    3 s into the first sleep: should reach the model at the turn's next step
  TWO    while the final answer streams: should arrive as one turn after this one
  THREE  while the lead is idle: the engine delivers it, the mod stays out
Then each message must appear exactly once in the lead's last request, and no turn
may have been started by an already-shown message.

Cache check: `claude -p --resume <lead> --fork-session` with and without the mod.
The fork's first request must repeat the parent's last request message for message
(cache_control markers aside), or the fork would miss the parent's prompt cache.

    python3 probe.py [--binary PATH] [--keep]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "tests"))
from _harness import MockMessagesAPI, Sandbox, wait_for, walk_strings  # noqa: E402

SPAWN, BUSY, FORK = "MTM-PROBE-SPAWN", "MTM-PROBE-BUSY", "MTM-PROBE-FORK"
MATE_MARK = "MTM-MATE-PROMPT"
TOKENS = {"ONE": "MTM-MSG-ONE", "TWO": "MTM-MSG-TWO", "THREE": "MTM-MSG-THREE"}
MATE = "mate"


class Script:
    def __init__(self) -> None:
        self.inbox: Path | None = None
        self.side_channel = False  # also write what hooks/midturn_messages.py's sender side writes
        self.events: list[str] = []
        self.t0 = time.time()

    def log(self, s: str) -> None:
        self.events.append(f"{time.time() - self.t0:6.1f}s {s}")

    def write_inbox(self, key: str) -> None:
        assert self.inbox is not None, "no lead inbox yet"
        lock = Path(str(self.inbox) + ".lock")
        for _ in range(200):
            try:
                lock.mkdir()
                break
            except FileExistsError:
                time.sleep(0.05)
        try:
            text = f"{TOKENS[key]}: probe message {key.lower()}"
            msgs = json.loads(self.inbox.read_text()) if self.inbox.exists() else []
            msgs.append({"from": MATE, "text": text,
                         "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                         "summary": f"probe {key.lower()}", "read": False, "type": "message"})
            tmp = self.inbox.with_suffix(".tmp-probe")
            tmp.write_text(json.dumps(msgs, indent=2))
            os.replace(tmp, self.inbox)
        finally:
            lock.rmdir()
        if self.side_channel:
            side = self.inbox.parent.parent / "midturn" / "team-lead.jsonl"
            side.parent.mkdir(exist_ok=True)
            eid = hashlib.sha1(f"{MATE}\0{' '.join(text.split())}".encode()).hexdigest()[:16]
            with side.open("a") as f:
                f.write(json.dumps({"id": eid, "from": MATE, "summary": f"probe {key.lower()}", "text": text,
                                    "t": time.time()}) + "\n")
        self.log(f"wrote {key} to {self.inbox.name}" + (" and the hook's side channel" if self.side_channel else ""))

    def later(self, s: float, key: str) -> None:
        threading.Timer(s, self.write_inbox, args=(key,)).start()


def user_texts(body: dict) -> list[str]:
    return ["\n".join(walk_strings(m.get("content"))) for m in body.get("messages") or [] if m.get("role") == "user"]


def trailing(body: dict) -> list[dict]:
    """The messages after the last assistant one: the request's new input (tool results,
    a prompt, injected rows), which the CLI may send as several user/system messages."""
    msgs = body.get("messages") or []
    i = max((k for k, m in enumerate(msgs) if m.get("role") == "assistant"), default=-1)
    return msgs[i + 1:]


def last_tool_result_id(body: dict) -> str | None:
    ids = [b.get("tool_use_id") for m in trailing(body) if isinstance(m.get("content"), list)
           for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
    return ids[-1] if ids else None


def role(body: dict) -> str:
    if not any(t.get("name") == "Bash" for t in body.get("tools") or []):
        return "side"
    first = (user_texts(body) or [""])[0]
    return "mate" if MATE_MARK in first else "lead"


def make_reply(sc: Script):
    def reply(body: dict) -> list[dict]:
        r = role(body)
        if r != "lead":
            return [{"type": "text", "text": "ok"}]
        last = "\n".join(walk_strings([m.get("content") for m in trailing(body)]))
        tr = last_tool_result_id(body)
        if tr is None and FORK in last:
            return [{"type": "text", "text": "fork-ack"}]
        if tr is None and SPAWN in last:
            return [{"type": "tool_use", "id": "toolu_mtm_spawn", "name": "Agent", "input": {
                "name": MATE, "description": "probe teammate", "prompt": f"{MATE_MARK}: reply ok and stop."}}]
        if tr is None and BUSY in last:
            sc.log("busy turn: step 0 -> sleep 8")
            sc.later(3, "ONE")
            return [{"type": "tool_use", "id": "toolu_mtm_b1", "name": "Bash",
                     "input": {"command": "sleep 8; echo b1-done", "description": "probe sleep 1"}}]
        if tr == "toolu_mtm_b1":
            sc.log(f"busy turn: step 1 (ONE in request: {TOKENS['ONE'] in json.dumps(body)}) -> sleep 4")
            return [{"type": "tool_use", "id": "toolu_mtm_b2", "name": "Bash",
                     "input": {"command": "sleep 4; echo b2-done", "description": "probe sleep 2"}}]
        if tr == "toolu_mtm_b2":
            sc.log(f"busy turn: step 2 (ONE in request: {TOKENS['ONE'] in json.dumps(body)}), writing TWO, 5 s answer")
            sc.write_inbox("TWO")
            time.sleep(5)
            return [{"type": "text", "text": "busy-done"}]
        sc.log(f"lead turn, last user text: {last[:120]!r}")
        return [{"type": "text", "text": "ack"}]
    return reply


def type_prompt(sb: Sandbox, mock: MockMessagesAPI, text: str) -> None:
    """Sandbox.send waits for the pane to show it is working, which a mock that answers
    at once never does; here the mock seeing the prompt is the confirmation."""
    for _ in range(3):
        sb.tmux("send-keys", "-t", sb._pane("lead"), "-l", text)
        time.sleep(1.0)
        sb.keys("Enter")
        if wait_for(lambda: any(text in json.dumps(b) for b in lead_bodies(mock)) or None, timeout=20, step=0.5):
            return
    raise RuntimeError(f"prompt not taken: {text}\n{sb.capture()[-1500:]}")


def strip_cc(obj):
    """Drop cache_control and spell a lone text block as a plain string: the request puts
    cache_control on its last message, which turns that message's string content into
    one text block, and both forms are the same tokens."""
    if isinstance(obj, dict) and isinstance(obj.get("content"), list) and len(obj["content"]) == 1 \
            and obj["content"][0].get("type") == "text" and set(obj["content"][0]) <= {"type", "text", "cache_control"}:
        obj = {**obj, "content": obj["content"][0]["text"]}
    if isinstance(obj, dict):
        return {k: strip_cc(v) for k, v in obj.items() if k != "cache_control"}
    if isinstance(obj, list):
        return [strip_cc(v) for v in obj]
    return obj


def first_diff(a: list, b: list) -> int | None:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return None if len(a) == len(b) else min(len(a), len(b))


def lead_bodies(mock: MockMessagesAPI) -> list[dict]:
    return [b["body"] for b in list(mock.bodies)
            if b["path"].split("?")[0].endswith("/v1/messages") and role(b["body"]) == "lead"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--binary", default=os.path.realpath(shutil.which("claude") or "claude"),
                    help="claude binary to run (default: the one on PATH, symlinks resolved)")
    ap.add_argument("--no-mod", action="store_true", help="run the lead without the mod (stock behavior)")
    ap.add_argument("--with-hook", action="store_true",
                    help="also wire hooks/midturn_messages.py (PostToolUse) and feed its side channel")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()

    sc = Script()
    mod_env = {} if a.no_mod else {"CLAUDE_CODE_PLUGIN_DIRS": str(HERE)}
    settings: dict = {"env": {"CLAUDE_CODE_ENABLE_FUNCTION_HOOKS": "1"}}
    if a.with_hook:
        hooks = HERE.parents[3] / "hooks"
        settings["hooks"] = {"PostToolUse": [{"hooks": [{"type": "command", "command":
                                                         f"VIRTUAL_ENV= uv run --project {hooks} {hooks}/midturn_messages.py"}]}]}
        sc.side_channel = True
    with MockMessagesAPI(make_reply(sc)) as mock, \
            Sandbox(a.binary, "midturn-team", settings=settings, credentials=False, keep=a.keep) as sb:
        g = json.loads((sb.config / ".claude.json").read_text())
        g["customApiKeyResponses"] = {"approved": ["sk-ant-mock"], "rejected": []}
        (sb.config / ".claude.json").write_text(json.dumps(g))
        api = {"ANTHROPIC_BASE_URL": mock.url, "ANTHROPIC_API_KEY": "sk-ant-mock"}
        debug = sb.root / "lead-debug.log"
        sb.start_interactive(["--model", "sonnet", "--dangerously-skip-permissions", "--debug-file", str(debug)],
                             env={**api, **mod_env})
        type_prompt(sb, mock, f"{SPAWN} spawn the teammate")
        sb.wait_idle(timeout=120)
        inbox = wait_for(lambda: next(iter((sb.config / "teams").glob("*/inboxes/team-lead.json")), None)
                         if (sb.config / "teams").exists() else None, timeout=60, step=1)
        if not inbox:
            cfg = next(iter((sb.config / "teams").glob("*/config.json")), None) if (sb.config / "teams").exists() else None
            if not cfg:
                print("FAIL: no team was created\n", sb.capture()[-2000:])
                return 2
            inbox = cfg.parent / "inboxes" / "team-lead.json"
            inbox.parent.mkdir(exist_ok=True)
        sc.inbox = inbox
        sc.log(f"team inbox {inbox}")
        time.sleep(10)  # let the teammate's first turn and any lead wake settle
        sb.wait_idle(timeout=120, min_s=2)
        n_before = len(lead_bodies(mock))
        type_prompt(sb, mock, f"{BUSY} run the busy turn")
        wait_for(lambda: any(TOKENS["TWO"] in json.dumps(b) for b in lead_bodies(mock)[n_before:]) or None,
                 timeout=120, step=1)
        sb.wait_idle(timeout=120, min_s=4)
        time.sleep(3)
        sb.wait_idle(timeout=120, min_s=1)
        sc.write_inbox("THREE")
        wait_for(lambda: any(TOKENS["THREE"] in json.dumps(b) for b in lead_bodies(mock)) or None, timeout=60, step=1)
        sb.wait_idle(timeout=120, min_s=3)
        time.sleep(2)

        screen = sb.tmux("capture-pane", "-p", "-t", sb._pane("lead"), "-S", "-80").stdout
        bodies = lead_bodies(mock)
        busy_from = n_before
        print("== events")
        print("\n".join(sc.events))
        print(f"== lead requests from the busy turn on ({len(bodies) - busy_from})")
        for i, b in enumerate(bodies[busy_from:], busy_from):
            s = json.dumps(b)
            last = (user_texts(b) or [""])[-1].replace("\n", " ")
            print(f"  #{i}: {len(b['messages'])} msgs, tokens={[k for k, t in TOKENS.items() if t in s]}, "
                  f"last user: {last[:110]!r}")
        final = bodies[-1]
        counts = {k: json.dumps(final["messages"]).count(t) for k, t in TOKENS.items()}
        print(f"== occurrences in the last lead request: {counts}")
        turns = [b for b in bodies[busy_from:] if last_tool_result_id(b) is None]
        print(f"== lead turns started from the busy prompt on: {len(turns)} "
              f"(expected 3 with the mod: busy, TWO, THREE)")

        rows = sb.rows()
        lead_file = max(sb.transcripts(), key=lambda p: sum(1 for _ in p.open()))  # the lead's is the longest
        print(f"== transcript rows carrying a token ({lead_file.name})")
        for r in rows:
            if r["_file"] != str(lead_file):
                continue
            s = json.dumps(r)
            ks = [k for k, t in TOKENS.items() if t in s]
            if ks and r.get("type") in ("user", "attachment", "assistant"):
                print(f"  {r.get('type')}/{(r.get('attachment') or {}).get('type', '')} isMeta={r.get('isMeta')} "
                      f"origin={json.dumps(r.get('origin'))[:80]} tokens={ks}")
        print("== lead screen")
        print("\n".join(line for line in screen.splitlines() if line.strip()))
        if debug.exists():
            print("== mod log")
            for line in debug.read_text(errors="replace").splitlines():
                if "midturn-team-messages" in line:
                    print("  " + line[-220:])

        # ---- fork cache check
        sid = lead_file.stem
        for arm, extra in (("fork with mod", {"CLAUDE_CODE_PLUGIN_DIRS": str(HERE)}), ("fork without mod", {})):
            n0 = len(lead_bodies(mock))
            r = subprocess.run([str(sb.binary), "-p", f"{FORK} fork probe", "--resume", sid, "--fork-session",
                                "--model", "sonnet", "--output-format", "json"],
                               cwd=sb.cwd, env=sb.env(**api, **extra), capture_output=True, text=True, timeout=120,
                               stdin=subprocess.DEVNULL)
            fb = lead_bodies(mock)[n0:]
            if not fb:
                print(f"== {arm}: no request (rc={r.returncode}) {r.stderr[-400:]}")
                continue
            parent = strip_cc(final["messages"])
            fork = strip_cc(fb[0]["messages"])
            d = first_diff(parent, fork[:len(parent)])
            same_last = d is None
            print(f"== {arm}: parent {len(parent)} msgs, fork {len(fork)} msgs; "
                  + ("fork repeats the parent's whole conversation" if same_last else f"first difference at message {d}"))
            if not same_last:
                print("   parent:", json.dumps(parent[d])[:600])
                print("   fork:  ", json.dumps(fork[d])[:600])
        if a.keep:
            print(f"kept: {sb.root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
