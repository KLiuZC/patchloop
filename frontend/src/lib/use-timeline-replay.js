import { useEffect, useState } from 'react'

export function useTimelineReplay(count, enabled) {
  const [position, setPosition] = useState(null)
  const [playing, setPlaying] = useState(false)
  const visible = enabled && position != null ? Math.min(position, count) : count
  const isPlaying = enabled && playing && visible < count

  useEffect(() => {
    if (!isPlaying) return
    const timer = setTimeout(() => setPosition(visible + 1), 400)
    return () => clearTimeout(timer)
  }, [isPlaying, visible])

  function seek(next) {
    setPlaying(false)
    setPosition(next)
  }

  function toggle() {
    if (isPlaying) setPlaying(false)
    else {
      if (visible >= count) setPosition(0)
      setPlaying(true)
    }
  }

  return { count, visible, isPlaying, seek, toggle }
}
