import { expect, test } from 'claude-code/testing'

import { DESCRIPTIONS, TOOLS, decide, envOf, marginFor, noticeText, thresholdsFor, toolsIn } from './register'

const M = 1_000_000

test('thresholds: four absolute numbers on a 1M window, 70% and 90% on a smaller one', () => {
  expect(thresholdsFor(M)).toEqual([300_000, 500_000, 700_000, 900_000])
  expect(thresholdsFor(200_000)).toEqual([140_000, 180_000])
  expect(marginFor(M)).toBe(50_000)
  expect(marginFor(200_000)).toBe(20_000)
})

test('decide: a session walks from 250k to 950k and is told once per threshold', () => {
  let announced = 0
  const fired: number[] = []
  for (const tokens of [250_000, 299_999, 300_000, 310_000, 480_000, 505_000, 690_000, 720_000, 940_000, 950_000]) {
    const d = decide(tokens, M, announced)
    announced = d.announced
    if (d.fire !== undefined) fired.push(d.fire)
  }
  expect(fired).toEqual([300_000, 500_000, 700_000, 900_000])
})

test('decide: one step that crosses several thresholds names the highest', () => {
  expect(decide(720_000, M, 0)).toEqual({ announced: 700_000, fire: 700_000 })
})

test('decide: hovering at a threshold does not repeat it; falling clearly below re-arms it', () => {
  expect(decide(480_000, M, 500_000)).toEqual({ announced: 500_000 })
  expect(decide(505_000, M, 500_000)).toEqual({ announced: 500_000 })
  const low = decide(440_000, M, 500_000)
  expect(low).toEqual({ announced: 300_000 })
  expect(decide(500_000, M, low.announced)).toEqual({ announced: 500_000, fire: 500_000 })
})

test('decide: after a compaction to 60k every threshold is armed again', () => {
  const d = decide(60_000, M, 700_000)
  expect(d).toEqual({ announced: 0 })
  expect(decide(300_000, M, d.announced).fire).toBe(300_000)
})

test('decide: a session the store does not know, resumed at 600k, gets one notice', () => {
  expect(decide(600_000, M, 0)).toEqual({ announced: 500_000, fire: 500_000 })
})

test('decide: small window', () => {
  expect(decide(139_000, 200_000, 0)).toEqual({ announced: 0 })
  expect(decide(141_000, 200_000, 0)).toEqual({ announced: 140_000, fire: 140_000 })
  expect(decide(185_000, 200_000, 140_000)).toEqual({ announced: 180_000, fire: 180_000 })
})

test('environment: terminal, desktop app, Remote Control, headless', () => {
  expect(envOf(true, 'cli', undefined)).toBe('terminal')
  expect(envOf(false, 'claude-desktop', undefined)).toBe('desktop')
  expect(envOf(false, 'cli', 'bridge')).toBe('bridge')
  expect(envOf(false, 'sdk-cli', 'bridge')).toBe('bridge')
  expect(envOf(false, 'sdk-cli', undefined)).toBe('headless')
  expect(toolsIn('terminal')).toEqual(['compact', 'clear_with_handoff', 'hop'])
  expect(toolsIn('desktop')).toEqual(['compact', 'clear_with_handoff'])
  expect(toolsIn('bridge')).toEqual(['compact', 'clear_with_handoff'])
  expect(toolsIn('headless')).toEqual([])
})

test('notice text: names the real tool names, and only the tools the session has', () => {
  const t = noticeText(512_000, 500_000, M, toolsIn('terminal'))
  expect(t).toContain('about 512,000 tokens (it passed 500,000) of a 1,000,000 window')
  expect(t).toContain('`mcp__context-info__hop`')
  expect(t).toContain('No need to mention it to the person.')
  expect(noticeText(512_000, 500_000, M, toolsIn('desktop'))).not.toContain('__hop')
  expect(noticeText(512_000, 500_000, M, toolsIn('headless'))).not.toContain('ToolSearch')
})

test('every tool has a description', () => {
  for (const t of Object.values(TOOLS)) expect(DESCRIPTIONS[t]!.length).toBeGreaterThan(100)
})
