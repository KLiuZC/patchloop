import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { MotionConfig } from 'motion/react'
import App from '../App'
import ReviewPanel from '../components/ReviewPanel'
import { DemoModeContext } from '../lib/demo'
import { createQueryClient } from '../lib/query-client'
import { jsonResponse, taskRecord } from './fixtures'

vi.mock('../components/DeliveryPanel', () => ({ default: () => null }))
vi.mock('../lib/reviews', async (importOriginal) => ({
  ...(await importOriginal()),
  getReview: vi.fn(async () => ({
    task_id: '72806f28-8d03-4ce6-93fc-dff92e13fce4',
    status: 'pending',
    revision: 0,
    evidence: {
      base_sha: 'a'.repeat(40),
      patch_sha256: 'b'.repeat(64),
      validation_sha256: 'c'.repeat(64),
      task_sha256: 'd'.repeat(64),
      summary_sha256: 'e'.repeat(64),
      record_sha256: 'f'.repeat(64),
    },
    can_accept: true,
    can_reject: true,
    reason: '',
    latest_review: null,
  })),
  listReviews: vi.fn(async () => ({ items: [] })),
  loadReviewSnapshot: vi.fn(async () => ({
    state: {
      task_id: '72806f28-8d03-4ce6-93fc-dff92e13fce4',
      status: 'pending',
      revision: 0,
      evidence: {
        base_sha: 'a'.repeat(40),
        patch_sha256: 'b'.repeat(64),
        validation_sha256: 'c'.repeat(64),
        task_sha256: 'd'.repeat(64),
        summary_sha256: 'e'.repeat(64),
        record_sha256: 'f'.repeat(64),
      },
      can_accept: true,
      can_reject: true,
      reason: '',
      latest_review: null,
    },
    task: taskRecord({
      status: 'completed',
      validation_status: 'passed',
      verification: { id: 'api', command: 'python -m pytest -q' },
    }),
    patch: 'diff --git a/calc.py b/calc.py\n',
    validation: { status: 'passed', baseline: null, candidate: null },
  })),
  submitReview: vi.fn(),
}))

function mount(path = '/tasks') {
  const client = createQueryClient()
  return render(
    <QueryClientProvider client={client}>
      <MotionConfig reducedMotion="always">
        <MemoryRouter initialEntries={[path]}>
          <App />
        </MemoryRouter>
      </MotionConfig>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  delete window.__PATCHLOOP_DEMO_MODE__
  vi.unstubAllGlobals()
})

describe('只读在线演示', () => {
  it('shows the banner, keeps browsing, and closes write entries', async () => {
    window.__PATCHLOOP_DEMO_MODE__ = true
    const fetch = vi.fn(async () => jsonResponse({ items: [taskRecord()], next_cursor: null }))
    vi.stubGlobal('fetch', fetch)
    mount()
    expect(await screen.findByRole('status')).toHaveTextContent('只读在线演示')
    expect(screen.getByRole('link', { name: /修复版本号前缀/ })).toBeVisible()
    expect(screen.getByRole('button', { name: '新建任务' })).toBeDisabled()
    expect(screen.queryByRole('link', { name: '新建任务' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'GitHub Issue' })).not.toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalledWith('/api/health', expect.anything())
  })

  it('does not offer task creation or issue import', async () => {
    window.__PATCHLOOP_DEMO_MODE__ = true
    vi.stubGlobal('fetch', vi.fn())
    const user = userEvent.setup()
    const view = mount('/tasks/new')
    expect(screen.getByText(/不能创建任务/)).toBeVisible()
    expect(screen.queryByRole('button', { name: '提交任务' })).not.toBeInTheDocument()
    view.unmount()
    mount('/tasks/github')
    expect(screen.getByText(/不能导入 Issue/)).toBeVisible()
    expect(screen.queryByRole('button', { name: '读取 Issue' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('link', { name: '返回任务列表' }))
  })

  it('keeps review evidence visible and hides approval buttons', async () => {
    render(
      <QueryClientProvider client={createQueryClient()}>
        <DemoModeContext.Provider value={true}>
          <ReviewPanel taskId="72806f28-8d03-4ce6-93fc-dff92e13fce4" />
        </DemoModeContext.Provider>
      </QueryClientProvider>,
    )
    expect(
      await screen.findByText('只读演示不能提交或修改审查。上方仍可核对补丁和审查证据。'),
    ).toBeVisible()
    expect(screen.queryByRole('button', { name: '接受补丁' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '拒绝补丁' })).not.toBeInTheDocument()
    expect(await screen.findByText('详细记录')).toBeVisible()
  })
})
