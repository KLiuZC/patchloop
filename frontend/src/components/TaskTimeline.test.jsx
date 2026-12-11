import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import TaskLogs from './TaskLogs'
import TaskTimeline from './TaskTimeline'

const task = {
  task_id: 'task',
  artifacts_dir: '/artifacts',
  status: 'running',
  execution: {},
}
const patch = '--- a/main.py\n+++ b/main.py\n@@ -1 +1 @@\n-old\n+new\n'

function viewportHeight(element) {
  return element.classList.contains('timeline-scroll') ? 320 : 0
}

function listHeight(element) {
  return parseFloat(element.firstElementChild?.style.height) || 0
}

const originalScrollTo = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollTo')

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function () {
    return this.classList.contains('timeline-row') ? 64 : viewportHeight(this)
  })
  vi.spyOn(Element.prototype, 'clientHeight', 'get').mockImplementation(function () {
    return viewportHeight(this)
  })
  vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockImplementation(function () {
    return listHeight(this)
  })
  Object.defineProperty(HTMLElement.prototype, 'scrollTo', {
    configurable: true,
    value({ top }) {
      const offset = Math.max(0, Math.min(top, listHeight(this) - viewportHeight(this)))
      if (this.scrollTop === offset) return
      this.scrollTop = offset
      queueMicrotask(() => this.dispatchEvent(new Event('scroll')))
    },
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  if (originalScrollTo) Object.defineProperty(HTMLElement.prototype, 'scrollTo', originalScrollTo)
  else delete HTMLElement.prototype.scrollTo
})

describe('virtual execution timeline', () => {
  it('virtualizes 10,000 events, pauses on upward scroll, follows new events and jumps to an error', async () => {
    const events = Array.from({ length: 10000 }, (_, index) => ({
      id: index + 1,
      type: 'model_response',
      content: `事件 ${index + 1}`,
      error: index === 4000 ? '模拟报错' : '',
    }))
    const { rerender } = render(<TaskTimeline task={task} events={events} mode="live" query={{}} />)
    const list = screen.getByRole('region', { name: '执行事件列表' })
    expect(await within(list).findByText('事件 10000')).toBeVisible()
    expect(list.querySelectorAll('article').length).toBeLessThan(40)

    fireEvent.wheel(list, { deltaY: -240 })
    const bottom = screen.getByRole('button', { name: '回到底部' })
    const offset = list.scrollTop
    const more = [...events, { id: 10001, type: 'model_response', content: '刚完成的事件' }]
    rerender(<TaskTimeline task={task} events={more} mode="live" query={{}} />)
    expect(list.scrollTop).toBe(offset)
    fireEvent.click(bottom)
    expect(await within(list).findByText('刚完成的事件')).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: '跳到报错' }))
    expect(await within(list).findByText('模拟报错')).toBeVisible()
    expect(list.querySelectorAll('article').length).toBeLessThan(40)
  })

  it('scrubs and plays recorded events with per-round snapshots and historical usage', async () => {
    const events = [
      { id: 1, type: 'model_response', usage: { prompt_tokens: 750, completion_tokens: 50 } },
      { id: 2, type: 'patch_snapshot', turn: 1, patch },
      { id: 3, type: 'model_response', usage: { prompt_tokens: 1200, completion_tokens: 140 } },
      { id: 4, type: 'patch_snapshot', turn: 2, patch: patch.replace('new', 'newest') },
    ]
    render(<TaskTimeline task={task} events={events} mode="terminal" query={{}} />)
    const slider = screen.getByRole('slider', { name: '回放进度' })
    const select = screen.getByRole('combobox', { name: '补丁轮次' })
    expect(slider).toHaveValue('4')
    expect(screen.getByText('1,340')).toBeVisible()
    fireEvent.change(select, { target: { value: '4' } })
    expect(screen.getByText('+newest')).toBeVisible()

    fireEvent.change(slider, { target: { value: '2' } })
    expect(screen.getByText('800')).toBeVisible()
    expect(screen.queryByText('+newest')).not.toBeInTheDocument()
    expect(within(select).queryByRole('option', { name: '第 2 轮' })).not.toBeInTheDocument()
    fireEvent.change(select, { target: { value: '2' } })
    expect(screen.getByText('+new')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '播放回放' }))
    await waitFor(() => expect(slider).toHaveValue('3'))
    fireEvent.click(screen.getByRole('button', { name: '暂停回放' }))
    expect(slider).toHaveValue('3')
  })

  it('shows policy, provider reasoning and ANSI output as text', async () => {
    const events = [
      { id: 1, type: 'model_response', content: '检查结束', reasoning_content: '推理说明' },
      {
        id: 2,
        type: 'command_policy',
        classification: 'block',
        would_block: true,
        mode: 'audit',
        action: 'execute',
      },
      { id: 3, type: 'command_end', command: 'echo test', output: '\u001b[31m<img />\u001b[0m' },
    ]
    render(<TaskTimeline task={task} events={events} mode="live" query={{}} />)
    expect(await screen.findByText('检查结束')).toBeVisible()
    fireEvent.click(screen.getByText('模型推理'))
    expect(screen.getByText('推理说明')).toBeVisible()
    expect(screen.getByText('block')).toBeVisible()
    expect(screen.getByText('仅审计 · 已执行')).toBeVisible()
    fireEvent.click(screen.getByText('命令输出'))
    expect(screen.getByText('<img />')).toBeVisible()
    expect(screen.getByText('<img />').style.color).toMatch(/^rgb\(/)
    expect(document.querySelector('img')).toBeNull()
  })
})

