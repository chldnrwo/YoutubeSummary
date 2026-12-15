import { useCallback, useState } from 'react'
import { submitAnalysis, useInsight, useModels } from '../api/hooks'
import type { Job } from '../api/types'
import JobProgress from '../components/JobProgress'
import Markdown from '../components/LazyMarkdown'
import { download } from '../lib/format'
import { useToast } from '../lib/jobs'

const STORE = 'url-analysis-job'

function Result({ insightId }: { insightId: number }) {
  const { data } = useInsight(insightId, true)
  if (!data) return <div className="skeleton-block" />
  return (
    <section className="result">
      <p className="success-text">✅ '{data.display_title}' 저장 완료!</p>
      <h2>📊 {data.display_title}</h2>
      <p className="muted">🏷️ 카테고리: {data.category}</p>
      {data.transcript_preview && (
        <details className="card">
          <summary>📝 추출된 자막 보기</summary>
          <pre className="transcript">{data.transcript_preview}</pre>
        </details>
      )}
      <Markdown>{data.display_analysis}</Markdown>
      <button className="btn" onClick={() => download(`insight_${data.video_id}.md`, data.analysis_result, 'text/markdown')}>
        📄 Markdown으로 다운로드
      </button>
    </section>
  )
}

export default function UrlAnalysis() {
  const models = useModels()
  const { toast, watch } = useToast()
  const [url, setUrl] = useState('')
  const [model, setModel] = useState<string>('flash-lite')
  const [jobId, setJobId] = useState<number | null>(() => Number(sessionStorage.getItem(STORE)) || null)
  const [insightId, setInsightId] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const onDone = useCallback((job: Job) => setInsightId(job.result?.insight_id ?? null), [])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (!url.trim()) return setError('❌ YouTube URL을 입력해주세요.')
    setSubmitting(true)
    try {
      const r = await submitAnalysis({ url: url.trim(), model })
      setJobId(r.job_id)
      setInsightId(null)
      sessionStorage.setItem(STORE, String(r.job_id))
      watch(r.job_id, '영상 분석')
      toast({ kind: 'info', text: r.created ? '📝 분석 대기열에 추가했습니다. 다른 화면으로 이동해도 계속 진행됩니다.' : '⏳ 이미 분석 중인 영상입니다.' })
    } catch (err: any) {
      if (err.detail?.code === 'already_analyzed') {
        // 중복 제출 방지: 새로 분석하지 않고 기존 분석을 보여줌 (다시 분석하려면 상세 화면의 재분석)
        setInsightId(err.detail.insight_id)
        setJobId(null)
        toast({ kind: 'info', text: 'ℹ️ 이미 분석한 영상입니다. 기존 분석을 표시합니다. 다시 분석하려면 상세 화면에서 재분석하세요.' })
      } else {
        setError(`❌ ${err.message}`)
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="page">
      <form className="url-form" onSubmit={submit}>
        <input
          type="url"
          inputMode="url"
          placeholder="https://www.youtube.com/watch?v=..."
          aria-label="YouTube URL"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          autoFocus
        />
        <select aria-label="분석 모델 선택" value={model} onChange={(e) => setModel(e.target.value)}>
          {(models.data?.options ?? [{ key: 'flash-lite', label: 'Gemini 3.5 Flash-Lite (기본 분석·권장)', model: '' }]).map((o) => (
            <option key={o.key} value={o.key}>{o.label}</option>
          ))}
        </select>
        <button className="btn btn-primary" type="submit" disabled={submitting}>🚀 분석 시작</button>
      </form>
      {error && <p className="error-text">{error}</p>}
      {jobId && !insightId && <JobProgress jobId={jobId} onDone={onDone} />}
      {insightId && <Result insightId={insightId} />}
      {!jobId && <p className="muted hint">분석은 백그라운드에서 진행되며, 완료되면 왼쪽 목록과 알림으로 확인할 수 있습니다.</p>}
    </div>
  )
}
