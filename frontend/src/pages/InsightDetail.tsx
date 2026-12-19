import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api } from '../api/client'
import { useInsight, useJob, useModels } from '../api/hooks'
import JobProgress from '../components/JobProgress'
import Markdown from '../components/LazyMarkdown'
import { download } from '../lib/format'
import { useToast } from '../lib/jobs'

export default function InsightDetail() {
  const id = Number(useParams().id)
  const navigate = useNavigate()
  const { data, isLoading, error } = useInsight(id)
  const models = useModels()
  const { watch } = useToast()
  const [showRe, setShowRe] = useState(false)
  const [model, setModel] = useState('flash-lite')
  const [jobId, setJobId] = useState<number | null>(null)
  const job = useJob(jobId)

  useEffect(() => {
    window.scrollTo(0, 0)
    document.querySelector('.main')?.scrollTo(0, 0)
    setShowRe(false)
    setJobId(null)
  }, [id])
  useEffect(() => {
    if (job.data?.status === 'done') setShowRe(false)
  }, [job.data?.status])

  if (isLoading) return <div className="page"><div className="skeleton-title" /><div className="skeleton-block" /></div>
  const isReel = data?.source === 'instagram'
  if (error || !data) return <div className="page"><p className="error-text">분석을 찾을 수 없습니다.</p></div>

  return (
    <article className="page">
      <div className="detail-head">
        <div>
          <h1>📊 {data.display_title}</h1>
          <p className="muted small">
            {isReel ? `Instagram 릴스 ${data.video_id.slice(3)}` : `Video ID: ${data.video_id}`} | {data.published_at ? `업로드: ${data.published_at.slice(0, 10)} | ` : ''}
            저장: {data.created_at.slice(0, 19)}{data.model_name ? ` | 모델: ${data.model_name}` : ''}
            {isReel && data.media_meta?.duration != null ? ` | 길이: ${Math.round(data.media_meta.duration)}초` : ''}
            {isReel && data.media_meta?.prompt_tokens != null ? ` | 토큰: 입력 ${data.media_meta.prompt_tokens.toLocaleString()} / 출력 ${(data.media_meta.output_tokens ?? 0).toLocaleString()}` : ''}
          </p>
          <a href={data.video_url} target="_blank" rel="noopener noreferrer">{isReel ? '🔗 Instagram 링크' : '🔗 YouTube 링크'}</a>
        </div>
        {data.thumbnail_url && <img className="thumb" src={data.thumbnail_url} alt="" loading="lazy" width={320} height={180} />}
      </div>
      <hr />
      <Markdown>{data.display_analysis}</Markdown>
      <div className="actions">
        <button className="btn" onClick={() => download(`insight_${data.video_id.replace(':', '_')}.md`, data.analysis_result, 'text/markdown')}>
          📄 Markdown으로 다운로드
        </button>
        {!isReel && <button className="btn" onClick={() => setShowRe((v) => !v)}>🔄 재분석</button>}
        <button className="btn" onClick={() => (window.history.length > 1 ? navigate(-1) : navigate('/'))}>🔙 돌아가기</button>
      </div>
      {showRe && (
        <div className="card">
          <p>💡 모델을 변경하여 이 영상을 다시 분석하고 결과를 덮어씁니다.</p>
          <div className="row-gap">
            <select value={model} onChange={(e) => setModel(e.target.value)} aria-label="재분석 모델">
              {models.data?.options.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
            </select>
            <button
              className="btn btn-primary"
              disabled={!!jobId && job.data?.status !== 'done' && job.data?.status !== 'error'}
              onClick={async () => {
                const r = await api<{ job_id: number }>(`/api/insights/${id}/reanalyze`, { method: 'POST', body: { model } })
                setJobId(r.job_id)
                watch(r.job_id, '재분석')
              }}
            >
              🚀 선택한 모델로 다시 돌리기
            </button>
          </div>
        </div>
      )}
      {jobId && <JobProgress jobId={jobId} />}
    </article>
  )
}
