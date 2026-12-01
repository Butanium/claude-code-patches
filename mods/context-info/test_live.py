#!/usr/bin/env python3
"""Live check of the context-info mod on the real API (Haiku, a few small requests).

1. A real model, told only the tool names, loads `clear_with_handoff` through ToolSearch, writes
   a handoff, calls the tool, and its continuation reads the handoff.
2. After the model loaded a mod tool, a `--fork-session` fork reads the parent's prompt cache,
   with the mod and without it (`cache_read_input_tokens`).

    python3 test_live.py [--binary PATH] [--keep]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "tests"))
from _harness import Sandbox  # noqa: E402

T = "mcp__context-info__"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", default=os.path.realpath(shutil.which("claude") or "claude"))
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    settings = {"env": {"CLAUDE_CODE_ENABLE_FUNCTION_HOOKS": "1", "DISABLE_AUTOUPDATER": "1"}}
    mod_env = {"CLAUDE_CODE_PLUGIN_DIRS": str(HERE), "DISABLE_AUTOUPDATER": "1"}
    fails = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal fails
        fails += not ok
        print(f"  {'PASS' if ok else 'FAIL'}  {name}{'  -- ' + detail if detail else ''}", flush=True)

    with Sandbox(a.binary, "ctxinfo-live", settings=settings, keep=a.keep) as sb:
        def lead_sid() -> str:
            ts = [p for p in sb.transcripts() if p.stem not in forks]
            return max(ts, key=lambda p: p.stat().st_mtime).stem

        def run_p(prompt: str, *args: str, mod: bool) -> dict:
            r = subprocess.run([str(sb.binary), "-p", prompt, "--model", "haiku", "--output-format", "json",
                                "--dangerously-skip-permissions", *args], cwd=sb.cwd, env=sb.env(**(mod_env if mod else {})),
                               capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
            try:
                j = json.loads(r.stdout)
                forks.add(j.get("session_id"))
                return j
            except ValueError:
                return {"error": r.stdout[-300:] + r.stderr[-300:]}

        forks: set = set()
        debug = sb.root / "lead-debug.log"
        sb.start_interactive(["--model", "haiku", "--dangerously-skip-permissions", "--debug-file", str(debug)], env=mod_env)
        time.sleep(3)

        sb.send(f"Use ToolSearch with the query select:{T}compact to load that tool. Do not call it. Then reply READY.")
        sb.wait_idle(timeout=180)
        sid = lead_sid()
        loaded = "ToolSearchTool: selected " + T + "compact" in debug.read_text(errors="replace")
        check("the model loaded the mod tool through ToolSearch", loaded)
        for mod in (True, False):
            j = run_p("Reply with the single word OK.", "--resume", sid, "--fork-session", mod=mod)
            u = j.get("usage") or {}
            read, wrote = u.get("cache_read_input_tokens", 0), u.get("cache_creation_input_tokens", 0)
            check(f"fork {'with' if mod else 'without'} the mod, after a tool load, reads the parent's cache",
                  read > 5 * max(wrote, 1) or (read > 10_000 and wrote < 3_000), f"cache read {read}, cache written {wrote} {j.get('error', '')}")

        handoff = sb.cwd / "handoff.md"
        sb.send(f"Now do this, in order: 1) write the file {handoff} with the Write tool, containing one line: the secret word is KIWI. "
                f"2) load the tool {T}clear_with_handoff with ToolSearch (query select:{T}clear_with_handoff) and call it with "
                f"handoff_path {handoff}. 3) End your turn with one line. Do not call any other tool after it.")
        time.sleep(20)
        sb.wait_idle(timeout=240)
        time.sleep(5)
        sb.wait_idle(timeout=240)
        new = lead_sid()
        check("a real model cleared its own context through the tool", new != sid, f"{sid[:8]} -> {new[:8]}")
        rows = [json.loads(l) for l in (sb.transcripts()[0].parent / f"{new}.jsonl").read_text().splitlines() if l.strip()]
        js = json.dumps(rows)
        check("its continuation was prompted to read the handoff, and read it",
              "cleared its own context" in js and '"name": "Read"' in js.replace('"name":"Read"', '"name": "Read"') and "KIWI" in js)
        sb.send("What is the secret word? Reply with the word only.")
        sb.wait_idle(timeout=180)
        check("the continuation knows what the handoff said", "KIWI" in sb.capture()[-600:], sb.capture()[-200:].strip().replace("\n", " | "))
        for l in [l for l in debug.read_text(errors="replace").splitlines() if "[context-info] $.ui.log" in l][-8:]:
            print("  dbg " + l[-220:])
        try:
            sb.tmux("kill-server")
        except Exception:  # noqa: BLE001
            pass
    print("ok" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
