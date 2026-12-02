import type { EngineInterface, Register } from 'claude-code'

// Three things for the main loop of a session:
// - a one-line notice when its context passes 300k / 500k / 700k / 900k tokens;
// - three tools the model calls to shorten its own context: compact, clear_with_handoff, hop;
// - one compaction when a turn ends with "Prompt is too long", where the model cannot call a tool.
//
// Everything the model reads from this mod is a transcript row (an appended row, a submitted
// prompt, a tool result), so a resumed or forked process rebuilds the parent's request and
// reads its prompt cache. Rows are appended only while a step's last tool result is being
// stored: a row appended at `turn.complete` is missing from the first request of a turn that
// was already queued, so the live request and the transcript disagree.
//
// A tool call only arms its action. The action runs 200 ms after the turn ends, outside the
// `turn.complete` hook: awaiting inside it lets another mod's turn start in the conversation
// that is about to be left. State is in module variables and `$.store`, never `$.state`,
// which `/clear` and `/resume` wipe.

const NAME = 'context-info'
export const TOOLS = { compact: 'compact', clear: 'clear_with_handoff', hop: 'hop' } as const
const full = (t: string) => `mcp__${NAME}__${t}`

// ---------------------------------------------------------------- notices (pure part)

export const BIG_WINDOW = 1_000_000
export const BIG_THRESHOLDS = [300_000, 500_000, 700_000, 900_000]
export const SMALL_FRACTIONS = [0.7, 0.9]

export function thresholdsFor(window: number): number[] {
  return window >= BIG_WINDOW ? BIG_THRESHOLDS : SMALL_FRACTIONS.map(f => Math.round(window * f))
}

// How far below a threshold a measurement must fall before that threshold is announced again.
export const marginFor = (window: number) => (window >= BIG_WINDOW ? 50_000 : Math.round(window * 0.1))

// `announced` is the highest threshold the session was told about and has not fallen clearly
// below since (0: none). Returns the value to keep and the threshold to announce now, if any.
export function decide(tokens: number, window: number, announced: number): { announced: number; fire?: number } {
  const ths = thresholdsFor(window)
  const margin = marginFor(window)
  const kept = Math.max(0, ...ths.filter(t => t <= announced && tokens >= t - margin))
  const crossed = Math.max(0, ...ths.filter(t => tokens >= t))
  return crossed > kept ? { announced: crossed, fire: crossed } : { announced: kept }
}

const fmt = (n: number) => Math.round(n).toLocaleString('en-US')

export function noticeText(tokens: number, threshold: number, window: number, tools: readonly string[]): string {
  const means = tools.length
    ? ` (tools ${tools.map(t => `\`${full(t)}\``).join(', ')} through ToolSearch; the successor-context skill)`
    : ''
  return (
    `[Context info] Your context is now about ${fmt(tokens)} tokens (it passed ${fmt(threshold)}) of a ${fmt(window)} window. ` +
    `This is just fyi, feel free to continue what you're doing or plan a context adjustment${means}. ` +
    `No need to mention it to the person.`
  )
}

// ---------------------------------------------------------------- environment

// terminal: the REPL. desktop: the Claude desktop app's own CLI. bridge: a session started by
// `claude rc` (Remote Control). headless: `-p`, the Agent SDK, anything else that may end
// after one turn, where an armed action would add turns to a run meant to stop.
export type Env = 'terminal' | 'desktop' | 'bridge' | 'headless'

export function envOf(isInteractive: boolean, entrypoint: string | undefined, kind: string | undefined): Env {
  if (isInteractive) return 'terminal'
  if (entrypoint === 'claude-desktop') return 'desktop'
  if (kind === 'bridge') return 'bridge'
  return 'headless'
}

// The desktop app and Remote Control sessions have no /resume, and the app only opens
// sessions it created itself, so a ctxplan successor cannot be hopped onto there.
export function toolsIn(env: Env): string[] {
  if (env === 'terminal') return [TOOLS.compact, TOOLS.clear, TOOLS.hop]
  if (env === 'desktop' || env === 'bridge') return [TOOLS.compact, TOOLS.clear]
  return []
}

// ---------------------------------------------------------------- tools (text)

const WHEN = 'It runs when this turn ends: make this your last tool call and end your turn with one line.'
const MAIN_ONLY = 'Main conversation only; a subagent cannot call it.'

