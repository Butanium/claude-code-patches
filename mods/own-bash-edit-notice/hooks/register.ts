// The engine's `edited_text_file` notice ("Note: <file> changed on disk since you last
// read it…" plus a diff snippet) also fires when the session changed the file itself
// through Bash (python/sed/heredoc). When the session made the change the snippet is
// up to 8 KB of repeated context; when someone else did, it is the only way the session
// learns the file moved under it, so swallowing a real outside change is the dangerous
// direction. The notice is cut to one line only when ALL of these hold:
//   - a Bash command of this loop ran since the previous model request (the notice is
//     computed for the first request after the change);
//   - that command names the file by its absolute path, `~` path or the path as the
//     notice shows it, or by its path relative to the session cwd or to a directory the
//     command `cd`s into;
//   - it plausibly WROTE it: a redirect into that path, or a writing verb (sed -i, tee,
//     mv/cp, patch, truncate, git checkout/restore/apply/stash/reset, a python/node/perl/
//     ruby script) in a command naming it. `cat`, `jq .`, `git diff`, `grep` don't count.
// The short text is written into the transcript row itself (`session.append`, door
// `attachment`), so a resume or a `--resume --fork-session` fork reads it from its own
// transcript and sends what its parent sent. Only a session whose transcript holds the row
// can get the short text.
// Before 0.0.7 the row kept the full notice and the short text was saved in $.store under
// a hash of the session cwd plus the notice, then replayed whenever that notice came up
// again. Sessions from before still need that replay to keep their prompt cache, so it
// stays, read-only. A saved entry is deleted as soon as the same notice is kept in full by
// this version, so it cannot be replayed onto a change the session did not make.

const WRITE_VERB = /\bsed\s+(?:-\S+\s+)*-i|\bperl\s+-\S*i|\btee\b|\bmv\b|\bcp\b|\bpatch\b|\btruncate\b|\bgit\s+(?:checkout|restore|apply|stash|reset)\b|\bpython3?\b|\bnode\b|\bruby\b|\bperl\b/
// The row's text: the notice, inside the engine's <system-reminder> wrapper when it has one.
const NOTE = /^(<system-reminder>\n)?(Note: (.+?) changed on disk since you last read it[\s\S]*?)(\n<\/system-reminder>)?$/
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")

type Ran = { cmd: string; step: number }
const steps = new Map<string, number>() // loop -> model requests sent so far
const ran = new Map<string, Ran[]>()   // loop -> Bash commands, tagged with the step they followed
const loop = (e: any): string => e.agentId ?? "main"

function forms(shown: string, abs: string, home: string): string[] {
  const out = new Set([shown, abs])
  if (home && abs.startsWith(home + "/")) out.add("~" + abs.slice(home.length))
  return [...out].filter(Boolean)
}

function resolve(p: string, home: string, cwd: string): string {
  const raw = home && (p === "~" || p.startsWith("~/")) ? home + p.slice(1) : p
  const out: string[] = []
  for (const s of (raw.startsWith("/") ? raw : `${cwd}/${raw}`).split("/")) {
    if (s === "..") out.pop()
    else if (s && s !== ".") out.push(s)
  }
  return "/" + out.join("/")
}

