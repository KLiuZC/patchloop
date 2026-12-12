import { Pause, Play } from 'lucide-react'

export default function TimelineReplay({ replay, unit = '条事件' }) {
  return (
    <div className="timeline-replay">
      <button
        className="button button-quiet button-small"
        type="button"
        onClick={replay.toggle}
        aria-label={replay.isPlaying ? '暂停回放' : '播放回放'}
      >
        {replay.isPlaying ? <Pause size={14} /> : <Play size={14} />}
        {replay.isPlaying ? '暂停' : '回放'}
      </button>
      <input
        type="range"
        aria-label="回放进度"
        aria-valuetext={`${replay.visible} / ${replay.count} ${unit}`}
        min="0"
        max={replay.count}
        value={replay.visible}
        onChange={(event) => replay.seek(Number(event.target.value))}
      />
      <span className="timeline-replay-position">
        {replay.visible} / {replay.count} {unit}
      </span>
    </div>
  )
}