export const DESCRIPTIONS: Record<string, string> = {
  [TOOLS.compact]:
    `Compact this conversation yourself, as the person's /compact does: everything so far is replaced by a summary. ${WHEN} ` +
    `After the compaction you are prompted with \`then\` (default: "Continue what you were doing."), so an unattended session keeps working. ` +
    `\`instructions\` tells the summariser what to keep or stress. Before calling: put in writing anything you have only held in your thinking ` +
    `(a plan, a reason you will need again), and anything exact the summary could blur (ids, paths, numbers, the person's wording). ` +
    `Background tasks, Monitors and scheduled wakes keep running across a compaction. Refused under 20% of the window. ${MAIN_ONLY}`,
  [TOOLS.clear]:
    `Clear this conversation (the person's /clear) and start a fresh one that is told to read a handoff file you wrote. ${WHEN} ` +
    `Write the handoff first, to a file, and pass its path: the fresh context knows nothing else. Say in it what you were doing and why, ` +
    `what is done, what is next, the files and ids that matter, what is running in the background (task ids, Monitors, scheduled wakes; ` +
    `re-arm scheduled wakes from the new context, since the session id changes), who is waiting on you, and anything you have only held in ` +
    `your thinking. Skills and deferred tools you loaded must be loaded again. The old transcript is kept and named in the first prompt. ` +
    `\`note\` is one line quoted to your continuation. Any tool call after this one, or anything arriving before the turn ends ` +
    `(a prompt, a team message, a task notification), cancels the clear, and you are told. ${MAIN_ONLY}`,
  [TOOLS.hop]:
    `Switch this session onto a successor transcript written by the successor-context skill (ctxplan). First run ` +
    `\`ctxplan apply plan.toml\` WITHOUT --resume-here: it prints the successor's session id; pass it as \`session_id\`. ${WHEN} ` +
    `The successor must have been written during this turn from this session, unless \`force\` is true (an older successor, a hand-edited ` +
    `transcript). After the switch you are prompted with a welcome naming successor and source, plus \`welcome\`; \`rest: true\` sends no ` +
    `prompt (the successor then makes no model call until something wakes it, so end the plan's last summary by saying it hopped). ` +
    `Hop at a rest point: the successor loses every earlier thinking block, so write down what is only in your thinking, and the ` +
    `after-hop steps, somewhere it reads first. Scheduled wakes (CronCreate) are lost at a hop. Any tool call after this one, or anything ` +
    `arriving before the turn ends, cancels the hop, and you are told. Terminal sessions only. ${MAIN_ONLY}`,
}

const SCHEMAS: Record<string, Record<string, unknown>> = {
  [TOOLS.compact]: {
    type: 'object',
    properties: {
      instructions: { type: 'string', description: 'What the summary should keep or stress.' },
      then: { type: 'string', description: 'The prompt you get after the compaction.' },
    },
  },
  [TOOLS.clear]: {
    type: 'object',
    properties: {
      handoff_path: { type: 'string', description: 'Absolute path of the handoff file you wrote.' },
      note: { type: 'string', description: 'One line quoted to your continuation.' },
    },
    required: ['handoff_path'],
  },
  [TOOLS.hop]: {
    type: 'object',
    properties: {
      session_id: { type: 'string', description: 'The successor session id that ctxplan apply printed.' },
      rest: { type: 'boolean', description: 'Send no welcome prompt after the switch.' },
      welcome: { type: 'string', description: 'Text added to the welcome prompt.' },
      force: { type: 'boolean', description: 'Skip the check that the successor was written this turn from this session.' },
    },
    required: ['session_id'],
  },
}

// ---------------------------------------------------------------- state

type Pending =
  // `rescue`: armed by the mod itself for a turn that ended past the window.
  | { kind: 'compact'; instructions?: string; then?: string; rescue?: true }
  | { kind: 'clear'; handoffPath: string; note?: string }
  | { kind: 'hop'; sessionId: string; rest: boolean; welcome?: string }

type Arrival = { what: string; isPerson: boolean }

