import { afterEach, describe, expect, it, vi } from 'vitest'
import { loadDemoMode } from './demo'

afterEach(() => {
  delete window.__PATCHLOOP_DEMO_MODE__
})

describe('只读演示状态', () => {
  it('reads demo_mode from the health response', async () => {
    const fetch = vi.fn(async () => Response.json({ status: 'ok', demo_mode: true }))
    await expect(loadDemoMode(fetch)).resolves.toBe(true)
    expect(fetch).toHaveBeenCalledWith('/api/health', { cache: 'no-store' })
  })

  it('stays unset when the health response is not a demo flag', async () => {
    await expect(loadDemoMode(async () => Response.json({ status: 'ok' }))).resolves.toBeNull()
    await expect(loadDemoMode(async () => new Response('no', { status: 503 }))).resolves.toBeNull()
    await expect(
      loadDemoMode(async () => {
        throw new TypeError('offline')
      }),
    ).resolves.toBeNull()
  })
})
