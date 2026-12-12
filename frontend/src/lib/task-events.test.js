import { afterEach, describe, expect, it, vi } from 'vitest'
import { mergeTaskEvents, parseEventArtifact, subscribeTaskEvents } from './task-events'

const encoder = new TextEncoder()
const event = (id, type = 'model_response') => ({ id, type })

class FakeEventSource extends EventTarget {
  static CLOSED = 2
  static instances = []

  constructor(url) {
    super()
    this.url = url
    this.readyState = 0
    FakeEventSource.instances.push(this)
  }

  close = vi.fn()

  open() {
    this.readyState = 1
    this.onopen()
  }

  message(id, data) {
    this.onmessage({ data, lastEventId: String(id) })
  }

  disconnect() {
    this.readyState = 0
    this.onerror()
  }
}

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  FakeEventSource.instances = []
})

describe('execution event reduction', () => {
  it('merges out-of-order batches without replacing an existing event or adding duplicates', () => {
    const first = [event(10), event(30)]
    const merged = mergeTaskEvents(first, [
      event(40),
      event(30, 'command_start'),
      event(20),
      event(20),
      event(5),
    ])
    expect(merged.map(({ id }) => id)).toEqual([5, 10, 20, 30, 40])
    expect(merged[3]).toBe(first[1])
    expect(mergeTaskEvents(merged, [event(20), event(5)])).toBe(merged)
  })

  it('uses actual UTF-8 offsets and skips malformed, invalid UTF-8 and unfinished lines', () => {
    const first = encoder.encode('{"type":"model_response","content":"你好"}\n')
    const badUtf8 = Uint8Array.from([0xfc, 0x0a])
    const badJson = encoder.encode('broken\n')
    const last = encoder.encode('{"type":"command_start"}\r\n')
    const tail = encoder.encode('{"type":"command_end"}')
    const artifact = Uint8Array.from([...first, ...badUtf8, ...badJson, ...last, ...tail])
    expect(parseEventArtifact(artifact.buffer)).toEqual([
      { id: first.length, type: 'model_response', content: '你好' },
      { id: artifact.length - tail.length, type: 'command_start' },
    ])
  })

  it('reduces 10,000 events with reverse-ordered batches and repeated delivery within one second', () => {
    const started = performance.now()
    let events = []
    for (let offset = 0; offset < 10000; offset += 100) {
      const batch = Array.from({ length: 100 }, (_, index) => event(offset + index + 1)).reverse()
      events = mergeTaskEvents(events, batch.concat(batch.slice(0, 10)))
    }
    expect(performance.now() - started).toBeLessThan(1000)
    expect(events).toHaveLength(10000)
    expect(events.every(({ id }, index) => id === index + 1)).toBe(true)
  })
})

describe('execution event subscription', () => {
  it('leaves the same connection alive for native resume and flushes before terminal close', () => {
    vi.stubGlobal('EventSource', FakeEventSource)
    const onBatch = vi.fn()
    const onMode = vi.fn()
    const stop = subscribeTaskEvents('task/id', { onBatch, onMode })
    const source = FakeEventSource.instances[0]
    expect(source.url).toBe('/api/tasks/task%2Fid/events')
    source.open()
    source.message(14, '{"type":"command_start"}')
    source.disconnect()
    expect(source.close).not.toHaveBeenCalled()
    expect(FakeEventSource.instances).toHaveLength(1)
    expect(onMode).toHaveBeenLastCalledWith('reconnecting')
    source.open()
    source.message(10, 'broken')
    source.message(42, '{"type":"command_end"}')
    source.dispatchEvent(new Event('terminal'))
    expect(onBatch.mock.calls.flat(2)).toEqual([
      event(14, 'command_start'),
      event(42, 'command_end'),
    ])
    expect(onMode).toHaveBeenLastCalledWith('terminal')
    expect(source.close).toHaveBeenCalledTimes(1)
    stop()
    expect(source.close).toHaveBeenCalledTimes(1)
  })

  it('falls back after unsuccessful retries and closes the browser connection', () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', FakeEventSource)
    const onMode = vi.fn()
    subscribeTaskEvents('task', { onBatch: vi.fn(), onMode })
    const source = FakeEventSource.instances[0]
    source.disconnect()
    vi.advanceTimersByTime(9999)
    expect(onMode).toHaveBeenLastCalledWith('reconnecting')
    vi.advanceTimersByTime(1)
    expect(onMode).toHaveBeenLastCalledWith('polling')
    expect(source.close).toHaveBeenCalledTimes(1)
  })
})