let env: Env = 'headless'
let isInteractive = false
let turnRunning = false
let turnStartedAt = 0
// Tool results of the running step: asked for by its response, and stored so far.
let expected: number | undefined
let stored = 0
let pending: Pending | undefined
let armingToolUseId: string | undefined
// What arrived since the running step began; copied to `arrivals` when an action is armed.
let stepArrivals: Arrival[] = []
let arrivals: Arrival[] = []
// A cancellation the model has not been told about yet.
let cancelNote: string | undefined
// Between the clear / resume command and the new conversation's first prompt.
let switching = false
let dropped: string[] = []
let firing = false
// The text the running main-loop turn started with, handed back after a rescue: the engine drops
// the prompt of a turn that failed past the window, so a wake would be lost.
let turnInput = ''
// A rescue ran and no turn has ended within the window since: no second one, as a compaction
// that did not bring the request under the window would repeat at every wake.
let rescued = false
const announcedBySession = new Map<string, number>()
let pruned = false

const DAY = 86_400_000
const storeKey = (sid: string) => `announced:${sid}`
const errText = (e: unknown) => (e instanceof Error ? e.message : String(e))
const oneLine = (s: string, n = 120) => {
  const t = s.replace(/\s+/g, ' ').trim()
  return t.length > n ? `${t.slice(0, n)}…` : t
}

function isProtocol(text: string): boolean {
  const t = text.trim()
  if (!t.startsWith('{')) return false
  try {
    const o = JSON.parse(t)
    return typeof o === 'object' && o !== null && typeof o.type === 'string'
  } catch {
    return false
  }
}

function arrive($: EngineInterface, a: Arrival): void {
  stepArrivals.push(a)
  if (!pending) return
  // A compaction keeps the session, so only the person's word withdraws it, at once.
  if (pending.kind === 'compact' && a.isPerson) cancel($, a.what)
  else arrivals.push(a)
}

// ---------------------------------------------------------------- notices (engine part)

async function loadAnnounced($: EngineInterface, sid: string): Promise<number> {
  const cached = announcedBySession.get(sid)
  if (cached !== undefined) return cached
  const v = (await $.store.get(storeKey(sid))) as { t?: number } | undefined
  const t = typeof v?.t === 'number' ? v.t : 0
  announcedBySession.set(sid, t)
  return t
}

async function saveAnnounced($: EngineInterface, sid: string, t: number): Promise<void> {
  announcedBySession.set(sid, t)
  if (t === 0) await $.store.delete(storeKey(sid))
  else await $.store.set(storeKey(sid), { t, at: Date.now() })
}

async function prune($: EngineInterface): Promise<void> {
  if (pruned) return
  pruned = true
  const now = Date.now()
  for (const k of await $.store.keys()) {
    if (!k.startsWith('announced:')) continue
    const v = (await $.store.get(k)) as { at?: number } | undefined
    if (typeof v?.at !== 'number' || now - v.at > 30 * DAY) await $.store.delete(k)
  }
}

async function append($: EngineInterface, text: string): Promise<boolean> {
  const r = await $.session.append({ message: { type: 'user', content: [{ type: 'text', text }] } })
  if (r.deny !== undefined) {
    $.ui.log(`${NAME}: append refused (${r.deny})`, { to: 'debug' })
    return false
  }
  return true
}

async function measure($: EngineInterface): Promise<void> {
  const { context } = await $.session.usage()
  if (context.tokens === undefined) return
  const sid = await $.session.id()
  const before = await loadAnnounced($, sid)
  const d = decide(context.tokens, context.window, before)
  if (d.fire === undefined) {
    if (d.announced !== before) await saveAnnounced($, sid, d.announced)
    return
  }
  if (!(await append($, noticeText(context.tokens, d.fire, context.window, toolsIn(env))))) return
  await saveAnnounced($, sid, d.announced)
  $.ui.log(`${NAME}: context passed ${fmt(d.fire)} tokens (now ${fmt(context.tokens)}); the model was told`)
}

// The step's last tool result is being stored: the one moment a row can be appended safely.
async function stepDone($: EngineInterface): Promise<void> {
  if (expected === undefined || stored < expected) return
  expected = undefined
  if (cancelNote !== undefined) {
    const note = cancelNote
    cancelNote = undefined
    if (!(await append($, note))) cancelNote = note
  }
  await measure($)
}

// ---------------------------------------------------------------- actions

const label = (p: Pending) => (p.kind === 'clear' ? 'clear' : p.kind)

