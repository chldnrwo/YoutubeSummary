import { useEffect, useRef } from 'react'
import { useJob } from '../api/hooks'
import type { Job } from '../api/types'

const LABEL: Record<string, string> = { queued: '대기 중', running: '진행 중', done: '완료', error: '실패', cancelled: '취소됨' }

export default function JobProgress({ jobId, onDone }: { jobId: number; onDone?: (job: Job) => void }) {
  const { data: job } = useJob(jobId)
  const fired = useRef<number | null>(null)
  useEffect(() => {
    if (job?.status === 'done' && onDone && fired.current !== job.id) {
      fired.current = job.id
      onDone(job)
    }
  }, [job, onDone])
  if (!job) return <div className="job-card"><span className="spinner" /> 작업 확인 중…</div>
  const active = job.status === 'queued' || job.status === 'running'
  return (
    <div className={`job-card job-${job.status}`}>
      {active && <span className="spinner" />}
      <strong>{LABEL[job.status]}</strong>
      {job.progress && active && <span className="muted"> · {job.progress}</span>}
      {job.attempts > 1 && active && <span className="muted"> · 재시도 {job.attempts - 1}회</span>}
      {job.status === 'error' && <div className="error-text">{job.error}</div>}
    </div>
  )
}
