import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { ArrowDown, Download, Terminal, TriangleAlert } from 'lucide-react'
import { artifactUrl } from '../lib/api'
import { indexTaskEvents, visibleEventCount } from '../lib/task-events'
import { isActive } from '../lib/task'
import { useTimelineReplay } from '../lib/use-timeline-replay'
import DiffViewer from './DiffViewer'
import ExecutionEvent from './ExecutionEvent'
import TimelineReplay from './TimelineReplay'
import { EmptyState, ErrorNotice } from './ui'

const connectionLabels = {
  connecting: '正在连接',
  live: '实时更新',
  reconnecting: '正在重连',
  polling: '轮询更新',
  terminal: '执行记录已保存',
}

const formatCount = (value) => (Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—')
const estimateHeight = () => 72

function TimelineUsage({ usage }) {
  if (!usage) return null
  const total = Number.isFinite(usage.prompt_tokens) && Number.isFinite(usage.completion_tokens)
  return (
    <dl className="timeline-usage" aria-label="累计用量">
      <div>
        <dt>Token</dt>
        <dd>{total ? formatCount(usage.prompt_tokens + usage.completion_tokens) : '—'}</dd>
      </div>
      <div>
        <dt>输入</dt>
        <dd>{formatCount(usage.prompt_tokens)}</dd>
      </div>
      <div>
        <dt>缓存</dt>
        <dd>{formatCount(usage.cached_tokens)}</dd>
      </div>
      <div>
        <dt>输出</dt>
        <dd>{formatCount(usage.completion_tokens)}</dd>
      </div>
      <div>
        <dt>费用</dt>
        <dd>
          {Number.isFinite(usage.cost) ? `¥${usage.cost.toFixed(4)}` : '未知'}
          {!Number.isFinite(usage.cost) && Number.isFinite(usage.known_cost) && (
            <span>已知 ¥{usage.known_cost.toFixed(4)}</span>
          )}
        </dd>
      </div>
    </dl>
  )
}

function PatchHistory({ patches }) {
  const [patchId, setPatchId] = useState('')
  if (!patches.length) return null
  const selected = patches.find(({ value }) => String(value.id) === patchId)?.value
  return (
    <section className="timeline-patches" aria-label="各轮补丁">
      <label>
        <span>补丁轮次</span>
        <select
          value={selected ? patchId : ''}
          onChange={(event) => setPatchId(event.target.value)}
        >
          <option value="">选择轮次</option>
          {patches.map(({ value }) => (
            <option key={value.id} value={value.id}>
              第 {value.turn} 轮
            </option>
          ))}
        </select>
      </label>
      {selected && (
        <div className="timeline-patch-content">
          <DiffViewer patch={selected.patch} />
        </div>
      )}
    </section>
  )
}

export default function TaskTimeline({ task, events, mode, query }) {
  const active = isActive(task) && mode !== 'terminal'
  const replay = useTimelineReplay(events.length, !active)
  const index = useMemo(() => indexTaskEvents(events), [events])
  const usage = index.usage[visibleEventCount(index.usage, replay.visible) - 1]?.value
  const patches = index.patches.slice(0, visibleEventCount(index.patches, replay.visible))
  const lastError = index.errors[visibleEventCount(index.errors, replay.visible) - 1]?.position
  const scroll = useRef(null)
  const previousOffset = useRef(0)
  const [following, setFollowing] = useState(true)
  const getItemKey = useCallback((position) => events[position].id, [events])
  // eslint-disable-next-line react-hooks/incompatible-library -- The virtualizer is read during render.
  const viewport = useVirtualizer({
    count: replay.visible,
    getScrollElement: () => scroll.current,
    getItemKey,
    estimateSize: estimateHeight,
    overscan: 6,
    gap: 8,
    paddingStart: 12,
    paddingEnd: 12,
    anchorTo: 'end',
    scrollEndThreshold: 36,
    useFlushSync: false,
  })
  const lastVisible = events[replay.visible - 1]?.id

  useLayoutEffect(() => {
    if (following && replay.visible > 0) {
      viewport.scrollToIndex(replay.visible - 1, { align: 'end' })
    }
  }, [following, lastVisible, replay.visible, viewport])

  function onScroll({ currentTarget }) {
    const { scrollTop, scrollHeight, clientHeight } = currentTarget
    const atEnd = scrollHeight - clientHeight - scrollTop <= 36
    if (scrollTop < previousOffset.current && !atEnd) setFollowing(false)
    previousOffset.current = scrollTop
  }

  function jumpToError() {
    if (lastError == null) return
    setFollowing(false)
    viewport.scrollToIndex(lastError, { align: 'start' })
  }

  return (
    <section className="log-panel" aria-label="执行时间线">
      <div className="code-toolbar timeline-toolbar">
        <span>
          <Terminal size={16} />
          <strong>执行时间线</strong>
          <span className="count-chip">{events.length} 条事件</span>
        </span>
        <div className="timeline-actions">
          <span className={`timeline-connection timeline-connection-${mode}`} role="status">
            {mode === 'polling' && !active ? '执行记录' : connectionLabels[mode]}
          </span>
          {task.artifacts_dir && (
            <a
              className="text-action"
              href={artifactUrl(task.task_id, 'trajectory.jsonl')}
              download
            >
              <Download size={14} />
              原始日志
            </a>
          )}
        </div>
      </div>
      {query.isError && <ErrorNotice error={query.error} onRetry={() => query.refetch()} />}
      <TimelineUsage usage={usage} />
      {!active && events.length > 0 && (
        <TimelineReplay
          replay={{
            ...replay,
            seek(position) {
              setFollowing(true)
              replay.seek(position)
            },
            toggle() {
              setFollowing(true)
              replay.toggle()
            },
          }}
        />
      )}
      <PatchHistory patches={patches} />
      {replay.visible > 0 && (
        <>
          <div className="timeline-controls">
            <button
              type="button"
              className="button button-quiet button-small"
              disabled={lastError == null}
              onClick={jumpToError}
            >
              <TriangleAlert size={14} />
              跳到报错
            </button>
            {!following && (
              <button
                type="button"
                className="button button-quiet button-small"
                onClick={() => setFollowing(true)}
              >
                <ArrowDown size={14} />
                回到底部
              </button>
            )}
          </div>
          <div
            className="timeline-scroll"
            ref={scroll}
            role="region"
            aria-label="执行事件列表"
            tabIndex={0}
            onScroll={onScroll}
            onWheel={(event) => {
              if (event.deltaY < 0 && !event.ctrlKey) setFollowing(false)
            }}
          >
            <div className="timeline-items" style={{ height: viewport.getTotalSize() }}>
              {viewport.getVirtualItems().map((item) => (
                <div
                  className="timeline-row"
                  key={item.key}
                  data-index={item.index}
                  ref={viewport.measureElement}
                  style={{ transform: `translateY(${item.start}px)` }}
                >
                  <ExecutionEvent event={events[item.index]} />
                </div>
              ))}
            </div>
          </div>
        </>
      )}
      {!replay.visible && (
        <EmptyState icon={Terminal} title={events.length ? '回放起点' : '执行事件尚未生成'}>
          {events.length ? '播放或拖动进度条查看事件。' : active ? '等待任务记录执行事件。' : null}
        </EmptyState>
      )}
    </section>
  )
}