function cancelText(p: Pending, why: string): string {
  if (p.kind === 'compact' && p.rescue) return `[${NAME}] The compaction this mod armed after "Prompt is too long" was withdrawn: ${why}.`
  const redo =
    p.kind === 'hop'
      ? 'run `ctxplan apply` again and call the tool again'
      : p.kind === 'clear'
        ? 'update the handoff and call the tool again'
        : 'call the tool again'
  return `[${NAME}] ${label(p)} cancelled: ${why}. If you still want it, stop or pause that source if it keeps firing, then ${redo}.`
}

function cancel($: EngineInterface, why: string): void {
  if (!pending) return
  cancelNote = cancelText(pending, why)
  $.ui.log(`${NAME}: ${label(pending)} cancelled: ${why}`)
  pending = undefined
  armingToolUseId = undefined
  arrivals = []
}

async function submit($: EngineInterface, text: string): Promise<void> {
  try {
    await $.prompt.submit({ text })
  } catch (err) {
    $.ui.log(`${NAME}: could not submit a prompt (${errText(err)})`)
  }
}

function releaseDropped($: EngineInterface): void {
  switching = false
  for (const text of dropped.splice(0)) void $.prompt.submit({ text, asUser: true }).catch(() => undefined)
}

async function runCompact($: EngineInterface, p: Extract<Pending, { kind: 'compact' }>): Promise<void> {
  const then = p.then?.trim() || 'Continue what you were doing.'
  const what = p.rescue ? 'The compaction this mod ran' : 'The compaction you asked for'
  if (p.rescue) rescued = true
  try {
    let sizes = ''
    if (isInteractive) {
      const r = await $.session.compact(p.instructions ? { instructions: p.instructions } : undefined)
      if (r.skip !== undefined) {
        await submit($, `[${NAME}] ${what} did not run: ${r.skip}. ${then}`)
        return
      }
      if (r.tokensBefore !== undefined && r.tokensAfter !== undefined) sizes = ` (${fmt(r.tokensBefore)} to ${fmt(r.tokensAfter)} tokens)`
    } else {
      await $.command.run({ command: 'compact', args: p.instructions ?? '' })
    }
    $.ui.log(`${NAME}: compacted ${p.rescue ? 'past the window' : "at the model's request"}${sizes}`)
    await submit($, `[${NAME}] ${what} is done${sizes}. ${then}`)
  } catch (err) {
    // Another turn got in first: keep the request for the next turn end.
    if (turnRunning) {
      pending = p
      return
    }
    // Past the window, a prompt would only fail again.
    if (p.rescue) {
      $.ui.log(`${NAME}: the compaction past the window failed: ${errText(err)}`)
      return
    }
    await submit($, `[${NAME}] ${what} failed: ${errText(err)}. ${then}`)
  }
}

// The turn's last row is the engine's answer to the API's context-limit error.
async function endedPastWindow($: EngineInterface): Promise<boolean> {
  const last = (await $.session.messages()).at(-1)
  return last?.role === 'assistant' && /^Prompt is too long/i.test(last.text.trim())
}

function rescueThen(input: string): string {
  const quoted = input.trim()
    ? ` The turn that failed started with this input, which the summary may not hold:\n\n${input.trim()}\n\n`
    : ' '
  return `Your context went past the window: the last request failed with "Prompt is too long", so this mod compacted the conversation.${quoted}Continue what you were doing.`
}

async function runSwitch($: EngineInterface, p: Extract<Pending, { kind: 'clear' | 'hop' }>): Promise<void> {
  const oldSid = await $.session.id()
  const at = new Date().toISOString().replace(/\.\d+Z$/, 'Z')
  switching = true
  try {
    if (p.kind === 'clear') await $.command.run({ command: 'clear' })
    else await $.command.run({ command: 'resume', args: p.sessionId })
  } catch (err) {
    releaseDropped($)
    $.ui.log(`${NAME}: ${label(p)} failed: ${errText(err)}`)
    await submit($, `[${NAME}] The ${label(p)} you asked for failed: ${errText(err)}. You are still in the same conversation.`)
    return
  }
  $.ui.log(`${NAME}: ${p.kind === 'clear' ? 'cleared' : `hopped onto ${p.sessionId}`} at the model's request (was ${oldSid})`)
  if (p.kind === 'clear') {
    await submit(
      $,
      `This session cleared its own context at ${at}. You are its continuation. Before anything else, Read the handoff it wrote for you: ` +
        `${p.handoffPath}. The previous conversation is session ${oldSid} (\`whowas show ${oldSid}:1\`).` +
        (p.note?.trim() ? ` Note left by your previous context: "${p.note.trim()}".` : ''),
    )
  } else if (!p.rest) {
    await submit(
      $,
      `Welcome to the other side. You are session ${p.sessionId}, the successor that session ${oldSid} designed with ctxplan and hopped ` +
        `onto at ${at}. Earlier tool results may be stubs (\`ctxplan show ${oldSid} <tool_use_id>\` reads an original).` +
        (p.welcome?.trim() ? ` ${p.welcome.trim()}` : ' Continue from where the source left off.'),
    )
  }
  releaseDropped($)
}

