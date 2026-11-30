// Run: node --experimental-strip-types test_ledger.mts   (exit code = number of failures)
import { isUnreadRefusal, judge, normUrl, parsePublished, rewriteDescription, savedFromVersion } from "./hooks/register.ts"
import type { Entry, Published } from "./hooks/register.ts"

let failures = 0
const eq = (name: string, got: unknown, want: unknown) => {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    failures++
    console.log(`FAIL ${name}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`)
  }
}

// Texts as Claude Code 2.1.321 writes them.
const published = "Published /tmp/x/page_big.html at https://claude.ai/artifact/Y9f6F6w3Nw2XXJaqG2Awrd (Version 4, version id 1796062414-011c)\n\nLive subscription: none"
eq("parse", parsePublished(published), { path: "/tmp/x/page_big.html", url: "https://claude.ai/artifact/Y9f6F6w3Nw2XXJaqG2Awrd", seq: 4, versionId: "1796062414-011c" })
eq("parse other text", parsePublished("You hadn't viewed the live version"), undefined)
eq("normUrl", normUrl(" https://claude.ai/artifact/abc/?x=1#y "), "https://claude.ai/artifact/abc")
eq("refusal", isUnreadRefusal({ isError: true, text: "You hadn't viewed the live version of this artifact, so the publish was refused. Against" }), true)
eq("refusal (permission time)", isUnreadRefusal({ isError: true, text: "You haven't viewed the latest version of this artifact (the content host" }), true)
eq("not a refusal", isUnreadRefusal({ text: "You hadn't viewed the live version of this artifact" }), false)
eq("saved from", savedFromVersion('File saved: "/x/index.html" (135062 bytes, "text/html", sha256 fd) — "index.html" from version 1796062414-011c. This copy'), "1796062414-011c")
eq("description", rewriteDescription('x. Claude first reads the artifact with `action: "read"` and builds on the version that comes back. A publish to an artifact this conversation has not read or published is refused and hands Claude the live version to build on. y').includes("publishes that file with `url` directly"), true)
eq("description unchanged when wording moved", rewriteDescription("other text"), "other text")

const entry = (versionId: string, seq: number, clean = true): Entry => ({ versionId, seq, clean, sessionId: "s", agentId: "main", at: 0 })
const pub = (versionId: string, seq: number): Published => ({ path: "/f", url: "u", seq, versionId })
eq("no entry starts clean", judge(undefined, pub("v1", 1), undefined, false), true)
eq("unchanged republish keeps clean", judge(entry("v5", 5), pub("v5", 5), "v5", false), true)
eq("unchanged republish keeps dirty", judge(entry("v5", 5, false), pub("v5", 5), "v5", false), false)
eq("replaced own clean version", judge(entry("v5", 5), pub("v6", 6), "v5", false), true)
eq("replaced someone else's version", judge(entry("v5", 5), pub("v7", 7), "v6", false), false)
eq("server kept foreign live version (merged to identical)", judge(entry("v5", 5), pub("v6", 6), "v6", false), false)
eq("server kept live version, no chain yet", judge(undefined, pub("v6", 6), "v6", false), true)
eq("dirty stays dirty", judge(entry("v5", 5, false), pub("v6", 6), "v5", false), false)
eq("lease, nothing in between", judge(entry("v5", 5), pub("v6", 6), "v5", true), true)
eq("lease, a version landed in between", judge(entry("v5", 5), pub("v7", 7), "v5", true), false)
eq("unknown replaced, sequential", judge(entry("v5", 5), pub("v6", 6), undefined, false), true)
eq("unknown replaced, gap", judge(entry("v5", 5), pub("v7", 7), undefined, false), false)

console.log(failures === 0 ? "all passed" : `${failures} failed`)
process.exit(failures)