function mountLogs(fetch) {
  let source
  class FakeEventSource extends EventTarget {
    constructor() {
      super()
      source = this
    }
    close = vi.fn()
  }
  vi.stubGlobal('EventSource', FakeEventSource)
  vi.stubGlobal('fetch', fetch)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <TaskLogs task={task} />
    </QueryClientProvider>,
  )
  return source
}

it('falls back to polling the artifact with the same event IDs after a stream error', async () => {
  const model = '{"type":"model_response","content":"实时模型回复"}\n'
  let artifact = model + '{"type":"command_start","command":"poll command"}\n'
  const fetch = vi.fn(async () => new Response(artifact))
  const source = mountLogs(fetch)
  act(() => {
    source.onopen()
    source.onmessage({
      data: model.trim(),
      lastEventId: String(new TextEncoder().encode(model).length),
    })
    source.dispatchEvent(new Event('stream-error'))
  })
  expect(source.close).toHaveBeenCalled()
  expect(await screen.findByText('poll command')).toBeVisible()
  expect(screen.getByText('轮询更新')).toBeVisible()
  expect(screen.getByText('2 条事件')).toBeVisible()
  expect(screen.getAllByText('实时模型回复')).toHaveLength(1)
  expect(fetch).toHaveBeenCalledWith(
    '/api/tasks/task/artifacts/events.jsonl',
    expect.objectContaining({ method: 'GET', cache: 'no-store' }),
  )
  artifact += '{"type":"command_end","command":"next poll"}\n'
  expect(await screen.findByText('next poll', {}, { timeout: 4000 })).toBeVisible()
  expect(screen.getByText('3 条事件')).toBeVisible()
})

it('polls legacy trajectory while a live stream has only old phase records', async () => {
  const legacy = '{"type":"turn","turn":1,"assistant":{"content":"旧运行第一轮"}}\n'
  const fetch = vi.fn(async () => new Response(legacy))
  const source = mountLogs(fetch)

  act(() => {
    source.onopen()
    source.onmessage({ data: '{"type":"run_started"}', lastEventId: '30' })
  })
  expect(await screen.findByText('旧运行第一轮')).toBeVisible()
  expect(fetch).toHaveBeenCalledWith(
    '/api/tasks/task/artifacts/trajectory.jsonl',
    expect.objectContaining({ method: 'GET', cache: 'no-store' }),
  )
  expect(source.close).not.toHaveBeenCalled()

  act(() => {
    source.onmessage({
      data: '{"type":"model_response","content":"结构化模型回复"}',
      lastEventId: '80',
    })
  })
  expect(await screen.findByText('结构化模型回复')).toBeVisible()
  expect(screen.queryByText('旧运行第一轮')).not.toBeInTheDocument()
})

it('skips legacy polling when the live stream declares timeline support', async () => {
  const fetch = vi.fn()
  const source = mountLogs(fetch)
  act(() => {
    source.onopen()
    source.onmessage({ data: '{"type":"run_started","timeline_version":1}', lastEventId: '45' })
  })
  expect(await screen.findByText('任务开始')).toBeVisible()
  expect(fetch).not.toHaveBeenCalled()
})
