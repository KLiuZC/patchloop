import { createContext, useContext } from 'react'

export const DemoModeContext = createContext(false)

export function useDemoMode() {
  return useContext(DemoModeContext)
}

export function readDemoOverride() {
  if (typeof window === 'undefined') return null
  if (window.__PATCHLOOP_DEMO_MODE__ === true) return true
  if (window.__PATCHLOOP_DEMO_MODE__ === false) return false
  return null
}

export async function loadDemoMode(fetchImpl = globalThis.fetch) {
  try {
    const response = await fetchImpl('/api/health', { cache: 'no-store' })
    if (!response.ok) return null
    const data = await response.json()
    return typeof data?.demo_mode === 'boolean' ? data.demo_mode : null
  } catch {
    return null
  }
}