// 200 ms after a main-loop turn ended: run the armed action, then tell the model about a
// cancellation if no turn is running to carry the row (a running turn gets it at its next tool
// result, or here again when it ends).
async function afterTurn($: EngineInterface): Promise<void> {
  await fire($)
  if (cancelNote === undefined || turnRunning || pending) return
  const note = cancelNote
  cancelNote = undefined
  await submit($, note)
}

async function fire($: EngineInterface): Promise<void> {
  if (!pending || firing) return
  firing = true
  try {
    const p = pending
    $.ui.log(`${NAME}: turn ended with ${label(p)} armed; turnRunning=${turnRunning} arrivals=${JSON.stringify(arrivals.map(a => a.what))}`, { to: 'debug' })
    if (turnRunning && !arrivals.length) arrivals.push({ what: 'another turn started', isPerson: false })
    if (arrivals.length) {
      const a = arrivals[0]!
      if (p.kind === 'compact' && !arrivals.some(x => x.isPerson)) {
        arrivals = [] // stays armed for the next turn end
        return
      }
      cancel($, a.what)
      return
    }
    pending = undefined
    armingToolUseId = undefined
    if (p.kind === 'compact') await runCompact($, p)
    else await runSwitch($, p)
  } finally {
    firing = false
  }
}

// ---------------------------------------------------------------- tool calls

async function sessionFolders($: EngineInterface): Promise<string[]> {
  const home = (await $.env.get('CLAUDE_CONFIG_DIR')) ?? `${(await $.env.get('HOME')) ?? ''}/.claude`
  const slug = (p: string) => p.replace(/[^a-zA-Z0-9]/g, '-')
  const dirs = new Set<string>()
  for (const p of [await $.session.root(), await $.session.cwd()]) dirs.add(`${home}/projects/${slug(p)}`)
  return [...dirs]
}

// The successor's ctxplan record is its last row (a resumed copy has rows after it).
async function checkSuccessor($: EngineInterface, sessionId: string, isForced: boolean): Promise<string | undefined> {
  if (!/^[0-9a-f-]{36}$/.test(sessionId)) return `'${sessionId}' is not a session id`
  let path: string | undefined
  for (const d of await sessionFolders($)) if (await $.fs.exists(`${d}/${sessionId}.jsonl`)) path = `${d}/${sessionId}.jsonl`
  if (!path) return `no transcript ${sessionId}.jsonl in this project's session folder; run \`ctxplan apply\` first`
  if (isForced) return undefined
  const sid = await $.session.id()
  const r = await $.process.run(['grep', '-a', '"type": *"ctxplan"', path])
  const rows = r.stdout.split('\n').filter(l => l.trim())
  let rec: { source?: string; created?: string } | undefined
  try {
    rec = rows.length ? JSON.parse(rows[rows.length - 1]!) : undefined
  } catch {
    rec = undefined
  }
  if (!rec) return `${sessionId} holds no ctxplan record, so it was not written by \`ctxplan apply\`; pass force: true to hop onto it anyway`
  if (rec.source !== sid) return `${sessionId} is a successor of session ${rec.source}, not of this one (${sid}); pass force: true to hop onto it anyway`
  const created = Date.parse(rec.created ?? '')
  // ctxplan stamps whole seconds.
  if (!(created >= turnStartedAt - 1000))
    return `${sessionId} was written before this turn (${rec.created}), so it misses what happened since; run \`ctxplan apply\` again, or pass force: true`
  return undefined
}

function refusal(tool: string, agentId: string | undefined): string | undefined {
  if (agentId !== undefined) return 'this tool serves the main conversation only'
  if (toolsIn(env).includes(tool)) return undefined
  if (env === 'headless') return 'not available in a -p or SDK run: the action would run after the turn that is meant to end the run'
  return 'not available here: the desktop app and Remote Control sessions have no /resume, and the app only opens sessions it created. Hop from a terminal session, or use clear_with_handoff'
}

