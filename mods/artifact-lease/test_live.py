#!/usr/bin/env python3
"""Live check of the artifact-lease mod against real artifacts (spends a few haiku turns).

    python3 test_live.py [--binary PATH] [--only basic,unchanged,dirty]

Each scenario runs fresh `claude -p` sessions in ONE sandbox (tests/_harness.Sandbox: copied
credentials, no hooks), so they share the mod's ledger; the mod is loaded with
CLAUDE_CODE_PLUGIN_DIRS. Every session is told to make exactly the Artifact calls given, and the
verdict reads the tool results from the transcripts. The first run creates two private probe
artifacts and keeps their links in ~/.cache/artifact-lease-test.json.

  basic      a fresh session publishes an edited copy of the file this machine last published
             -> "Published" plus the lease note; after another file is published there, a fresh
             session gets core's refusal
  unchanged  lease, then the same session publishes again, then a fresh session publishes the
             file unchanged -> all go through, no "published by someone else" note, chain clean
  dirty      another file is published there, a session is refused and resends until it goes
             through (it replaced someone else's version) -> a fresh session gets core's refusal
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "tests"))
from _harness import Sandbox, walk_strings  # noqa: E402

STATE = Path.home() / ".cache" / "artifact-lease-test.json"
LEASE_NOTE = "Published without re-reading"
RACE_NOTE = "published by someone else between that check"
REFUSAL = "You hadn't viewed the live version of this artifact"


def page(rows: int) -> str:
    body = "\n".join(f"<tr><td>{i}</td><td>row {i} lorem ipsum dolor sit amet consectetur</td></tr>" for i in range(rows))
    return ("<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>Lease Probe</title>\n"
            "<style>:root{--bg:#fff;--fg:#111}@media (prefers-color-scheme: dark){:root:not([data-theme=\"light\"])"
            "{--bg:#111;--fg:#eee}}:root[data-theme=\"dark\"]{--bg:#111;--fg:#eee}body{background:var(--bg);"
            f"color:var(--fg);margin:16px}}</style></head><body>\n<table>\n{body}\n</table>\n</body></html>\n")


def session(sb: Sandbox, calls: list[dict], env: dict) -> dict:
    sid = str(uuid.uuid4())
    steps = "\n".join(f"{i + 1}. Artifact tool with exactly this input JSON: {json.dumps(c)}" for i, c in enumerate(calls))
    prompt = (f"This is an automated test of a tool. Make exactly {len(calls)} tool call(s), in this order, one at a "
              f"time, each after the previous result arrived, whatever the results say:\n{steps}\nNo other keys, no "
              "other tools, do not read or edit any file. After the last result, reply with the single word done.")
    r = sb.run_print(prompt, "--permission-mode", "bypassPermissions", "--session-id", sid, timeout=400,
                     env={"CLAUDE_CODE_ARTIFACT": "1", **env})
    rows = [x for x in sb.rows() if x.get("sessionId") == sid]
    uses, results, notes = [], {}, []
    for row in rows:
        content = (row.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                uses.append(b)
            elif isinstance(b, dict) and b.get("type") == "tool_result":
                results[b["tool_use_id"]] = "\n".join(walk_strings(b.get("content")))
        att = row.get("attachment")
        if att and LEASE_NOTE in "\n".join(walk_strings(att)):
            notes.append("\n".join(walk_strings(att)))
    return {"rc": r.returncode, "results": [results.get(u["id"], "") for u in uses], "notes": notes}


def ledger(sb: Sandbox) -> dict:
    out = {}
    for p in (sb.config / "plugins" / "store").glob("artifact-lease*.json"):
        for k, v in json.loads(p.read_text()).items():
            out[k.split("\0")[-1].rsplit("/", 1)[-1]] = v
    return out


def ensure_artifacts(binary: Path, mod: Path) -> dict:
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if "url" in state:
        return state
    with Sandbox(binary, "artlease-create") as sb:
        f = sb.cwd / "probe.html"
        f.write_text(page(1500))  # ~120 KB: past the size where core inlines the whole page
        res = session(sb, [{"action": "publish", "file_path": str(f), "icon": "chart",
                            "description": "artifact-lease test fixture"}], {})
        m = re.search(r"https://claude\.ai/artifact/[\w-]+", res["results"][0] if res["results"] else "")
        if not m:
            raise SystemExit(f"could not create the probe artifact: {res}")
        state = {"url": m.group(0)}
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state))
    return state


def run(name: str, binary: Path, mod: Path, url: str) -> tuple[bool, str]:
    env = {"CLAUDE_CODE_PLUGIN_DIRS": str(mod)}
    base = page(1500)
    edited = base.replace("row 42 lorem", "row 42 EDITED lorem", 1)
    with Sandbox(binary, f"artlease-{name}") as sb:
        f, g = sb.cwd / "page.html", sb.cwd / "other.html"
        pub = lambda path, **kw: {"action": "publish", "file_path": str(path), "url": url, **kw}  # noqa: E731
        f.write_text(base)
        session(sb, [pub(f, force=True)], env)  # starts f's chain
        if name == "basic":
            f.write_text(edited)
            s1 = session(sb, [pub(f)], env)
            g.write_text(base.replace("row 77 lorem", "row 77 FOREIGN lorem", 1))
            session(sb, [pub(g, force=True)], env)
            f.write_text(edited.replace("row 13 lorem", "row 13 AGAIN lorem", 1))
            s3 = session(sb, [pub(f)], env)
            ok = (s1["results"][:1] and s1["results"][0].startswith("Published") and s1["notes"]
                  and s3["results"][:1] and s3["results"][0].startswith(REFUSAL))
            return bool(ok), f"lease: {s1['results'][0][:60]!r} notes={len(s1['notes'])}; after foreign: {s3['results'][0][:60]!r}"
        if name == "unchanged":
            f.write_text(edited)
            s1 = session(sb, [pub(f), pub(f)], env)
            s2 = session(sb, [pub(f)], env)
            entry = ledger(sb).get("page.html", {})
            ok = (all(r.startswith("Published") for r in s1["results"] + s2["results"]) and len(s1["results"]) == 2
                  and not any(RACE_NOTE in n for n in s1["notes"] + s2["notes"]) and entry.get("clean") is True)
            return ok, f"results={[r[:40] for r in s1['results'] + s2['results']]} ledger={entry}"
        if name == "dirty":
            g.write_text(base.replace("row 77 lorem", "row 77 FOREIGN lorem", 1))
            session(sb, [pub(g, force=True)], env)
            f.write_text(edited)
            s2 = session(sb, [pub(f)] * 3, env)
            f.write_text(edited.replace("row 13 lorem", "row 13 AGAIN lorem", 1))
            s3 = session(sb, [pub(f)], env)
            entry = ledger(sb).get("page.html", {})
            ok = (any(r.startswith("Published") for r in s2["results"]) and entry.get("clean") is False
                  and s3["results"][:1] and s3["results"][0].startswith(REFUSAL))
            return bool(ok), f"merge session: {[r[:40] for r in s2['results']]}; ledger={entry}; fresh: {s3['results'][0][:60]!r}"
    raise SystemExit(f"unknown scenario {name}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", type=Path, default=Path.home() / ".local/bin/claude")
    ap.add_argument("--only", default="basic,unchanged,dirty")
    a = ap.parse_args()
    binary = a.binary.resolve()
    url = ensure_artifacts(binary, HERE)["url"]
    failed = 0
    for name in a.only.split(","):
        ok, detail = run(name, binary, HERE, url)
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    return failed


if __name__ == "__main__":
    sys.exit(main())
