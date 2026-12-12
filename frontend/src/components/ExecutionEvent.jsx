import { Activity, FileDiff, MessageSquareText, ShieldCheck, Terminal } from 'lucide-react'
import AnsiText from './AnsiText'
import { executionStates, formatDuration, validationStates } from '../lib/task'

const phases = { repair: '修复', baseline: '基线验证', candidate: '候选验证' }
const eventTitles = {
  patch_snapshot_error: '补丁快照出错',
  run_started: '任务开始',
  workspace_ready: '工作区就绪',
  execution_finished: '修复执行结束',
  execution_interrupted: '执行中断',
  execution_error: '执行出错',
  validation_error: '验证出错',
  validation_finished: '验证结束',
  run_finished: '任务结束',
  worker_error: 'Worker 执行出错',
}
const policyClasses = new Set(['allow', 'block', 'unknown'])
const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
})
const stringValue = (value) => (typeof value === 'string' ? value : '')

function Command({ event }) {
  const command = stringValue(event.command)
  const output = stringValue(event.output)
  return (
    <>
      {command && <code className="timeline-command">{command}</code>}
      {output && (
        <details className="timeline-output">
          <summary>命令输出</summary>
          <pre>
            <AnsiText text={output} />
          </pre>
        </details>
      )}
    </>
  )
}

function executionEventContent(event) {
  switch (event.type) {
    case 'model_response': {
      const content = stringValue(event.content)
      const reasoning = stringValue(event.reasoning_content)
      return {
        Icon: MessageSquareText,
        title: '模型回复',
        content: (
          <>
            {content && <p className="timeline-message">{content}</p>}
            {reasoning && (
              <details className="timeline-reasoning">
                <summary>模型推理</summary>
                <p className="timeline-message">{reasoning}</p>
              </details>
            )}
          </>
        ),
      }
    }
    case 'model_summary':
      return {
        Icon: MessageSquareText,
        title: '提交说明',
        content: <p className="timeline-message">{stringValue(event.content)}</p>,
      }
    case 'command_start':
      return { Icon: Terminal, title: '命令开始', content: <Command event={event} /> }
    case 'command_end': {
      const title = event.timed_out
        ? '命令超时'
        : event.blocked
          ? '命令被拦截'
          : event.error || (Number.isInteger(event.exit_code) && event.exit_code !== 0)
            ? '命令失败'
            : '命令结束'
      return {
        Icon: Terminal,
        title,
        metadata: [
          Number.isInteger(event.exit_code) ? `退出码 ${event.exit_code}` : null,
          Number.isFinite(event.seconds) ? formatDuration(event.seconds) : null,
        ]
          .filter(Boolean)
          .join(' · '),
        content: <Command event={event} />,
      }
    }
    case 'command_policy': {
      const classification = policyClasses.has(event.classification)
        ? event.classification
        : 'unknown'
      const reason = stringValue(event.reason)
      return {
        Icon: ShieldCheck,
        title: '命令策略',
        badge: classification,
        metadata:
          event.action === 'block'
            ? '已拦截'
            : event.would_block && event.mode === 'audit'
              ? '仅审计 · 已执行'
              : event.action === 'execute'
                ? '已执行'
                : null,
        content: reason && <p className="timeline-message">{reason}</p>,
      }
    }
    case 'patch_snapshot':
      return { Icon: FileDiff, title: '补丁快照' }
    case 'run_finished':
      return {
        Icon: Activity,
        title: eventTitles.run_finished,
        metadata: executionStates[stringValue(event.execution_status)]?.label,
      }
    case 'validation_finished':
      return {
        Icon: Activity,
        title: eventTitles.validation_finished,
        metadata: validationStates[stringValue(event.status)]?.label,
      }
    default:
      return {
        Icon: Activity,
        title: Object.hasOwn(eventTitles, event.type) ? eventTitles[event.type] : event.type,
      }
  }
}

export default function ExecutionEvent({ event }) {
  const { Icon, title, badge, content, metadata } = executionEventContent(event)
  const error = stringValue(event.error)
  const date = Number.isFinite(event.at) ? new Date(event.at * 1000) : null
  const hasTime = date && !Number.isNaN(date.getTime())
  return (
    <article className="timeline-event">
      <div className="timeline-event-heading">
        <Icon size={15} aria-hidden="true" />
        <strong>{title}</strong>
        {badge && <span className={`timeline-policy timeline-policy-${badge}`}>{badge}</span>}
        {Number.isSafeInteger(event.turn) && <span>第 {event.turn} 轮</span>}
        {Object.hasOwn(phases, stringValue(event.phase)) && <span>{phases[event.phase]}</span>}
        {metadata && <span>{metadata}</span>}
        {hasTime && <time dateTime={date.toISOString()}>{timeFormat.format(date)}</time>}
      </div>
      {content}
      {error && <p className="timeline-event-error">{error}</p>}
    </article>
  )
}
