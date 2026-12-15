// 작업 상태 SSE 구독 → 쿼리 캐시 갱신 + 완료/실패 알림
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { qk } from '../api/hooks'
import type { Job } from '../api/types'

type Toast = { id: number; kind: 'info' | 'success' | 'error'; text: string; action?: { label: string; run: () => void } }
type Ctx = { toast: (t: Omit<Toast, 'id'>) => void; watch: (jobId: number, label: string) => void }

const ToastCtx = createContext<Ctx>({ toast: () => {}, watch: () => {} })
export const useToast = () => useContext(ToastCtx)

// 작업 유형별로 완료 시 다시 불러올 데이터
const INVALIDATE: Record<string, (j: Job) => unknown[][]> = {
  analyze_video: () => [['insights'], ['feed']],
  reanalyze: (j) => [['insight', j.payload.insight_id], ['insights']],
  generate_newspaper: () => [['newspapers']],
  fetch_stock: () => [['stocks'], ['prices'], ['consensus']],
  scheduled_stock_fetch: () => [['stocks'], ['prices']],
  refresh_feed: () => [['feed']],
  extract_wiki: () => [['wiki']],
}

export function JobsProvider({ children, enabled }: { children: ReactNode; enabled: boolean }) {
  const qc = useQueryClient()
  const [toasts, setToasts] = useState<Toast[]>([])
  const watched = useRef(new Map<number, string>())
  const seq = useRef(0)

  const toast = useCallback((t: Omit<Toast, 'id'>) => {
    const id = ++seq.current
    setToasts((ts) => [...ts.slice(-4), { ...t, id }])
    setTimeout(() => setToasts((ts) => ts.filter((x) => x.id !== id)), t.action ? 8000 : 5000)
  }, [])

  const watch = useCallback((jobId: number, label: string) => watched.current.set(jobId, label), [])

  useEffect(() => {
    if (!enabled) return
    const es = new EventSource('/api/jobs/stream')
    es.addEventListener('job', (ev) => {
      const job: Job = JSON.parse((ev as MessageEvent).data)
      const prev = qc.getQueryData<Job>(qk.job(job.id))
      qc.setQueryData(qk.job(job.id), job)
      if (prev?.status === job.status && prev.progress === job.progress) return
      if (job.status === 'done' || job.status === 'error') {
        for (const key of INVALIDATE[job.type]?.(job) ?? []) qc.invalidateQueries({ queryKey: key })
        const label = watched.current.get(job.id)
        if (label) {
          watched.current.delete(job.id)
          toast(job.status === 'done'
            ? { kind: 'success', text: `✅ ${label} 완료` }
            : { kind: 'error', text: `❌ ${label} 실패: ${job.error ?? ''}`.slice(0, 200) })
        }
      } else if (job.type === 'analyze_video') {
        qc.invalidateQueries({ queryKey: ['feed'] })
      }
    })
    return () => es.close()
  }, [enabled, qc, toast])

  const value = useMemo(() => ({ toast, watch }), [toast, watch])
  return (
    <ToastCtx.Provider value={value}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind}`}>
            <span>{t.text}</span>
            {t.action && (
              <button className="btn btn-sm" onClick={() => { t.action!.run(); setToasts((ts) => ts.filter((x) => x.id !== t.id)) }}>
                {t.action.label}
              </button>
            )}
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  )
}
