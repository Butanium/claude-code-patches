#!/usr/bin/env python3
"""End-to-end probe of the context-info mod against the mock Messages API. No tokens.

An interactive session in a sandboxed config (tmux) loads the mod from this folder. The mock
plays the model: a prompt holding `S:<name>` starts a scripted exchange, and the input-token
figure of each response is scripted, so thresholds can be crossed. Each phase prints what the
requests, the transcript and the mod's debug lines showed, and a PASS/FAIL line per check.

    python3 probe.py                      # every phase
    python3 probe.py --phases notice,compact
    python3 probe.py --binary ~/.local/share/claude/versions/2.1.321
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "tests"))
import _harness  # noqa: E402
from _harness import MockMessagesAPI, Sandbox, wait_for, walk_strings  # noqa: E402

T = "mcp__context-info__"
SUMMARY_MARK = "Your task is to create a detailed summary"
TOK = [1000]  # input tokens the next response reports
_orig_sse = _harness.sse_message
RESULTS: list[tuple[str, bool, str]] = []


def sse(blocks, stop_reason=None):
    return _orig_sse(blocks, stop_reason).replace(b'"input_tokens": 10', f'"input_tokens": {TOK[0]}'.encode())


_harness.sse_message = sse


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'  -- ' + detail if detail else ''}")
    sys.stdout.flush()


def trailing(body):
    msgs = body.get("messages") or []
    i = max((k for k, m in enumerate(msgs) if m.get("role") == "assistant"), default=-1)
    return msgs[i + 1:]


def last_tr(body):
    ids = [b.get("tool_use_id") for m in trailing(body) if isinstance(m.get("content"), list)
           for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
    return ids[-1] if ids else None


def is_main(body):
    return any(t.get("name") == "Bash" for t in body.get("tools") or [])


def tu(i, name, **inp):
    return {"type": "tool_use", "id": i, "name": name, "input": inp}


def bash(i, cmd):
    return tu(i, "Bash", command=cmd, description="d")


def search(i, tool):
    return tu(i, "ToolSearch", query=f"select:{T}{tool}", max_results=3)


def text(s):
    return [{"type": "text", "text": s}]


# name -> list of steps; a step is a function(body, last_user_text) -> blocks. Step k answers the
# request whose last tool result is the tool_use id `toolu_<name>_<k-1>`.
def script(name, last):
    arg = (re.findall(r"arg=([\w/.\-]+)", last) or [""])[-1]
    delay = (re.findall(r"delay=([\d.]+)", last) or ["1"])[-1]
    tag = (re.findall(r"tag=(\w+)", last) or ["x"])[-1]
    S = {
        "N1": [lambda: [bash("toolu_N1_0", "echo a1")], lambda: [bash("toolu_N1_1", "echo a2")], lambda: text("n1-done")],
        "N2": [lambda: text("n2-done")],
        "N3": [lambda: [bash("toolu_N3_0", "echo b1")], lambda: text("n3-done")],
        "C1": [lambda: [search("toolu_C1_0", "compact")],
               lambda: [tu("toolu_C1_1", T + "compact", instructions="keep MARK-KEEP", then="THEN-MARK go on")],
               lambda: text("c1-ending")],
        "D1": [lambda: [tu("toolu_D1_0", T + "clear_with_handoff", handoff_path=arg)], lambda: text("d1-direct")],
        "K1": [lambda: [search("toolu_K1_0", "clear_with_handoff")],
               lambda: [tu("toolu_K1_1", T + "clear_with_handoff", handoff_path=arg)],
               lambda: [bash("toolu_K1_2", "echo after-arming")], lambda: text("k1-done")],
        "K2": [lambda: [search("toolu_K2_0", "clear_with_handoff")],
               lambda: [tu("toolu_K2_1", T + "clear_with_handoff", handoff_path=arg)],
               lambda: (time.sleep(7), text("k2-slow-ending"))[1]],
        "L1": [lambda: [search("toolu_L1_0", "clear_with_handoff")],
               lambda: [tu("toolu_L1_1", T + "clear_with_handoff", handoff_path=arg, note="NOTE-MARK")],
               lambda: text("l1-ending")],
        "H0": [lambda: [search("toolu_H0_0", "hop")], lambda: [tu("toolu_H0_1", T + "hop", session_id=arg)], lambda: text("h0-done")],
        "H1": [lambda: [search("toolu_H1_0", "hop")],
               lambda: [tu("toolu_H1_1", T + "hop", session_id=arg, force=True, welcome="WELCOME-MARK")],
               lambda: text("h1-ending")],
        "G1": [lambda: [search("toolu_G1_0", "clear_with_handoff")],
               lambda: [tu("toolu_G1_1", T + "clear_with_handoff", handoff_path=arg)],
               lambda: text("g1-ending")],
        "W1": [lambda: [search("toolu_W1_0", "compact")],
               lambda: [tu("toolu_W1_1", T + "compact", then="THEN-W1")],
               lambda: (time.sleep(7), text("w1-slow-ending"))[1]],
        "B1": [lambda: [search("toolu_B1_0", "compact")],
               lambda: [tu("toolu_B1_1", T + "compact", then="THEN-B1")],
               lambda: [tu("toolu_B1_2", "Bash", command="sleep 3; echo bg-done", description="d", run_in_background=True)],
               lambda: (time.sleep(8), text("b1-slow-ending"))[1]],
        "X1": [lambda: [bash("toolu_X1_0", f"python3 {CTXPLAN} apply {arg} --no-exact")],
               lambda: [tu("toolu_X1_1", T + "hop", session_id=printed_sid(), welcome="WELCOME-X1")],
               lambda: text("x1-ending")],
        "T1": [lambda: [bash("toolu_T1_0", "echo t1")], lambda: text("t1-done")],
        "P1": [lambda: [{"type": "tool_use", "id": "toolu_P1_0", "name": "Agent", "input": {"name": "mate", "description": "probe teammate", "prompt": "MATE-PROMPT: reply ok and stop."}}],
               lambda: text("p1-spawned")],
        "M1": [lambda: [tu("toolu_M1_0", T + "clear_with_handoff", handoff_path=arg, note="MATE-NOTE")], lambda: text("m1-ending")],
        # a background job that finishes `d` seconds after it starts, around the clear armed next
        "A1": [lambda: [tu("toolu_A1_0", "Bash", command=f"sleep {delay}; echo NOTIF-{tag}", description=f"NOTIF-{tag}", run_in_background=True)],
               lambda: [search("toolu_A1_1", "clear_with_handoff")],
               lambda: [tu("toolu_A1_2", T + "clear_with_handoff", handoff_path=arg)],
               lambda: text("a1-ending")],
    }
    return S.get(name)


BODY = [None]
CTXPLAN = Path.home() / ".claude/skills/context-edit/ctxplan.py"


def printed_sid():
    return (re.findall(r"claude -r ([0-9a-f-]{36})", json.dumps(BODY[0].get("messages"))) or [""])[-1]


# /goal's stop-condition judge: "no" blocks the turn end, "yes" ends it and clears the goal, "bad"
# is not JSON, so the hook errors and the turn ends with the goal still set.
JUDGE = ["bad"]
JUDGED: list[str] = []
# Main-loop requests answer the API's context-limit error: "once" until a summariser request,
# "always" whatever happens.
TOO_LONG = [""]
TOO_LONG_ERROR = {"http_error": 400, "error": {"type": "invalid_request_error", "message": "prompt is too long: 1012345 tokens > 1000000 maximum"}}


def reply(body):
    BODY[0] = body
    last = "\n".join(walk_strings([m.get("content") for m in trailing(body)]))
    if "evaluating a stop-condition hook" in json.dumps(body.get("system") or ""):
        JUDGED.append(json.dumps(body))
        return text({"no": '{"ok": false, "reason": "JUDGE-NO"}', "yes": '{"ok": true, "reason": "JUDGE-YES"}'}.get(JUDGE[0], "not json"))
    if SUMMARY_MARK in last or SUMMARY_MARK in json.dumps(body.get("system") or ""):
        if TOO_LONG[0]:
            TOK[0] = 5_000  # what the compacted conversation reports
        if TOO_LONG[0] == "once":
            TOO_LONG[0] = ""
        return text("<summary>PROBE-SUMMARY-TEXT</summary>")
    if not is_main(body):
        return text("side-ok")
    if TOO_LONG[0]:
        return TOO_LONG_ERROR
    tr = last_tr(body)
    if tr and (m := re.match(r"toolu_([A-Z]\d)_(\d+)$", tr)):
        # the script's prompt is further up; its arg was captured in the tool_use inputs already
        steps = script(m.group(1), json.dumps(body.get("messages"))[-200000:])
        k = int(m.group(2)) + 1
        return steps[k]() if steps and k < len(steps) else text("script-over")
    if "STOP-BLOCK" in last:
        return text("after-stop-block")
    if m := re.search(r"\bS:([A-Z]\d)\b", last):
        return script(m.group(1), last)[0]()
    return text("ack")


def msg_bodies(mock, main=True):
    return [b["body"] for b in list(mock.bodies)
            if b["path"].split("?")[0].endswith("/v1/messages") and (not main or is_main(b["body"]))]


def flat(body) -> str:
    return json.dumps(body.get("messages"))


def order(body, keys):
    out = []
    for i, m in enumerate(body.get("messages") or []):
        js = json.dumps(m)
        out += [f"{i}:{m['role'][0]}:{k}" for k in keys if k in js]
    return out


def strip_cache(o):
    return json.loads(re.sub(r', "cache_control": \{[^}]*\}', "", json.dumps(o)))


class Run:
    def __init__(self, a):
        self.a = a
        self.forks: set = set()  # sessions made by -p forks, never the lead's

    def type(self, text_, confirm=True):
        sb, mock = self.sb, self.mock
        for _ in range(3):
            sb.tmux("send-keys", "-t", sb._pane("lead"), "-l", text_)
            time.sleep(1.0)
            sb.keys("Enter")
            if not confirm or wait_for(lambda: any(text_ in flat(b) for b in msg_bodies(mock)) or None, timeout=20, step=0.5):
                return
        print(f"!! prompt not taken: {text_}\n{sb.capture()[-1200:]}")

    def settle(self, s=6):
        time.sleep(s)
        try:
            self.sb.wait_idle(timeout=60, min_s=1)
        except Exception as e:  # noqa: BLE001
            print("  (wait_idle:", str(e)[:160], ")")
        time.sleep(1)

    def sid(self) -> str:
        ts = [p for p in self.sb.transcripts() if p.stem not in self.forks]
        return max(ts, key=lambda p: p.stat().st_mtime).stem if ts else ""

    def mod_lines(self, since=0):
        if not self.debug.exists():
            return []
        return [l for l in self.debug.read_text(errors="replace").splitlines() if "context-info" in l and " settled in " not in l and "re-entry" not in l and "$.store" not in l][since:]

    def show(self, title, n0, d0):
        print(f"\n===== {title}")
        for l in self.mod_lines(d0):
            print("  dbg " + l[-230:])
        for b in msg_bodies(self.mock)[n0:]:
            lu = [json.dumps(m.get("content"))[-150:] for m in b["messages"] if m["role"] == "user"]
            print(f"  req msgs={len(b['messages'])} last_user=…{lu[-1] if lu else ''}")
        sys.stdout.flush()

    def run_p(self, prompt, *args, mod=True, timeout=90):
        env = self.sb.env(**self.api, **(self.mod_env if mod else {}))
        r = subprocess.run([str(self.sb.binary), "-p", prompt, "--model", "sonnet", "--output-format", "json",
                            "--dangerously-skip-permissions", *args],
                           cwd=self.sb.cwd, env=env, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        try:
            j = json.loads(r.stdout)
            self.forks.add(j.get("session_id"))
            return j
        except ValueError:
            return {"rc": r.returncode, "stdout": r.stdout[-300:], "stderr": r.stderr[-300:]}

    def fork_diff(self, label):
        """Fork the lead with and without the mod; each fork's first request must repeat the parent's last."""
        parent = msg_bodies(self.mock)[-1]
        cur = self.sid()
        for mod in (True, False):
            n0 = len(msg_bodies(self.mock))
            self.run_p("FORK-PROBE", "--resume", cur, "--fork-session", mod=mod)
            fb = msg_bodies(self.mock)[n0:]
            if not fb:
                check(f"{label}: fork {'with' if mod else 'without'} the mod sent a request", False)
                continue
            pa, fo = strip_cache(parent["messages"]), strip_cache(fb[0]["messages"])
            # The parent's last request lacks its own final answer; the fork adds it and its prompt.
            d = next((k for k, (x, y) in enumerate(zip(pa, fo)) if x != y), None)
            ok = d is None or d >= len(pa) - 1
            check(f"{label}: fork {'with' if mod else 'without'} the mod repeats the parent's messages", ok,
                  "" if ok else f"first difference at message {d} of {len(pa)}: parent {json.dumps(pa[d])[:200]} / fork {json.dumps(fo[d])[:200]}")
            pt, ft = [t["name"] for t in parent.get("tools") or []], [t["name"] for t in fb[0].get("tools") or []]
            # A process without the mod cannot offer a mod tool the parent had loaded: reported, not failed.
            if not mod and pt != ft and set(pt) - set(ft) <= {t for t in pt if t.startswith(T)} and not set(ft) - set(pt):
                print(f"  note  {label}: a fork without the mod lacks the loaded mod tool(s) {sorted(set(pt) - set(ft))}")
                continue
            check(f"{label}: fork {'with' if mod else 'without'} the mod sends the same tools in order", pt == ft,
                  "" if pt == ft else f"parent-only {sorted(set(pt) - set(ft))}, fork-only {sorted(set(ft) - set(pt))}, same set {set(pt) == set(ft)}")

    def main(self):
        a = self.a
        settings = {"env": {"CLAUDE_CODE_ENABLE_FUNCTION_HOOKS": "1", "DISABLE_AUTOUPDATER": "1"}}
        mods = [str(HERE)] + [str(HERE.parent / m) for m in a.beside.split(",") if m]
        self.mod_env = {"CLAUDE_CODE_PLUGIN_DIRS": os.pathsep.join(mods)}
        with MockMessagesAPI(reply) as mock, Sandbox(a.binary, "ctxinfo", settings=settings, credentials=False) as sb:
            self.mock, self.sb = mock, sb
            flag = sb.root / "stop-block.flag"
            if "goal" in a.phases:
                st = json.loads((sb.config / "settings.json").read_text())
                cmd = f"test -f {flag} && rm {flag} && echo '{{\"decision\":\"block\",\"reason\":\"STOP-BLOCK keep going\"}}'; exit 0"
                st["hooks"] = {"Stop": [{"hooks": [{"type": "command", "command": cmd}]}]}
                (sb.config / "settings.json").write_text(json.dumps(st))
            g = json.loads((sb.config / ".claude.json").read_text())
            g["customApiKeyResponses"] = {"approved": ["sk-ant-mock"], "rejected": []}
            g["autoCompactEnabled"] = False
            (sb.config / ".claude.json").write_text(json.dumps(g))
            self.api = {"ANTHROPIC_BASE_URL": mock.url, "ANTHROPIC_API_KEY": "sk-ant-mock", "DISABLE_AUTOUPDATER": "1"}
            self.debug = sb.root / "lead-debug.log"
            handoff = sb.cwd / "handoff.md"
            handoff.write_text("# handoff\nHANDOFF-BODY\n")
            perm = ["--permission-mode", a.permission_mode] if a.permission_mode else ["--dangerously-skip-permissions"]
            sb.start_interactive(["--model", "sonnet", *perm, "--debug-file", str(self.debug)], env={**self.api, **self.mod_env})
            time.sleep(2)
            if a.wait: time.sleep(a.wait)
            self.type("warmup hello")
            self.settle(3)
            for ph in a.phases.split(","):
                n0, d0 = len(msg_bodies(mock)), len(self.mod_lines())
                getattr(self, "ph_" + ph)(handoff, flag) if ph else None
                self.show(ph, n0, d0)
            try:
                sb.tmux("kill-server")
            except Exception:  # noqa: BLE001
                pass
        bad = [r for r in RESULTS if not r[1]]
        print(f"\n{len(RESULTS) - len(bad)} passed, {len(bad)} failed")
        for n, _, d in bad:
            print(f"  FAIL {n}  {d}")
        return 1 if bad else 0

    # ------------------------------------------------------------ phases

    def ph_notice(self, handoff, flag):
        TOK[0] = 310_000
        n0 = len(msg_bodies(self.mock))
        self.type("S:N1 go")
        self.settle()
        reqs = msg_bodies(self.mock)[n0:]
        has = ["[Context info]" in flat(b) for b in reqs]
        check("notice: absent from the turn's first request, present from the second", has[:2] == [False, True], str(has))
        o = order(reqs[-1], ["toolu_N1_0", "[Context info]", "toolu_N1_1"])
        check("notice: sits right after the first tool result", [x.split(":")[2] for x in o][:3] == ["toolu_N1_0", "toolu_N1_0", "[Context info]"] or
              "[Context info]" in o[2] if len(o) > 2 else False, str(o))
        check("notice: names 300,000 and the three tools", "it passed 300,000" in flat(reqs[-1]) and f"{T}hop" in flat(reqs[-1]))
        check("notice: fires once for 300k", flat(reqs[-1]).count("[Context info]") == 1)
        self.fork_diff("after a mid-turn notice")
        TOK[0] = 510_000
        self.type("S:N2 plain")
        self.settle(4)
        check("notice: nothing appended at the end of a turn without tools", flat(msg_bodies(self.mock)[-1]).count("[Context info]") == 1)
        n1 = len(msg_bodies(self.mock))
        self.type("S:N3 go")
        self.settle()
        reqs = msg_bodies(self.mock)[n1:]
        check("notice: a crossing in a final answer is announced at the next turn's first tool result",
              "it passed 500,000" in flat(reqs[-1]) and "it passed 500,000" not in flat(reqs[0]))
        TOK[0] = 480_000
        self.type("S:T1 hover")
        self.settle(4)
        TOK[0] = 505_000
        self.type("S:T1 hover2")
        self.settle(4)
        check("notice: hovering around a threshold does not repeat it", flat(msg_bodies(self.mock)[-1]).count("it passed 500,000") == 1)

    def ph_compact(self, handoff, flag):
        TOK[0] = 320_000
        sid0 = self.sid()
        n0 = len(msg_bodies(self.mock, main=False))
        self.type("S:C1 MARK-KEEP please")
        self.settle(10)
        allr = msg_bodies(self.mock, main=False)[n0:]
        summ = [b for b in allr if SUMMARY_MARK in json.dumps(b)]
        check("compact: one summariser request went out", len(summ) == 1, f"{len(summ)}")
        check("compact: it carries the model's instructions", bool(summ) and "keep MARK-KEEP" in json.dumps(summ[0]))
        last = msg_bodies(self.mock)[-1]
        check("compact: the continuation prompt ran in the compacted conversation",
              "THEN-MARK go on" in flat(last) and "PROBE-SUMMARY-TEXT" in flat(last) and "S:C1" not in flat(last).replace("THEN-MARK", ""),
              f"msgs={len(last['messages'])}")
        check("compact: same session id", self.sid() == sid0)
        self.fork_diff("after a compaction")

    def ph_direct(self, handoff, flag):
        """Does a deferred mod tool run when the model calls it without ToolSearch?"""
        n0 = len(msg_bodies(self.mock))
        self.type(f"S:D1 arg={handoff}")
        self.settle(8)
        js = flat(msg_bodies(self.mock)[n0 + 1]) if len(msg_bodies(self.mock)) > n0 + 1 else ""
        print("  result of the direct call:", re.findall(r'toolu_D1_0.{0,300}', js)[:1])

    def ph_cancel_tool(self, handoff, flag):
        sid0 = self.sid()
        self.type(f"S:K1 arg={handoff}")
        self.settle(8)
        last = msg_bodies(self.mock)[-1]
        o = order(last, ["toolu_K1_2", "clear cancelled"])
        check("cancel by a later tool call: the row follows that call's result", "clear cancelled: you made another tool call (Bash)" in flat(last), str(o))
        check("cancel by a later tool call: no clear happened", self.sid() == sid0)

    def ph_cancel_prompt(self, handoff, flag):
        sid0 = self.sid()
        n0 = len(msg_bodies(self.mock))
        self.type(f"S:K2 arg={handoff}")
        wait_for(lambda: any("toolu_K2_1" in flat(b) and last_tr(b) == "toolu_K2_1" for b in msg_bodies(self.mock)[n0:]) or None, timeout=30, step=0.3)
        time.sleep(1.5)
        self.type("PERSON-MID S:T1 wait", confirm=False)
        self.settle(14)
        last = msg_bodies(self.mock)[-1]
        check("cancel by a person's prompt: no clear happened", self.sid() == sid0)
        check("cancel by a person's prompt: the person's turn ran in the same conversation", "PERSON-MID" in flat(last) and "S:K2" in flat(last))
        check("cancel by a person's prompt: the model is told, naming the prompt",
              "clear cancelled: a prompt from the person arrived" in flat(last), str(order(last, ["PERSON-MID", "clear cancelled", "toolu_T1_0"])))

    def ph_clear(self, handoff, flag):
        sid0 = self.sid()
        self.type(f"S:L1 arg={handoff}")
        self.settle(10)
        sid1 = self.sid()
        last = msg_bodies(self.mock)[-1]
        check("clear: the session id changed", sid1 != sid0, f"{sid0[:8]} -> {sid1[:8]}")
        check("clear: the first prompt of the fresh conversation names the handoff, the old session and the note",
              str(handoff) in flat(last) and sid0 in flat(last) and "NOTE-MARK" in flat(last))
        check("clear: nothing of the old conversation is in the request", "S:L1" not in flat(last) and len(last["messages"]) <= 2, f"msgs={len(last['messages'])}")
        self.fork_diff("after a clear")

    def ph_hop(self, handoff, flag):
        TOK[0] = 120_000
        self.type("HOP-SOURCE-MARK S:T1 before")
        self.settle(5)
        src = self.sid()
        j = self.run_p("FORK-FOR-HOP", "--resume", src, "--fork-session")
        target = j.get("session_id")
        self.forks.discard(target)  # the lead moves onto this one
        print("  hop target:", target)
        time.sleep(1)
        os.utime(self.sb.transcripts()[0].parent / f"{src}.jsonl")
        self.type(f"S:H0 arg={target}")
        self.settle(8)
        last = msg_bodies(self.mock)[-1]
        check("hop: a target without a ctxplan record is refused unless forced", "holds no ctxplan record" in flat(last), re.findall(r"toolu_H0_1.{0,200}", flat(last))[-1:][0] if "toolu_H0_1" in flat(last) else "")
        check("hop: the refusal left the session where it was", self.sid() == src)
        os.utime(self.sb.transcripts()[0].parent / f"{src}.jsonl")
        self.type(f"S:H1 arg={target}")
        self.settle(12)
        last = msg_bodies(self.mock)[-1]
        check("hop: the welcome prompt ran in the target conversation",
              "Welcome to your lightened context" in flat(last) and "WELCOME-MARK" in flat(last) and "FORK-FOR-HOP" in flat(last) and "S:H1" not in flat(last),
              f"msgs={len(last['messages'])} has: {[k for k in ('Welcome to your lightened context', 'FORK-FOR-HOP', 'S:H1', 'HOP-SOURCE-MARK') if k in flat(last)]}")

    def host(self, env_extra, binary=None):
        """A stream-json host that keeps the session open, as the desktop app and Remote Control do."""
        env = self.sb.env(**self.api, **self.mod_env, **env_extra)
        dbg = self.sb.root / f"host-{len(list(self.sb.root.glob('host-*')))}.log"
        pr = subprocess.Popen([str(binary or self.sb.binary), "-p", "--model", "sonnet", "--input-format", "stream-json",
                               "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions", "--debug-file", str(dbg)],
                              cwd=self.sb.cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

        def say(t, wait=8):
            pr.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": t}}) + "\n")
            pr.stdin.flush()
            time.sleep(wait)
        return pr, say, dbg

    def ph_headless(self, handoff, flag):
        TOK[0] = 310_000
        n0 = len(msg_bodies(self.mock))
        self.run_p("S:N1 go")
        reqs = msg_bodies(self.mock)[n0:]
        check("-p: the notice arrives mid-turn and names no tools", len(reqs) >= 2 and "[Context info]" in flat(reqs[1]) and "ToolSearch" not in
              "".join(re.findall(r"\[Context info\][^\"]*", flat(reqs[1]))))
        n0 = len(msg_bodies(self.mock, main=False))
        self.run_p("S:C1 MARK-KEEP x")
        allr = msg_bodies(self.mock, main=False)[n0:]
        check("-p: compact is refused and nothing is summarised",
              any("not available in a -p or SDK run" in flat(b) for b in allr) and not any(SUMMARY_MARK in json.dumps(b) for b in allr))
        for label, env_extra in (("desktop app", {"CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}), ("Remote Control", {"CLAUDE_CODE_ENVIRONMENT_KIND": "bridge"})):
            for binary in self.a.host_binaries:
                tag = f"{label} ({Path(binary).name})"
                pr, say, dbg = self.host(env_extra, binary)
                try:
                    n0 = len(msg_bodies(self.mock, main=False))
                    say("S:C1 MARK-KEEP host", 10)
                    allr = msg_bodies(self.mock, main=False)[n0:]
                    check(f"{tag}: compact runs and the continuation prompt follows",
                          any(SUMMARY_MARK in json.dumps(b) for b in allr) and any("The compaction you asked for is done" in flat(b) and "S:C1" not in flat(b) for b in allr),
                          f"{len(allr)} requests")
                    say(f"S:L1 arg={handoff}", 10)
                    last = msg_bodies(self.mock)[-1]
                    check(f"{tag}: clear runs and the fresh conversation is told to read the handoff",
                          "cleared its own context" in flat(last) and len(last["messages"]) <= 2, f"msgs={len(last['messages'])}")
                    say("S:H0 arg=00000000-0000-0000-0000-000000000000", 8)
                    check(f"{tag}: hop is refused with the reason", "have no /resume" in flat(msg_bodies(self.mock)[-1]))
                finally:
                    pr.stdin.close()
                    try:
                        pr.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        pr.kill()
                    for l in [l for l in dbg.read_text(errors="replace").splitlines() if "context-info" in l and ("env=" in l or "failed" in l or "skipped" in l)][:4]:
                        print("  dbg " + l[-200:])

    def inbox(self, who, sender, text_):
        path = next(iter((self.sb.config / "teams").glob("*/config.json"))).parent / "inboxes" / f"{who}.json"
        path.parent.mkdir(exist_ok=True)
        lock = Path(str(path) + ".lock")
        for _ in range(200):
            try:
                lock.mkdir()
                break
            except FileExistsError:
                time.sleep(0.05)
        try:
            msgs = json.loads(path.read_text()) if path.exists() else []
            msgs.append({"from": sender, "text": text_, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                         "summary": "probe", "read": False, "type": "message"})
            tmp = path.with_suffix(".tmp-probe")
            tmp.write_text(json.dumps(msgs, indent=2))
            os.replace(tmp, path)
        finally:
            lock.rmdir()

    def seen(self, mark, n0, timeout=40):
        return bool(wait_for(lambda: any(mark in flat(b) for b in msg_bodies(self.mock)[n0:]) or None, timeout=timeout, step=1))

    def ph_team(self, handoff, flag):
        """Does a team keep routing after its lead, or a pane teammate, clears or hops by itself?"""
        self.type("S:P1 spawn the teammate")
        self.settle(15)
        teams = self.sb.config / "teams"
        if not (teams.exists() and list(teams.glob("*/config.json"))):
            check("team: a team was created", False, self.sb.capture()[-600:])
            return
        print("  team:", [p.parent.name for p in teams.glob("*/config.json")], "lead session", self.sid()[:8])
        n0 = len(msg_bodies(self.mock))
        self.inbox("mate", "team-lead", "TO-MATE-0 hello")
        check("team: the teammate answers a message (baseline)", self.seen("TO-MATE-0", n0))
        time.sleep(5)
        # the teammate clears itself
        n0 = len(msg_bodies(self.mock))
        self.inbox("mate", "team-lead", f"S:M1 arg={handoff}")
        ok = self.seen("cleared its own context", n0, 60)
        check("teammate: clear_with_handoff runs in a pane teammate", ok)
        time.sleep(6)
        n0 = len(msg_bodies(self.mock))
        self.inbox("mate", "team-lead", "TO-MATE-1 after your clear")
        check("teammate: it still receives team messages after clearing itself", self.seen("TO-MATE-1", n0))
        time.sleep(5)
        n0 = len(msg_bodies(self.mock))
        self.inbox("team-lead", "mate", "TO-LEAD-0 baseline")
        check("lead: receives a teammate's message (baseline)", self.seen("TO-LEAD-0", n0))
        self.settle(5)
        # the lead clears itself
        sid0 = self.sid()
        self.type(f"S:L1 arg={handoff}")
        self.settle(12)
        check("lead with a live teammate: the clear ran", self.sid() != sid0, f"{sid0[:8]} -> {self.sid()[:8]}")
        n0 = len(msg_bodies(self.mock))
        self.inbox("team-lead", "mate", "TO-LEAD-1 after your clear")
        check("lead: still receives the teammate's messages after clearing itself", self.seen("TO-LEAD-1", n0))
        self.settle(5)
        n0 = len(msg_bodies(self.mock))
        self.inbox("mate", "team-lead", "TO-MATE-2 after the lead cleared")
        check("lead: its teammate is still alive and reachable after the lead cleared", self.seen("TO-MATE-2", n0))
        self.settle(5)
        # the lead hops
        self.type("S:T1 before hop")
        self.settle(5)
        src = self.sid()
        target = self.run_p("FORK-FOR-HOP", "--resume", src, "--fork-session").get("session_id")
        self.forks.discard(target)
        time.sleep(1)
        os.utime(self.sb.transcripts()[0].parent / f"{src}.jsonl")
        n0 = len(msg_bodies(self.mock))
        self.type(f"S:H1 arg={target}")
        check("lead with a live teammate: the hop ran", self.seen("Welcome to your lightened context", n0, 40))
        self.settle(6)
        n0 = len(msg_bodies(self.mock))
        self.inbox("team-lead", "mate", "TO-LEAD-2 after your hop")
        check("lead: still receives the teammate's messages after hopping", self.seen("TO-LEAD-2", n0))
        self.settle(5)
        n0 = len(msg_bodies(self.mock))
        self.inbox("mate", "team-lead", "TO-MATE-3 after the lead hopped")
        check("lead: its teammate is still alive and reachable after the lead hopped", self.seen("TO-MATE-3", n0))
        print("  teams now:", [p.parent.name for p in teams.glob("*/config.json")])

    def ph_compact_wait(self, handoff, flag):
        TOK[0] = 320_000
        n0 = len(msg_bodies(self.mock, main=False))
        self.type("S:W1 go")
        wait_for(lambda: any(last_tr(b) == "toolu_W1_1" for b in msg_bodies(self.mock)) or None, timeout=30, step=0.3)
        time.sleep(1.5)
        self.type("PERSON-SAYS-NO S:T1", confirm=False)
        self.settle(14)
        allr = msg_bodies(self.mock, main=False)[n0:]
        check("compact: a person's prompt during the final answer withdraws it", not any(SUMMARY_MARK in json.dumps(b) for b in allr))
        check("compact: the model is told it was cancelled, naming the prompt",
              "compact cancelled: a prompt from the person arrived" in flat(msg_bodies(self.mock)[-1]))
        n0 = len(msg_bodies(self.mock, main=False))
        self.type("S:B1 go")
        self.settle(25)
        allr = msg_bodies(self.mock, main=False)[n0:]
        i_note = next((k for k, b in enumerate(allr) if "task-notification" in flat(b)), None)
        i_sum = next((k for k, b in enumerate(allr) if SUMMARY_MARK in json.dumps(b)), None)
        check("compact: a task notification waiting at the turn end is handled first, then the compaction runs",
              i_note is not None and i_sum is not None and i_note < i_sum, f"notification request {i_note}, summariser request {i_sum} of {len(allr)}")
        check("compact: the continuation prompt follows", any("THEN-B1" in flat(b) and "The compaction you asked for is done" in flat(b) for b in allr))

    def ph_hop_ctxplan(self, handoff, flag):
        """The real path: `ctxplan apply` writes the edit in the same turn, then the hop tool, unforced."""
        TOK[0] = 120_000
        self.type("CTX-SOURCE-MARK S:T1 before")
        self.settle(5)
        src = self.sid()
        plan = self.sb.cwd / "plan.toml"
        plan.write_text(f'source = "{src}"\nlabel = "probe edit"\n\n[[op]]\nkind = "stub_results"\nturns = "1-"\nmin_tokens = 1\n')
        n0 = len(msg_bodies(self.mock))
        self.type(f"S:X1 arg={plan}")
        self.settle(12)
        reqs = msg_bodies(self.mock)[n0:]
        res = re.findall(r'toolu_X1_1", "type": "tool_result", "content": "([^"]{0,160})', " ".join(flat(b) for b in reqs))
        print("  ctxplan printed:", printed_sid() or "(no id)", "| hop tool result:", res[-1:] )
        last = reqs[-1]
        check("hop after ctxplan apply: accepted without force and the welcome ran after the switch",
              "Welcome to your lightened context" in flat(last) and "WELCOME-X1" in flat(last) and self.sid() != src,
              f"sid {src[:8]} -> {self.sid()[:8]}")
        check("hop after ctxplan apply: the edited context holds the conversation with stubbed results",
              "CTX-SOURCE-MARK" in flat(last) and "ctxplan show" in flat(last))

    def ph_goal(self, handoff, flag):
        """A Stop hook that refuses to end the turn once, as /goal does, against an armed clear."""
        sid0 = self.sid()
        flag.write_text("x")
        self.type(f"S:G1 arg={handoff}")
        self.settle(12)
        last = msg_bodies(self.mock)[-1]
        print("  stop hook consumed:", not flag.exists(), "| session changed:", self.sid() != sid0,
              "| last request holds:", [k for k in ("STOP-BLOCK", "after-stop-block", "cleared its own context", "clear cancelled") if k in flat(last)])
        check("goal: an armed clear still runs after a Stop hook blocked the turn end once", self.sid() != sid0)

    def goal_state(self, label, n_j):
        """Run a plain turn; report whether /goal's judge was asked at its end and what the screen shows."""
        self.type(f"S:T1 {label}")
        self.settle(6)
        asked = [j for j in JUDGED[n_j:] if "GOALCOND-MARK" in j]
        scr = self.sb.capture()
        print(f"  {label}: judge asked {len(asked)}x | screen shows goal: {'/goal active' in scr or 'GOALCOND-MARK' in scr[-1500:]}")
        return bool(asked)

    def ph_goal_real(self, handoff, flag):
        """The real /goal: is it still set after a clear, after a forced hop, after a ctxplan hop?
        The judge answers no JSON, so each turn ends with the goal still set."""
        JUDGE[0] = "bad"
        TOK[0] = 120_000
        self.type("/goal GOALCOND-MARK holds")
        self.settle(6)
        check("goal_real: the goal is set and judged at a turn end (baseline)", self.goal_state("baseline", 0))
        sid0 = self.sid()
        self.type(f"S:L1 arg={handoff}")
        self.settle(10)
        check("goal_real: the clear ran", self.sid() != sid0)
        n_j = len(JUDGED)
        print("  after clear:", "judged" if self.goal_state("after-clear", n_j) else "NOT judged")
        # set it again, then a forced hop onto a fork of the session
        self.type("/goal GOALCOND-MARK holds")
        self.settle(6)
        self.goal_state("before-hop", len(JUDGED))
        src = self.sid()
        target = self.run_p("FORK-FOR-HOP", "--resume", src, "--fork-session").get("session_id")
        self.forks.discard(target)
        time.sleep(1)
        os.utime(self.sb.transcripts()[0].parent / f"{src}.jsonl")
        self.type(f"S:H1 arg={target}")
        self.settle(12)
        check("goal_real: the hop ran", self.sid() == target, f"{src[:8]} -> {self.sid()[:8]}")
        print("  after forced hop onto a fork:", "judged" if self.goal_state("after-hop", len(JUDGED)) else "NOT judged")
        # ctxplan edit
        self.type("/goal GOALCOND-MARK holds")
        self.settle(6)
        src = self.sid()
        plan = self.sb.cwd / "plan-goal.toml"
        plan.write_text(f'source = "{src}"\nlabel = "probe edit"\n\n[[op]]\nkind = "stub_results"\nturns = "1-"\nmin_tokens = 1\n')
        self.type(f"S:X1 arg={plan}")
        self.settle(12)
        check("goal_real: the ctxplan hop ran", self.sid() != src)
        print("  after ctxplan hop:", "judged" if self.goal_state("after-ctxplan-hop", len(JUDGED)) else "NOT judged")
        JUDGE[0] = "yes"
        self.goal_state("cleanup", len(JUDGED))

    def ph_past_window(self, handoff, flag):
        """A wake whose request is past the window: one compaction, then the wake's text comes back."""
        TOK[0] = 990_000
        n0, s0 = len(msg_bodies(self.mock)), len(msg_bodies(self.mock, main=False))
        TOO_LONG[0] = "once"
        self.type("WAKE-MARK-1 S:T1 do it", confirm=False)
        self.settle(14)
        summ = [b for b in msg_bodies(self.mock, main=False)[s0:] if SUMMARY_MARK in json.dumps(b)]
        last = msg_bodies(self.mock)[-1]
        check("past window: one compaction ran", len(summ) == 1, f"{len(summ)} summariser requests")
        check("past window: the continuation holds the summary and the failed turn's input",
              "PROBE-SUMMARY-TEXT" in flat(last) and "WAKE-MARK-1" in flat(last) and "Prompt is too long" in flat(last),
              f"msgs={len(last['messages'])} {flat(last)[-400:]}")
        check("past window: the continuation turn ran to its end", "toolu_T1_0" in flat(last))
        # a session that stays past the window after its compaction gets no second one
        s1 = len(msg_bodies(self.mock, main=False))
        TOO_LONG[0] = "always"
        self.type("WAKE-MARK-2 S:T1 again", confirm=False)
        self.settle(14)
        self.type("WAKE-MARK-3 S:T1 again", confirm=False)
        self.settle(10)
        summ = [b for b in msg_bodies(self.mock, main=False)[s1:] if SUMMARY_MARK in json.dumps(b)]
        check("past window: a session still past the window after its rescue is not compacted again", len(summ) == 1, f"{len(summ)} summariser requests")
        TOO_LONG[0] = ""
        TOK[0] = 120_000
        self.type("S:T1 recovered")
        self.settle(6)

    def ph_switch_arrivals(self, handoff, flag):
        """Background jobs that finish around an armed clear: where does each notification land?"""
        for k, d in enumerate([1.0, 1.5, 2.0, 2.5, 3.0, 4.0]):
            TOK[0] = 120_000
            n0 = len(msg_bodies(self.mock))
            sid0 = self.sid()
            t0 = time.time()
            self.type(f"S:A1 arg={handoff} delay={d} tag=t{k}")
            self.settle(10)
            time.sleep(max(0, d + 3 - (time.time() - t0)))
            self.settle(3)
            reqs = msg_bodies(self.mock)[n0:]
            mark = f"NOTIF-t{k}"
            where = []
            for b in reqs:
                f = flat(b)
                if f"task-notification" in f and mark in f:
                    conv = "old" if f"S:A1 arg={handoff} delay={d}" in f else "new"
                    hand = "after-handoff" if "cleared its own context" in f and f.index("cleared its own context") < f.rindex(mark) else "before-handoff" if "cleared its own context" in f else "no-handoff"
                    where.append(f"{conv}/{hand}")
            cancelled = any("clear cancelled" in flat(b) for b in reqs)
            print(f"  delay {d}s: cleared={self.sid() != sid0} cancelled={cancelled} notification seen in: {sorted(set(where)) or 'NOWHERE'}"
                  f" | {[l[-140:] for l in self.mod_lines() if 'cleared' in l or 'cancelled' in l or 'held' in l][-2:]}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", default=os.path.realpath(shutil.which("claude") or "claude"))
    ap.add_argument("--phases", default="notice,compact,cancel_tool,cancel_prompt,clear,hop")
    ap.add_argument("--beside", default="", help="other mods of ../ to load beside it, comma separated")
    ap.add_argument("--host-binaries", nargs="*", default=None, help="binaries for the stream-json host phase (default: --binary)")
    ap.add_argument("--wait", type=float, default=0)
    ap.add_argument("--permission-mode", default="", help="run the lead in this permission mode instead of skipping permissions")
    args = ap.parse_args()
    args.host_binaries = args.host_binaries or [args.binary]
    return Run(args).main()


if __name__ == "__main__":
    sys.exit(main())
