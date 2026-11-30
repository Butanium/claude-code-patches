export type Held = { from: string; text: string }

declare module 'claude-code' {
  interface PluginState {
    'midturn-team-messages': {
      held: Held[]
      isRunning: boolean
    }
  }
}
