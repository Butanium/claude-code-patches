// artifact-lease: let a session publish over an artifact it has not read, without re-reading it,
// when the live version is still the one this machine last published from the same local file.
//
// Stock Claude Code refuses a publish with `url` from a session that has neither read nor published
// the artifact, and the refusal hands the live page over (whole below ~50k chars, else a diff, else
// "Read every line" of a saved copy). This mod keeps a ledger, shared by every session on the machine
// ($.store is one file-locked JSON file), of (artifact url, real path of the published file) ->
// the last version published from that file and whether that chain of versions ever replaced
// someone else's version ("clean"). When core refuses as unread and the live version id is still a
// clean ledger version for that file, the mod publishes again with `force: true`; only that second
// call's messages reach the transcript, so the refused content never enters the context.
//
// Clean rule: a publish from F extends F's clean chain when the version it replaced is F's clean
// ledger version. The replaced version is this loop's own last publish of F when nothing refused in
// between (core then published under the server's version precondition), else the live version read
// just before the call (`read` with `path`, mod-internal: no transcript row, does not count as
// viewing), else, if that read failed, the version numbers. A file with no ledger entry starts a
// clean chain at its first publish. Anything else is recorded dirty, and a dirty entry stays dirty:
// someone else's content may be in it, and a later regeneration of the file would drop it unchecked.

const VERSION_ID = String.raw`[0-9]+-[0-9a-f]+`
const PUBLISHED = new RegExp(String.raw`^Published (.+?) at (https://claude\.ai/\S+?) \(Version (\d+), version id (${VERSION_ID})\)`)
const UNREAD = /^You hadn't viewed the live version of this artifact|^You haven't viewed the latest version of this artifact/
const SAVED_FROM = new RegExp(String.raw`from version (${VERSION_ID})`)
const OLD_ADVICE = 'Claude first reads the artifact with `action: "read"` and builds on the version that comes back. '
  + "A publish to an artifact this conversation has not read or published is refused and hands Claude the live version to build on."
const NEW_ADVICE = "When Claude has the local file the artifact was last published from, it publishes that file with `url` "
  + "directly instead of reading the artifact first: if the live page is still the version last published from that "
  + "file on this machine, the publish goes through; otherwise the refusal hands Claude the live version, or how it "
  + "differs from what Claude sent, to merge before publishing again, and if the refusal saves the live page to a file "
  + 'instead, Claude follows its instructions. Without such a file, Claude first reads the artifact with `action: "read"` '
  + "and builds on the version that comes back. This replaces the advice under `url` to always read first."

export type Entry = { versionId: string; seq: number; clean: boolean; sessionId: string; agentId: string; at: number }
export type Published = { path: string; url: string; seq: number; versionId: string }

const loopOf = (e: any): string => e.agentId ?? "main"
const keyOf = (url: string, real: string): string => `lease\0${url}\0${real}`
// Per process and loop: the version this loop last published for a ledger key. Cleared when a
// publish of that url is refused, since core then hands over a version this loop did not publish.
const lastOwn = new Map<string, string>()