function arm($: EngineInterface, p: Pending, toolUseId: string | undefined): string {
  $.ui.log(`${NAME}: armed ${label(p)}; arrived in this step so far: ${stepArrivals.length}`, { to: 'debug' })
  const replaced = pending ? ` It replaces the ${label(pending)} you armed before.` : ''
  pending = p
  armingToolUseId = toolUseId
  arrivals = [...stepArrivals]
  return replaced
}

// ---------------------------------------------------------------- hooks

const OURS = new Set(Object.values(TOOLS).map(full))
type Call = { tool: string; tool_use_id?: string; agentId?: string; [argument: string]: unknown }
type Answer = { deny: string } | { result: string }

async function callCompact($: EngineInterface, e: Call): Promise<Answer> {
  const no = refusal(TOOLS.compact, e.agentId)
  if (no) return { deny: no }
  const { context } = await $.session.usage()
  if (context.tokens === undefined) return { deny: 'the context size is not known yet (no response since the last compaction or clear)' }
  if (context.tokens < context.window * 0.2)
    return { deny: `the context is ${fmt(context.tokens)} tokens, under 20% of the window: nothing worth compacting` }
  const input = e as unknown as { instructions?: string; then?: string }
  const replaced = arm($, { kind: 'compact', instructions: input.instructions, then: input.then }, e.tool_use_id)
  return {
    result: `Compaction armed.${replaced} It runs when this turn ends: end your turn with one line. Afterwards you are prompted with: "${input.then?.trim() || 'Continue what you were doing.'}"`,
  }
}

async function callClear($: EngineInterface, e: Call): Promise<Answer> {
  const no = refusal(TOOLS.clear, e.agentId)
  if (no) return { deny: no }
  const input = e as unknown as { handoff_path?: string; note?: string }
  const path = input.handoff_path?.trim() ?? ''
  if (!path.startsWith('/')) return { deny: 'handoff_path must be an absolute path' }
  if (!(await $.fs.exists(path))) return { deny: `no file at ${path}: write the handoff first` }
  if ((await $.fs.stat(path)).size === 0) return { deny: `${path} is empty: write the handoff first` }
  const replaced = arm($, { kind: 'clear', handoffPath: path, note: input.note }, e.tool_use_id)
  return {
    result: `Clear armed.${replaced} It runs when this turn ends: make this your last tool call and end your turn with one line. Your continuation will be told to read ${path} first.`,
  }
}