// The file's path relative to the session cwd and to every directory the command `cd`s into.
function relatives(c: string, abs: string, home: string, cwd: string): string[] {
  const dirs = [cwd]
  for (const m of c.matchAll(/(?:^|[;&|(\n])\s*cd\s+(['"]?)([^\s'";&|)]+)\1/g)) dirs.push(resolve(m[2], home, cwd))
  return [...new Set(dirs.filter((d) => d && abs.startsWith(d + "/")).map((d) => abs.slice(d.length + 1)))]
}

// FNV-1a over UTF-16 code units, two seeds: 64 bits, no imports needed.
export function noticeKey(text: string): string {
  let a = 0x811c9dc5, b = 0x01000193 ^ 0x5bd1e995
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i)
    a = Math.imul(a ^ c, 0x01000193)
    b = Math.imul(b ^ c, 0x01000193) ^ (b >>> 15)
  }
  return "short:" + (a >>> 0).toString(16).padStart(8, "0") + (b >>> 0).toString(16).padStart(8, "0")
}

async function forget($: any, key: string): Promise<void> {
  try {
    if ((await $.store.get(key)) !== undefined) await $.store.delete(key)
  } catch (err) {
    $.ui.log(`own-bash-edit-notice: could not delete a saved shortening (${err})`, { to: "debug" })
  }
}

export function wrote(cmd: string, shown: string, abs: string, home: string, cwd: string): boolean {
  const c = cmd.replace(/\d?>&\d|&>\s*\/dev\/null|\d?>>?\s*\/dev\/null/g, " ")
  const names = forms(shown, abs, home)
  const rels = relatives(c, abs, home, cwd)
  const named = names.some((f) => c.includes(f))
    || rels.some((r) => new RegExp(`(?:^|[\\s'"=(,:])${esc(r)}(?:$|[\\s'"),;|&:])`).test(c))
  if (!named) return false
  if ([...names, ...rels].some((f) => new RegExp(`>>?\\s*['"]?${esc(f)}(?:['"\\s;|&)]|$)`).test(c))) return true
  return WRITE_VERB.test(c)
}

export function register(on: any): void {
  on("turn.step", async function* ($: any, e: any, next: any) {
    steps.set(loop(e), (steps.get(loop(e)) ?? 0) + 1)
    return yield* next(e) // turn.step streams: forward the chunks untouched
  })

  on("tool.call", { tool: "Bash" }, async ($: any, e: any, next: any) => {
    const list = ran.get(loop(e)) ?? []
    list.push({ cmd: String(e.command ?? ""), step: steps.get(loop(e)) ?? 0 })
    ran.set(loop(e), list.slice(-20))
    return next(e)
  })

  on("session.append", { door: "attachment" }, async ($: any, e: any, next: any) => {
    if (e.message?.name !== "edited_text_file") return next(e)
    const blocks: any[] = e.message.content ?? []
    const at = blocks.findIndex((b) => b?.type === "text" && NOTE.test(b.text))
    if (at < 0) return next(e)
    const [, open = "", inner, shown, close = ""] = NOTE.exec(blocks[at].text)!
    const cwd = await $.session.cwd()
    // A hooks module has no `process`: HOME comes through $.env.
    const home = (await $.env.get("HOME")) ?? ""
    let abs = shown.startsWith("~/") && home ? home + shown.slice(1) : shown
    if (!abs.startsWith("/")) abs = `${cwd}/${abs.replace(/^\.\//, "")}`
    // The row is appended before the next request's turn.step, so the commands tagged with
    // the current step are the ones that ran after the latest request. If a build appended
    // it after turn.step instead, no command would match and the full notice would stay.
    const now = steps.get(loop(e)) ?? 0
    const recent = (ran.get(loop(e)) ?? []).filter((r) => r.step === now)
    const cmd = recent.map((r) => r.cmd).findLast((c) => wrote(c, shown, abs, home, cwd))
    $.ui.log(`own-bash-edit-notice: ${abs} at step ${now}, ${recent.length} candidate command(s), `
      + (cmd === undefined ? "full notice kept" : "shortened"), { to: "debug" })
    if (cmd === undefined) {
      await forget($, noticeKey(cwd + "\0" + inner))
      return next(e)
    }
    const head = cmd.replace(/\s+/g, " ").slice(0, 80)
    const text = `Note: ${shown} changed on disk after your own Bash command (\`${head}\`), so its diff is left out. `
      + `The copy of it in your context is stale; Read it before relying on its exact current content.`
    const content = blocks.map((b, j) => (j === at ? { ...b, text: open + text + close } : b))
    return next({ ...e, message: { ...e.message, content } })
  })

  // Rows stored in full before 0.0.7 whose short text is in $.store. Nothing is added to it.
  on("prompt.attachment", { type: "edited_text_file" }, async ($: any, e: any, next: any) => {
    if (!/^Note: .+? changed on disk since you last read it/.test(e.text)) return next(e)
    const saved = await $.store.get(noticeKey((await $.session.cwd()) + "\0" + e.text))
    return next(typeof saved === "string" ? { ...e, text: saved } : e)
  })
}
