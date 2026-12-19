import { useCallback, useEffect, useState } from 'react'
import { submitAnalysis, useInsight, useModels } from '../api/hooks'
import type { Job } from '../api/types'
import JobProgress from '../components/JobProgress'
import Markdown from '../components/LazyMarkdown'
import { download } from '../lib/format'
import { isInstagramReelUrl, isInstagramUrl, isYoutubeUrl, PENDING_SHARE_KEY } from '../lib/instagram'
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
          <summary>{data.source === 'instagram' ? '📝 게시물 캡션 보기' : '📝 추출된 자막 보기'}</summary>
          <pre className="transcript">{data.transcript_preview}</pre>
        </details>
      )}
      <Markdown>{data.display_analysis}</Markdown>
      <button className="btn" onClick={() => download(`insight_${data.video_id.replace(':', '_')}.md`, data.analysis_result, 'text/markdown')}>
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
  const [highRes, setHighRes] = useState(false)
  const [dryRun, setDryRun] = useState(false)
  const [note, setNote] = useState<string | null>(null)   // 릴스 스킵·Dry-run 결과 안내
  const isIg = isInstagramUrl(url)

  // 공유로 들어온 URL을 입력칸에 채움 (분석 시작은 사용자가 직접 누름)
  useEffect(() => {
    const shared = localStorage.getItem(PENDING_SHARE_KEY)
    if (!shared) return
    localStorage.removeItem(PENDING_SHARE_KEY)
    setUrl(shared)
    toast({ kind: 'info', text: '📥 공유된 URL을 입력했습니다. 🚀 분석 시작을 눌러주세요.' })
  }, [toast])

  const onDone = useCallback((job: Job) => {
    setInsightId(job.result?.insight_id ?? null)
    // insight_id 없이 끝난 릴스 작업(3분 초과·토큰 초과 스킵, Dry-run)은 사유를 화면에 표시
    setNote(job.type === 'analyze_reel' && !job.result?.insight_id ? (job.result?.message ?? null) : null)
  }, [])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (!url.trim()) return setError('❌ YouTube 또는 Instagram 릴스 URL을 입력해주세요.')
    if (isIg && !isInstagramReelUrl(url)) return setError('❌ 인스타 릴스/게시물 URL(instagram.com/reel/…, /reels/…, /p/…)을 입력해주세요.')
    if (!isIg && !isYoutubeUrl(url)) return setError('❌ YouTube 또는 Instagram 릴스 URL만 지원합니다.')
    setSubmitting(true)
    try {
      const r = await submitAnalysis({ url: url.trim(), model: isIg && model === 'qwen' ? 'flash-lite' : model, ...(isIg ? { high_res: highRes, dry_run: dryRun } : {}) })
      setJobId(r.job_id)
      setInsightId(null)
      setNote(null)
      sessionStorage.setItem(STORE, String(r.job_id))
      watch(r.job_id, '영상 분석')
      toast({ kind: 'info', text: r.created ? '📝 분석 대기열에 추가했습니다. 다른 화면으로 이동해도 계속 진행됩니다.' : '⏳ 이미 분석 중인 영상입니다.' })
    } catch (err: any) {
      if (err.detail?.code === 'already_analyzed') {
        // 중복 제출 방지: 새로 분석하지 않고 기존 분석을 보여줌 (다시 분석하려면 상세 화면의 재분석)
        setInsightId(err.detail.insight_id)
        setJobId(null)
        toast({ kind: 'info', text: isIg ? `ℹ️ ${err.detail.message}` : 'ℹ️ 이미 분석한 영상입니다. 기존 분석을 표시합니다. 다시 분석하려면 상세 화면에서 재분석하세요.' })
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
          placeholder="YouTube 또는 Instagram 릴스 URL 붙여넣기"
          aria-label="YouTube 또는 Instagram URL"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          autoFocus
        />
        <select aria-label="분석 모델 선택" value={model} onChange={(e) => setModel(e.target.value)}>
          {(models.data?.options ?? [{ key: 'flash-lite', label: 'Gemini 3.5 Flash-Lite (기본 분석·권장)', model: '' }])
            .filter((o) => !(isIg && o.key === 'qwen')).map((o) => (   // Qwen은 영상 입력 불가
            <option key={o.key} value={o.key}>{o.label}</option>
          ))}
        </select>
        <button className="btn btn-primary" type="submit" disabled={submitting}>🚀 분석 시작</button>
        {isIg && (
          <div className="ig-options">
            <label title="작은 프롬프트 글씨 정밀 인식용. 기본은 일반 해상도(medium), 체크하면 high (토큰 사용량 증가)">
              <input type="checkbox" checked={highRes} onChange={(e) => setHighRes(e.target.checked)} /> 고해상도 OCR
            </label>
            <label title="실제 요약 생성 없이 예상 입력 토큰 수와 영상 길이만 확인">
              <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} /> 토큰만 사전 확인 (Dry-run)
            </label>
          </div>
        )}
      </form>
      {error && <p className="error-text">{error}</p>}
      {jobId && !insightId && <JobProgress jobId={jobId} onDone={onDone} />}
      {note && !insightId && <div className="notice-card" role="status">ℹ️ {note}</div>}
      {insightId && <Result insightId={insightId} />}
      {!jobId && <p className="muted hint">분석은 백그라운드에서 진행되며, 완료되면 왼쪽 목록과 알림으로 확인할 수 있습니다.</p>}
    </div>
  )
}