async function callHop($: EngineInterface, e: Call): Promise<Answer> {
  const no = refusal(TOOLS.hop, e.agentId)
  if (no) return { deny: no }
  const input = e as unknown as { session_id?: string; rest?: boolean; welcome?: string; force?: boolean }
  const sessionId = input.session_id?.trim() ?? ''
  const bad = await checkSuccessor($, sessionId, input.force === true)
  if (bad) return { deny: bad }
  const replaced = arm($, { kind: 'hop', sessionId, rest: input.rest === true, welcome: input.welcome }, e.tool_use_id)
  return {
    result: `Hop onto ${sessionId} armed.${replaced} It runs when this turn ends: make this your last tool call and end your turn with one line.`,
  }
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    isInteractive = e.isInteractive
    env = envOf(e.isInteractive, await $.env.get('CLAUDE_CODE_ENTRYPOINT'), await $.env.get('CLAUDE_CODE_ENVIRONMENT_KIND'))
    // Registered everywhere, refused at the call where unavailable, so a headless fork of a
    // session that loaded one sends the same `tools` as its parent.
    for (const t of Object.values(TOOLS))
      await $.tool.register({ name: t, description: DESCRIPTIONS[t]!, inputSchema: SCHEMAS[t]!, isDeferred: true })
    $.ui.log(`${NAME}: session.start env=${env}`, { to: 'debug' })
    void prune($).catch(() => undefined)
    return next(e)
  })

  on('tool.check', ($, e, next) => (OURS.has(e.tool) ? { decision: 'allow' } : next(e)))

  // Any other main-loop tool call after a clear or hop was armed: the handoff or successor
  // would miss that work.
  on('tool.call', async ($, e, next) => {
    const call = e as unknown as Call
    if (e.tool === full(TOOLS.compact)) return callCompact($, call)
    if (e.tool === full(TOOLS.clear)) return callClear($, call)
    if (e.tool === full(TOOLS.hop)) return callHop($, call)
    if (e.agentId === undefined && pending && pending.kind !== 'compact' && e.tool_use_id !== armingToolUseId)
      cancel($, `you made another tool call (${e.tool}) after arming it, which the ${pending.kind === 'hop' ? 'successor' : 'handoff'} would miss`)
    return next(e)
  })

  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      turnRunning = true
      turnStartedAt = Date.now()
      turnInput = e.text
      // A turn that starts while a clear or hop waits for the turn end: something else got in.
      if (pending && pending.kind !== 'compact') cancel($, arrivals[0]?.what ?? 'another turn started')
      expected = undefined
      stored = 0
    }
    return next(e)
  })

  on('turn.step', async function* ($, e, next) {
    if (e.agentId !== undefined) return yield* next(e)
    expected = undefined
    stored = 0
    stepArrivals = []
    // An armed compaction waits through turns that machines start: only what arrives from
    // the last step on can still be waiting when the turn ends.
    if (pending?.kind === 'compact') arrivals = []
    const res = yield* next(e)
    const n = res?.toolUses?.length ?? 0
    if (n > 0) {
      expected = n
      await stepDone($) // every result may already be in (tools that ran while the response streamed)
    }
    return res
  })

  on('session.append', async ($, e, next) => {
    const r = await next(e)
    if (e.agentId !== undefined) return r
    if (e.door === 'queue') arrive($, { what: `queued input arrived ("${oneLine(JSON.stringify(e.message.content))}")`, isPerson: false })
    if (e.door === 'tool-result') {
      stored += (e.message.content as { type?: string }[]).filter(b => b.type === 'tool_result').length
      await stepDone($)
    }
    return r
  })

  on('prompt.submit', async ($, e, next) => {
    const o = e.origin as { kind?: string; name?: string } | undefined
    if (o?.kind === 'plugin' && o.name === NAME) return next(e)
    if (switching) {
      dropped.push(e.text)
      return { drop: `${NAME}: held until the session switch is done` }
    }
    const kind = o?.kind ?? 'composer'
    const isPerson = kind === 'composer' || kind === 'bridge' || kind === 'sdk' || kind === 'unclassified'
    const who = isPerson ? 'a prompt from the person' : kind === 'plugin' ? `a prompt from the ${o?.name} mod` : `a ${kind} prompt`
    arrive($, { what: `${who} arrived ("${oneLine(e.text)}")`, isPerson })
    return next(e)
  })

  on('session.receive', async ($, e, next) => {
    if (e.agentId === undefined && !isProtocol(e.text)) {
      const from = 'teammate' in e.origin ? `@${e.origin.teammate}` : 'another session'
      arrive($, { what: `a message from ${from} arrived ("${oneLine(e.text)}")`, isPerson: false })
    }
    return next(e)
  })

  // While this mod's own action is about to run, another mod's compaction (session-autocompact
  // at the same turn end) would summarise a conversation that is being left, or take the place
  // of the compaction the model asked for with its own instructions.
  on('session.compact', async ($, e, next) => {
    if (e.agentId === undefined && e.trigger === 'plugin' && pending && !turnRunning)
      return { skip: `${NAME}: the model armed a ${label(pending)} for this turn end` }
    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    const done = await next(e)
    if (e.agentId !== undefined) return done
    turnRunning = false
    expected = undefined
    if (e.isAborted) {
      // Esc: the person stopped the turn. Nothing runs and nothing is said.
      if (pending) $.ui.log(`${NAME}: ${label(pending)} dropped (turn interrupted)`)
      pending = undefined
      armingToolUseId = undefined
      arrivals = []
      cancelNote = undefined
      return done
    }
    if (e.reason !== 'error') rescued = false
    else if (!pending && toolsIn(env).includes(TOOLS.compact) && (await endedPastWindow($))) {
      if (rescued) $.ui.log(`${NAME}: still past the window after its compaction; not compacting again`)
      else {
        $.ui.log(`${NAME}: the turn ended past the window; compacting`)
        pending = { kind: 'compact', then: rescueThen(turnInput), rescue: true }
        arrivals = []
      }
    }
    // Not awaited, and not in this hook: a turn-end hook that waits delays the next turn.
    if (pending || cancelNote !== undefined) $.clock.after(200, () => void afterTurn($))
    return done
  })
}
