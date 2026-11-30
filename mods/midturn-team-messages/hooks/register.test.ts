import { expect, test } from 'claude-code/testing'
import type { On } from 'claude-code'

import { block, isProtocol, stripHookCopy } from './register'

// The engine beneath the plugin: records the rows the plugin appends and the prompts it
// submits, and answers each model step with `world.toolUses` tool calls.
function mockWorld(on: On) {
  const world = { appended: [] as string[], prompts: [] as { text: string; asUser?: true }[], toolUses: 0 }
  on('session.append', (_$, e, next) => {
    if (e.door === 'note') world.appended.push(JSON.stringify(e.message.content))
    return next(e)
  })
  on('prompt.submit', (_$, e) => {
    world.prompts.push({ text: e.text, ...(e.origin.kind === 'plugin' && e.origin.asUser ? { asUser: true } : {}) })
    return { text: e.text }
  })
  on('session.receive', (_$, e) => ({ text: e.text }))
  on('session.start', (_$, e) => ({ cwd: e.cwd }))
  on('turn.start', (_$, e) => ({ turnId: e.turnId }))
  on('turn.complete', (_$, e) => ({ text: e.answer }))
  on('turn.step', async function* (_$: unknown, e: { turnId: string; index: number }) {
    return {
      turnId: e.turnId, index: e.index, answer: '', stopReason: world.toolUses ? 'tool_use' : 'end_turn', usage: null,
      toolUses: Array.from({ length: world.toolUses }, () => ({ name: 'Bash', input: {} })),
    }
  } as never)
  on('ui.toast', () => ({ value: undefined }) as never)
  on('ui.log', () => ({ value: undefined }) as never)
  return world
}

const START = { cwd: '/x', surface: 'terminal', isInteractive: true } as const
const TURN_START = { text: 'go', turnId: 't1' }
const TURN_END = { answer: 'ok', durationMs: 1, isAborted: false, turnId: 't1', reason: 'answer' } as const
const MATE = { kind: 'peer', teammate: 'mate', isVerified: false } as const
const receive = (text: string) => ({ origin: MATE, text }) as never
const step = (index: number) => ({ turnId: 't1', index, model: 'm', messageCount: 3 }) as never
const toolResult = (id: string) => ({
  door: 'tool-result', uuid: `u-${id}`, origin: { kind: 'tool', tool: 'Bash' },
  message: { type: 'user', role: 'user', content: [{ type: 'tool_result', tool_use_id: id, content: 'done' }] },
}) as never

async function runStep($: any, index: number) {
  for await (const _ of $.turn.step(step(index))) { /* drain the stream */ }
}

test('pure helpers', () => {
  expect(isProtocol('{"type":"idle_notification","from":"mate"}')).toBe(true)
  expect(isProtocol('{ not json')).toBe(false)
  expect(isProtocol('plain words')).toBe(false)
  expect(block({ from: 'mate', text: 'hi' })).toBe('<teammate-message teammate_id="mate">\nhi\n</teammate-message>')
  const hook = 'PostToolUse:Bash hook additional context: A team message arrived while you were working, delivered now '
    + 'instead of when your turn ends. If the harness shows it again later, that is the same message; don\'t act on it '
    + 'twice.\n<teammate-message teammate_id="mate" summary="s">\nhello\n</teammate-message>'
  const s = stripHookCopy(hook)
  expect(s).toContain('PostToolUse:Bash hook additional context: (team messages reach you through')
  expect(s).not.toContain('hello')
  expect(stripHookCopy('PostToolUse:Bash hook additional context: Background task b1 launched.')).toBeUndefined()
})

test('idle: the engine delivers', async ($, on) => {
  const world = mockWorld(on)
  await $.session.start(START)
  const r = await $.session.receive(receive('hello'))
  expect(r).toEqual({ text: 'hello' })
  expect(world.appended).toEqual([])
})

test('mid-turn: appended once, after the last tool result of the step', async ($, on) => {
  const world = mockWorld(on)
  await $.session.start(START)
  world.toolUses = 2
  await $.turn.start(TURN_START)
  const r = await $.session.receive(receive('stop, plan changed'))
  expect(r.consumed).toBeDefined()
  await runStep($, 0)
  await $.session.append(toolResult('a'))
  expect(world.appended).toEqual([])
  await $.session.append(toolResult('b'))
  expect(world.appended).toHaveLength(1)
  expect(world.appended[0]).toContain('stop, plan changed')
  world.toolUses = 0
  await runStep($, 1)
  await $.turn.complete(TURN_END)
  expect(world.prompts).toEqual([])
  expect(world.appended).toHaveLength(1)
})

test('a message held when the turn ends goes out as one turn', async ($, on) => {
  const world = mockWorld(on)
  await $.session.start(START)
  await $.turn.start(TURN_START)
  await runStep($, 0)
  await $.session.receive(receive('one'))
  await $.session.receive(receive('two'))
  await $.turn.complete(TURN_END)
  expect(world.appended).toEqual([])
  expect(world.prompts).toHaveLength(1)
  expect(world.prompts[0]?.asUser).toBe(true)
  expect(world.prompts[0]?.text).toContain('one')
  expect(world.prompts[0]?.text).toContain('two')
})

test('protocol frames and subagent deliveries pass through', async ($, on) => {
  mockWorld(on)
  await $.session.start(START)
  await $.turn.start(TURN_START)
  expect(await $.session.receive(receive('{"type":"idle_notification"}'))).toEqual({ text: '{"type":"idle_notification"}' })
  expect(await $.session.receive({ origin: MATE, text: 'x', agentId: 'a1' } as never)).toEqual({ text: 'x' })
})

test('a non-interactive session is left to the engine', async ($, on) => {
  const world = mockWorld(on)
  await $.session.start({ ...START, isInteractive: false })
  await $.turn.start(TURN_START)
  expect(await $.session.receive(receive('hello'))).toEqual({ text: 'hello' })
  await $.turn.complete(TURN_END)
  expect(world.prompts).toEqual([])
})
