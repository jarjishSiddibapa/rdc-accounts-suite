/** The tools a person opened last, kept in this browser only. */
const key = (email: string) => `accounts-suite-recent-tools:${email}`

export function recentTools(email: string): string[] {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(key(email)) ?? '[]')
    return Array.isArray(saved) ? saved.filter((path): path is string => typeof path === 'string') : []
  } catch {
    return []
  }
}

export function rememberTool(email: string, path: string) {
  try {
    const next = [path, ...recentTools(email).filter((other) => other !== path)].slice(0, 4)
    window.localStorage.setItem(key(email), JSON.stringify(next))
  } catch {
    // Storage can be switched off; the list is only a shortcut.
  }
}
