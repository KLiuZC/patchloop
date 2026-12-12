import { taskEventsUrl } from './api'

const decoder = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })
const detailedTypes = new Set([
  'model_response',
  'model_summary',
  'command_start',
  'command_end',
  'command_policy',
  'patch_snapshot',
])

function parseRecord(text, id) {
  try {
    const record = JSON.parse(text)
    if (typeof record?.type === 'string' && record.type) return { ...record, id }
  } catch {
    // A malformed record must not hide subsequent events.
  }
  return null
}

export function parseEventArtifact(buffer) {
  const bytes = new Uint8Array(buffer)
  const events = []
  for (let start = 0, end = bytes.indexOf(10); end !== -1; end = bytes.indexOf(10, start)) {
    try {
      const event = parseRecord(decoder.decode(bytes.subarray(start, end)), end + 1)
      if (event) events.push(event)
    } catch {
      // Preserve the byte offsets even when a line contains invalid UTF-8.
    }
    start = end + 1
  }
  return events
}

function readMessage(message) {
  if (!/^[1-9][0-9]*$/.test(message.lastEventId)) return null
  const id = Number(message.lastEventId)
  return Number.isSafeInteger(id) ? parseRecord(message.data, id) : null
}

export function mergeTaskEvents(events, batch) {
  if (!batch.length) return events
  const incoming = batch.slice().sort((a, b) => a.id - b.id)
  const merged = []
  let previous = 0
  let added = false
  for (const event of incoming) {
    while (previous < events.length && events[previous].id <= event.id) {
      merged.push(events[previous++])
    }
    if (merged.at(-1)?.id === event.id) continue
    merged.push(event)
    added = true
  }
  if (!added) return events
  for (; previous < events.length; previous++) merged.push(events[previous])
  return merged
}

export function isExecutionDetail(event) {
  return (
    detailedTypes.has(event.type) ||
    (event.type === 'run_started' &&
      Number.isInteger(event.timeline_version) &&
      event.timeline_version >= 1)
  )
}

function isError(event) {
  return (
    Boolean(event.error) ||
    event.timed_out === true ||
    event.blocked === true ||
    event.action === 'block' ||
    (event.type === 'command_end' &&
      typeof event.exit_code === 'number' &&
      event.exit_code !== 0) ||
    event.type.endsWith('_error') ||
    (event.type === 'validation_finished' && event.status === 'failed')
  )
}

export function indexTaskEvents(events) {
  const index = { usage: [], patches: [], errors: [] }
  for (const [position, event] of events.entries()) {
    if (event.usage && typeof event.usage === 'object') {
      index.usage.push({ position, value: event.usage })
    }
    if (event.type === 'patch_snapshot' && Number.isSafeInteger(event.turn)) {
      index.patches.push({ position, value: event })
    }
    if (isError(event)) index.errors.push({ position })
  }
  return index
}

export function visibleEventCount(index, count) {
  let low = 0
  let high = index.length
  while (low < high) {
    const middle = Math.floor((low + high) / 2)
    if (index[middle].position < count) low = middle + 1
    else high = middle
  }
  return low
}

const reconnectDeadline = 10000

export function subscribeTaskEvents(taskId, { onBatch, onMode }) {
  let source
  let frame
  let deadline
  let closed = false
  let batch = []

  function flush() {
    if (frame != null) cancelAnimationFrame(frame)
    frame = undefined
    if (!batch.length) return
    const received = batch
    batch = []
    onBatch(received)
  }

  function close() {
    if (closed) return
    closed = true
    clearTimeout(deadline)
    if (frame != null) cancelAnimationFrame(frame)
    source?.close()
  }

  function finish(mode) {
    if (closed) return
    flush()
    close()
    onMode(mode)
  }

  function expectConnection() {
    deadline ??= setTimeout(() => finish('polling'), reconnectDeadline)
  }

  try {
    source = new EventSource(taskEventsUrl(taskId))
  } catch {
    // Defer the notification until the subscription has returned its cleanup.
    queueMicrotask(() => finish('polling'))
    return close
  }
  expectConnection()
  source.onopen = () => {
    if (closed) return
    clearTimeout(deadline)
    deadline = undefined
    onMode('live')
  }
  source.onmessage = (message) => {
    if (closed) return
    const event = readMessage(message)
    if (!event) return
    batch.push(event)
    frame ??= requestAnimationFrame(flush)
  }
  source.onerror = () => {
    if (closed) return
    if (source.readyState === EventSource.CLOSED) finish('polling')
    else {
      // Keep this EventSource alive so the browser supplies Last-Event-ID on retries.
      onMode('reconnecting')
      expectConnection()
    }
  }
  source.addEventListener('terminal', () => finish('terminal'))
  source.addEventListener('stream-error', () => finish('polling'))
  return close
}
