import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { useNewspapers } from '../api/hooks'
import JobProgress from '../components/JobProgress'
import Markdown from '../components/LazyMarkdown'
import { useToast } from '../lib/jobs'

const iso = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10)

export default function Newspapers() {
  const today = new Date()
  const [start, setStart] = useState(iso(new Date(today.getTime() - 7 * 86400000)))
  const [end, setEnd] = useState(iso(today))
  const [jobId, setJobId] = useState<number | null>(null)
  const papers = useNewspapers()
  const qc = useQueryClient()
  const { watch, toast } = useToast()
  const invalid = start > end

  return (
    <div className="page">
      <h1>📰 나만의 인터넷 신문 발행소</h1>
      <p className="muted">저장된 분석(인사이트)들을 카테고리별로 모아 하나의 멋진 신문 기사를 만들어보세요.</p>
      <div className="toolbar">
        <label>시작일 <input type="date" value={start} onChange={(e) => setStart(e.target.value)} /></label>
        <label>종료일 <input type="date" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
        <button
          className="btn btn-primary"
          disabled={invalid}
          onClick={async () => {
            const r = await api<{ job_id: number }>('/api/newspapers', { method: 'POST', body: { start, end } })
            setJobId(r.job_id)
            watch(r.job_id, '신문 발행')
          }}
        >
          🔥 신문 발행하기
        </button>
      </div>
      {invalid && <p className="error-text">종료일이 시작일보다 빠를 수 없습니다.</p>}
      {jobId && (
        <JobProgress
          jobId={jobId}
          onDone={(job) => {
            qc.invalidateQueries({ queryKey: ['newspapers'] })
            if (job.result?.empty) toast({ kind: 'info', text: '해당 기간에 업로드된 분석이 없습니다.' })
          }}
        />
      )}
      <h2>📚 발행된 신문</h2>
      {papers.isLoading && <div className="skeleton-block" />}
      {papers.data?.length === 0 && <p className="muted">아직 발행된 신문이 없습니다.</p>}
      {papers.data?.map((p, i) => (
        <details key={p.id} className="card" open={i === 0 && jobId != null}>
          <summary><strong>{p.title}</strong> <span className="muted small">· {p.target_period} · 발행 {p.created_at.slice(0, 16)}</span></summary>
          <Markdown>{p.content}</Markdown>
        </details>
      ))}
    </div>
  )
}
