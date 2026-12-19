// 작업 상태 SSE 구독 → 쿼리 캐시 갱신 + 완료/실패 알림
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { qk } from '../api/hooks'
import type { Job } from '../api/types'

type Toast = { id: number; kind: 'info' | 'success' | 'error'; text: string; action?: { label: string; run: () => void } }
type Ctx = { toast: (t: Omit<Toast, 'id'>) => void; watch: (jobId: number, label: string) => void }

const ToastCtx = createContext<Ctx>({ toast: () => {}, watch: () => {} })
export const useToast = () => useContext(ToastCtx)

// 작업 유형별로 완료 시 다시 불러올 데이터
const INVALIDATE: Record<string, (j: Job) => unknown[][]> = {
  analyze_video: () => [['insights'], ['feed']],
  analyze_reel: () => [['insights']],
  reanalyze: (j) => [['insight', j.payload.insight_id], ['insights']],
  generate_newspaper: () => [['newspapers']],
  fetch_stock: () => [['stocks'], ['prices'], ['consensus']],
  scheduled_stock_fetch: () => [['stocks'], ['prices']],
  refresh_feed: () => [['feed']],
  extract_wiki: () => [['wiki']],
}

/** SSE 재연결 후 따라잡기: 기다리던 작업의 현재 상태를 조회해 반영하고, 작업 결과가 쓰이는 목록을 모두 새로고침 */
export async function resyncAfterReconnect(
  qc: ReturnType<typeof useQueryClient>, watched: Map<number, string>, apply: (j: Job) => void,
): Promise<void> {
  await Promise.all([...watched.keys()].map(async (id) => {
    try { apply(await api<Job>(`/api/jobs/${id}`)) } catch { /* 일시 오류는 다음 이벤트·폴링이 보완 */ }
  }))
  for (const key of [['insights'], ['feed'], ['newspapers'], ['stocks'], ['prices'], ['consensus'], ['wiki']]) {
    qc.invalidateQueries({ queryKey: key })
  }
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

  // 작업 상태 반영 (SSE 이벤트·재연결 후 재조회 공통)
  const applyJob = useCallback((job: Job) => {
    const prev = qc.getQueryData<Job>(qk.job(job.id))
    qc.setQueryData(qk.job(job.id), job)
    if (prev?.status === job.status && prev.progress === job.progress) return
    if (job.status === 'done' || job.status === 'error') {
      for (const key of INVALIDATE[job.type]?.(job) ?? []) qc.invalidateQueries({ queryKey: key })
      const label = watched.current.get(job.id)
      if (label) {
        watched.current.delete(job.id)
        // 릴스: 중복·길이/토큰 스킵·Dry-run은 결과 메시지를 그대로 알림 (정상 저장만 '완료')
        const note = job.status === 'done' && job.type === 'analyze_reel' && !job.result?.insight_id ? job.result?.message : null
        const dup = job.status === 'done' && job.type === 'analyze_reel' && job.result?.duplicate
        toast(dup
          ? { kind: 'info', text: `ℹ️ ${job.result?.message ?? '이미 분석한 릴스입니다.'}` }
          : note
          ? { kind: 'info', text: `ℹ️ ${note}` }
          : job.status === 'done'
          ? { kind: 'success', text: `✅ ${label} 완료` }
          : { kind: 'error', text: `❌ ${label} 실패: ${job.error ?? ''}`.slice(0, 200) })
      }
    } else if (job.type === 'analyze_video') {
      qc.invalidateQueries({ queryKey: ['feed'] })
    }
  }, [qc, toast])

  useEffect(() => {
    if (!enabled) return
    const es = new EventSource('/api/jobs/stream')
    let dropped = false
    es.addEventListener('job', (ev) => applyJob(JSON.parse((ev as MessageEvent).data)))
    es.onerror = () => { dropped = true }
    // 끊겼다가 다시 연결되면: 서버가 Last-Event-ID 이후 이벤트를 재전송하지만(서버 재시작 등으로 못 받을 수 있어),
    // 완료를 기다리던 작업을 직접 다시 조회하고 목록 데이터를 무효화해 확실히 따라잡는다 (L1)
    es.onopen = () => {
      if (!dropped) return
      dropped = false
      void resyncAfterReconnect(qc, watched.current, applyJob)
    }
    return () => es.close()
  }, [enabled, qc, applyJob])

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
