import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Held } from '../types'

// The engine holds a team message that reaches a busy session until the turn ends, then
// starts a new turn with it. This mod takes such a message at `session.receive` and
// appends it as a user row right after the last tool result of the running step, so the
// model reads it in its next request; a message still held when the turn ends goes out
// as a turn of its own. Each message is shown once: the engine never sees the ones taken.
//
// Everything the model reads from this mod is a transcript row, written where the live
// request reads it, so a resume or a `--fork-session` fork rebuilds the same request and
// reads the parent's prompt cache. The append has to happen while the last tool result
// row is being stored: a row appended later in the step (at `turn.step`) is written to
// the transcript at once but reaches the live loop only after the next tool batch, so
// the live request and the transcript disagree.

const NAME = 'midturn-team-messages'
const held = atom({ plugin: 'midturn-team-messages', key: 'held' } as const, [])
const isRunning = atom({ plugin: 'midturn-team-messages', key: 'isRunning' } as const, false)

const BLOCK = /<teammate-message\s+teammate_id="([^"]+)"[^>]*>\n?[\s\S]*?\n?<\/teammate-message>\n?/g
// hooks/midturn_messages.py (PostToolUse) injects the same messages as additional context.
const HOOK_LEAD = /(?:A team message|\d+ team messages) arrived while you were working, delivered now instead of when your turn ends\.[^\n]*\n?/
const HOOK_STUB = `(team messages reach you through the ${NAME} mod instead)`

export function isProtocol(text: string): boolean {
  const t = text.trim()
  if (!t.startsWith('{')) return false
  try {
    const o = JSON.parse(t)
    return typeof o === 'object' && o !== null && typeof o.type === 'string'
  } catch {
    return false
  }
}

export const block = (h: Held) => `<teammate-message teammate_id="${h.from}">\n${h.text}\n</teammate-message>`

// The engine renders that context as "PostToolUse:<tool> hook additional context: <text>";
// the text is replaced, the header kept.
export function stripHookCopy(text: string): string | undefined {
  if (!HOOK_LEAD.test(text)) return undefined
  return text.replace(BLOCK, '').replace(HOOK_LEAD, HOOK_STUB)
}

type Block = { type?: string; text?: string; content?: unknown }

// Tool results of the main loop's running step: how many its response asked for (known
// once the response is complete) and how many have been stored. Process memory only: a
// reload mid-step leaves the held messages for the turn's end.
let expected: number | undefined
let stored = 0
// Interactive sessions only: the `-p` / stream-json hosts (desktop app, SDK) deliver team
// messages through another queue, and this mod was only tested in the terminal.
let active = false

// The appended row is not drawn (the person does not see it as typed), so each message
// gets one dim transcript line, the way the engine shows "Message from @name".
const preview = (h: Held) => {
  const t = h.text.replace(/\s+/g, ' ').trim()
  return `Message from @${h.from}, delivered mid-turn: ${t.length > 200 ? `${t.slice(0, 200)}…` : t}`
}

async function flush($: EngineInterface): Promise<void> {
  const list = await read($, held)
  if (!list.length) return
  await update($, held, () => [])
  const r = await $.session.append({
    message: { type: 'user', content: [{ type: 'text', text: list.map(block).join('\n') }] },
  })
  if (r.deny !== undefined) {
    await update($, held, rest => [...list, ...rest])
    $.ui.log(`${NAME}: append refused (${r.deny}); ${list.length} team message(s) wait for the turn's end`)
    return
  }
  for (const h of list) $.ui.log(preview(h))
}

async function stepDone($: EngineInterface): Promise<void> {
  if (expected === undefined || stored < expected) return
  expected = undefined
  await flush($)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    active = e.isInteractive
    return next(e)
  })

  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      await update($, isRunning, () => true)
      expected = undefined
      stored = 0
    }
    return next(e)
  })

  on('session.receive', async ($, e, next) => {
    if (!active || e.agentId !== undefined || !('teammate' in e.origin) || isProtocol(e.text)) return next(e)
    if (!(await read($, isRunning))) return next(e)
    const h: Held = { from: e.origin.teammate, text: e.text }
    await update($, held, list => [...list, h])
    $.ui.log(`${NAME}: held a message from ${h.from} for the running turn`, { to: 'debug' })
    return { consumed: `${NAME}: delivered into the running turn` }
  })

  on('turn.step', async function* ($, e, next) {
    if (e.agentId !== undefined) return yield* next(e)
    expected = undefined
    stored = 0
    const res = yield* next(e)
    const n = res?.toolUses?.length ?? 0
    if (n > 0) {
      expected = n
      await stepDone($) // every result may already be in (tools that ran while the response streamed)
    }
    return res
  })

  on('session.append', async ($, e, next) => {
    if (!active || e.agentId !== undefined || e.door === 'note') return next(e)
    let row = e
    if (e.door === 'hook-context') {
      let changed = false
      const content = (e.message.content as Block[]).map(b => {
        const s = b.type === 'text' && typeof b.text === 'string' ? stripHookCopy(b.text) : undefined
        if (s === undefined) return b
        changed = true
        return { ...b, text: s }
      })
      if (changed) row = { ...e, message: { ...e.message, content: content as typeof e.message.content } }
    }
    const r = await next(row)
    if (e.door === 'tool-result') {
      stored += (e.message.content as Block[]).filter(b => b.type === 'tool_result').length
      await stepDone($)
    }
    return r
  })

  on('turn.complete', async ($, e, next) => {
    const done = await next(e)
    if (e.agentId !== undefined) return done
    await update($, isRunning, () => false)
    expected = undefined
    const list = await read($, held)
    if (list.length) {
      await update($, held, () => [])
      $.ui.log(`${NAME}: turn ended with ${list.length} held message(s); submitting them as a turn`, { to: 'debug' })
      // Not awaited: `$.prompt.submit` resolves when the new turn starts, after this hook.
      void $.prompt.submit({ text: list.map(block).join('\n'), asUser: true }).catch(async err => {
        await update($, held, rest => [...list, ...rest])
        $.ui.toast(`${NAME}: could not deliver ${list.length} team message(s): ${String(err)}`)
      })
    }
    return done
  })
}