export function normUrl(u: string): string {
  return u.trim().replace(/[?#].*$/, "").replace(/\/+$/, "")
}

export function parsePublished(text: string | undefined): Published | undefined {
  const m = PUBLISHED.exec(text ?? "")
  return m ? { path: m[1], url: normUrl(m[2]), seq: Number(m[3]), versionId: m[4] } : undefined
}

export function isUnreadRefusal(r: any): boolean {
  return r?.isError === true && UNREAD.test(String(r.text ?? ""))
}

export function savedFromVersion(text: string | undefined): string | undefined {
  return SAVED_FROM.exec(text ?? "")?.[1]
}

export function rewriteDescription(description: string): string {
  return description.includes(OLD_ADVICE) ? description.replace(OLD_ADVICE, NEW_ADVICE) : description
}

// Whether the new publish keeps the file's chain clean. `replaced` is the version it replaced when
// known; `leased` is set when this call was the mod's forced publish over that version.
export function judge(prev: Entry | undefined, pub: Published, replaced: string | undefined, leased: boolean): boolean {
  if (prev !== undefined && pub.versionId === prev.versionId) return prev.clean // republished unchanged
  // The server kept the live version (what was sent equals it). Not this file's version (branch above),
  // so the live page is someone else's: dirty, unless the file has no chain yet.
  if (replaced !== undefined && pub.versionId === replaced) return prev === undefined
  if (prev === undefined) return true // first publish from this file on this machine starts the chain
  if (!prev.clean) return false
  if (leased) return pub.seq === prev.seq + 1 // anything else landed between the check and the publish
  if (replaced !== undefined) return replaced === prev.versionId
  return pub.seq === prev.seq + 1
}

async function realPath($: any, p: string): Promise<string> {
  const abs = p.startsWith("/") || /^[A-Za-z]:[\\/]/.test(p) ? p : `${await $.session.cwd()}/${p}`
  const st = await $.fs.stat(abs, { resolve: true }).catch(() => undefined)
  return st?.realPath ?? abs
}

// The live version id, without a transcript row and without counting as viewing it.
async function liveVersion($: any, url: string): Promise<string | undefined> {
  try {
    const r = await $.tool.call({ tool: "Artifact", action: "read", url, path: "index.html" })
    if (r?.deny !== undefined || r?.isError) return undefined
    return savedFromVersion(r?.text)
  } catch {
    return undefined
  }
}

// True when the file's last publisher is another loop of this process, or another session that is
// working right now (~/.claude/sessions/<pid>.json says busy and the pid is alive).
async function writerBusy($: any, entry: Entry, sessionId: string, loop: string): Promise<boolean> {
  if (entry.sessionId === sessionId) return entry.agentId !== loop
  const home = (await $.env.get("HOME")) ?? ""
  const dir = `${(await $.env.get("CLAUDE_CONFIG_DIR")) ?? `${home}/.claude`}/sessions`
  for (const f of await $.fs.list(dir).catch(() => [])) {
    if (!f.name.endsWith(".json")) continue
    let s: any
    try {
      s = JSON.parse(await $.fs.read(`${dir}/${f.name}`))
    } catch {
      continue
    }
    if (s?.sessionId !== entry.sessionId) continue
    if (s.status !== "busy") return false
    const hasProc = await $.fs.exists("/proc/self").catch(() => false)
    return hasProc ? await $.fs.exists(`/proc/${s.pid}`).catch(() => false) : true
  }
  return false
}

function argsOf(e: any): any {
  const { tool: _tool, tool_use_id: _id, agentId: _agent, ...args } = e
  return args
}

export function register(on: any): void {
  on("tool.describe", { tool: "Artifact" }, async ($: any, e: any, next: any) => {
    const r = await next(e)
    const description = rewriteDescription(r.description)
    if (description === r.description) $.ui.log("artifact-lease: Artifact description wording changed; advice left as is", { to: "debug" })
    return { ...r, description }
  })

  on("tool.call", { tool: "Artifact" }, async ($: any, e: any, next: any) => {
    const action = e.action ?? "publish"
    if (action !== "publish" || typeof e.file_path !== "string" || e.type_url !== undefined) return next(e)
    const loop = loopOf(e)
    const sessionId: string = await $.session.id()
    const real = await realPath($, e.file_path)
    const urlIn = typeof e.url === "string" ? normUrl(e.url) : undefined
    const keyIn = urlIn !== undefined ? keyOf(urlIn, real) : undefined
    const entry = keyIn !== undefined ? ((await $.store.get(keyIn)) as Entry | undefined) : undefined

    let replaced = keyIn !== undefined ? lastOwn.get(`${loop}\0${keyIn}`) : undefined
    let liveBefore: string | undefined
    if (replaced === undefined && entry?.clean && urlIn !== undefined) {
      liveBefore = await liveVersion($, urlIn)
      replaced = liveBefore
    }

    let r = await next(e)
    let leased: string | undefined
    let answered: any // set when the forced publish answers the model's call instead of core's refusal
    if (isUnreadRefusal(r) && urlIn !== undefined && entry?.clean && e.edits === undefined && e.force === undefined
        && e.agentId === undefined) {
      const live = liveBefore ?? (await liveVersion($, urlIn))
      const allowed = live === entry.versionId && !(await writerBusy($, entry, sessionId, loop))
        && (await $.tool.check({ tool: "Artifact", input: { ...argsOf(e), force: true } }).catch(() => undefined))?.decision === "allow"
      $.ui.log(`artifact-lease: ${urlIn} live=${live} ledger=${entry.versionId} -> ${allowed ? "lease" : "no lease"}`, { to: "debug" })
      if (allowed) {
        // A second next(e) is refused: core binds a publish's approval to its tool_use_id
        // ("approval_replayed"). The forced publish runs as this plugin's own call instead, and its
        // record answers the model's call; core maps it with the tool's own mapper.
        const r2 = await $.tool.call({ tool: "Artifact", ...argsOf(e), force: true }).catch(() => undefined)
        if (r2 === undefined || r2.isError || r2.deny !== undefined) return r // the refusal it would have got
        answered = r2
        r = r2
        leased = live
        replaced = live
      }
    }
    if (r?.isError || r?.deny !== undefined) {
      if (keyIn !== undefined) lastOwn.delete(`${loop}\0${keyIn}`)
      return r
    }

    const pub = parsePublished(r?.text)
    if (pub === undefined) return r
    const key = keyOf(pub.url, real)
    if (key !== keyIn) replaced ??= lastOwn.get(`${loop}\0${key}`) // a redeploy without `url`
    const prev = key === keyIn ? entry : ((await $.store.get(key)) as Entry | undefined)
    const clean = judge(prev, pub, replaced, leased !== undefined)
    const next_: Entry = { versionId: pub.versionId, seq: pub.seq, clean, sessionId, agentId: loop, at: Date.now() }
    await $.store.set(key, next_).catch((err: unknown) => $.ui.log(`artifact-lease: could not record ${pub.url} (${err})`))
    lastOwn.set(`${loop}\0${key}`, pub.versionId)

    const notes: string[] = []
    if (leased !== undefined) {
      notes.push(`Published without re-reading: the live page was still version ${leased}, `
        + "the version this machine last published from this file.")
      if (prev !== undefined && pub.versionId !== leased && pub.seq !== prev.seq + 1) {
        notes.push(`Version ${prev.seq + 1}${pub.seq - 1 > prev.seq + 1 ? `-${pub.seq - 1}` : ""} was published by someone `
          + "else between that check and this publish and was replaced; it is still in the artifact's history.")
      }
    }
    if (answered !== undefined) return { result: answered.result, context: [notes.join(" ")] }
    return notes.length > 0 ? { ...r, context: [...(r.context ?? []), notes.join(" ")] } : r
  })
}
