import { useEffect, useState } from 'react'
import { DemoModeContext, loadDemoMode, readDemoOverride } from './demo'

export default function DemoModeProvider({ children }) {
  const override = readDemoOverride()
  const expectsDemo = import.meta.env.VITE_PATCHLOOP_EXPECT_DEMO === '1'
  const [demoMode, setDemoMode] = useState(override ?? expectsDemo)
  useEffect(() => {
    if (override != null || import.meta.env.MODE === 'test') return undefined
    let cancelled = false
    loadDemoMode().then((value) => {
      if (!cancelled && value != null) setDemoMode(value)
    })
    return () => {
      cancelled = true
    }
  }, [override])
  return <DemoModeContext.Provider value={demoMode}>{children}</DemoModeContext.Provider>
}
