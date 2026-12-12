import { useEffect, useMemo, useReducer, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { getTaskEventArtifact } from './api'
import { isActive } from './task'
import { mergeTaskEvents, parseEventArtifact, subscribeTaskEvents } from './task-events'

export function useTaskEvents(task) {
  const queryClient = useQueryClient()
  const taskId = task.task_id
  const [streamed, addEvents] = useReducer(mergeTaskEvents, [])
  const [subscribe] = useState(
    () => typeof EventSource === 'function' && (task.status !== 'queued' || task.execution != null),
  )
  const [mode, setMode] = useState(subscribe ? 'connecting' : 'polling')
  useEffect(() => {
    if (!subscribe) return
    return subscribeTaskEvents(taskId, {
      onBatch: addEvents,
      onMode(next) {
        setMode(next)
        if (next === 'terminal') queryClient.invalidateQueries({ queryKey: ['task', taskId] })
      },
    })
  }, [queryClient, subscribe, taskId])

  const query = useQuery({
    queryKey: ['task-events', taskId, task.status],
    queryFn: ({ signal }) => getTaskEventArtifact(taskId, { signal }),
    enabled: mode === 'polling' && Boolean(task.artifacts_dir),
    refetchInterval: isActive(task) ? 2500 : false,
    placeholderData: (previous) => previous,
  })
  const events = useMemo(
    () => (query.data ? mergeTaskEvents(streamed, parseEventArtifact(query.data)) : streamed),
    [query.data, streamed],
  )
  return { events, mode, query }
}
