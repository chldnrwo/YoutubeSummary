import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient, type QueryKey } from '@tanstack/react-query'
import { api } from '../api/client'
import { qk, submitAnalysis, useFeed, useJob } from '../api/hooks'
import type { Feed as FeedData, FeedVideo } from '../api/types'
import { useToast } from '../lib/jobs'

const PERIODS = [3, 7, 14, 30]

function Card({ v, feedKey }: { v: FeedVideo; feedKey: QueryKey }) {
  const qc = useQueryClient()
  const { toast, watch } = useToast()
  const patchVideo = (patch: Partial<FeedVideo>) =>
    qc.setQueryData<FeedData>(feedKey, (d) => d && { ...d, videos: d.videos.map((x) => (x.video_id === v.video_id ? { ...x, ...patch } : x)) })

  const analyze = async () => {
    patchVideo({ status: 'queued' })
    try {
      const r = await submitAnalysis({ video_id: v.video_id })
      watch(r.job_id, `'${v.title.slice(0, 20)}...' 분석`)
      toast({ kind: 'info', text: `📝 '${v.title.slice(0, 20)}...' 분석 대기열 추가!` })
    } catch (e: any) {
      if (e.detail?.code === 'already_analyzed') {
        patchVideo({ status: 'done', insight_id: e.detail?.insight_id ?? v.insight_id ?? null })
        qc.invalidateQueries({ queryKey: ['feed'] })
        toast({ kind: 'info', text: 'ℹ️ 이미 분석한 영상입니다.' })
        return
      }
      patchVideo({ status: 'error' })
      toast({ kind: 'error', text: e.message })
    }
  }
  const hide = async () => {
    qc.setQueryData<FeedData>(feedKey, (d) => d && { ...d, videos: d.videos.filter((x) => x.video_id !== v.video_id) })
    await api('/api/feed/hidden', { method: 'POST', body: { video_id: v.video_id } })
    toast({
      kind: 'info',
      text: `🙈 '${v.title.slice(0, 20)}...' 숨김 처리!`,
      action: {
        label: '되돌리기',
        run: async () => {
          await api(`/api/feed/hidden/${encodeURIComponent(v.video_id)}`, { method: 'DELETE' })
          qc.invalidateQueries({ queryKey: ['feed'] })
        },
      },
    })
  }

  return (
    <div className="video-card">
      <a href={`https://www.youtube.com/watch?v=${v.video_id}`} target="_blank" rel="noopener noreferrer">
        <img src={v.thumbnail} alt="" loading="lazy" decoding="async" width={320} height={180} />
      </a>
      <div className="video-title" title={v.title}>{v.title}</div>
      <div className="video-channel">📺 {v.channel_title} • 📅 {v.published_at.slice(0, 10)}</div>
      <div className="video-actions">
        {v.status === 'done' && (
          v.insight_id != null
            ? <Link className="btn btn-block" to={`/insights/${v.insight_id}`}>✅ 요약 바로가기</Link>
            : <button className="btn btn-block" disabled>✅ 분석 완료</button>
        )}
        {(v.status === 'queued' || v.status === 'running') && <button className="btn btn-block" disabled>⏳ 분석 중...</button>}
        {v.status === 'error' && <button className="btn btn-block" onClick={analyze}>🔄 재시도 (실패)</button>}
        {(v.status == null || v.status === 'cancelled') && <button className="btn btn-primary btn-block" onClick={analyze}>🔍 분석</button>}
        {v.status !== 'done' && v.status !== 'queued' && v.status !== 'running' && (
          <button className="icon-btn" title="이 영상 숨기기" onClick={hide}>🙈</button>
        )}
      </div>
    </div>
  )
}

export default function Feed() {
  const [days, setDays] = useState(7)
  const qc = useQueryClient()
  const feed = useFeed(days)
  const [manualJob, setManualJob] = useState<number | null>(null)
  const refreshJob = useJob(feed.data?.refresh_job_id ?? manualJob)
  const refreshing = !!(feed.data?.refresh_job_id || (manualJob && refreshJob.data && !['done', 'error'].includes(refreshJob.data.status)))
  const refreshErr = refreshJob.data?.status === 'error' ? refreshJob.data.error ?? '' : refreshing ? null : feed.data?.refresh_error ?? null
  const videos = feed.data?.videos ?? []
  const active = videos.filter((v) => v.status === 'queued' || v.status === 'running').length

  return (
    <div className="page">
      <div className="toolbar">
        <label>
          📅 조회 기간{' '}
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {PERIODS.map((d) => <option key={d} value={d}>{d}일</option>)}
          </select>
        </label>
        <button
          className="btn"
          disabled={refreshing}
          onClick={async () => {
            const r = await api<{ job_id: number }>('/api/feed/refresh', { method: 'POST' })
            setManualJob(r.job_id)
            qc.invalidateQueries({ queryKey: qk.feed(days) })
          }}
        >
          {refreshing ? <><span className="spinner" /> 구독 채널 영상을 불러오는 중…</> : '🔄 새로고침'}
        </button>
        {feed.data?.fetched_at && <span className="muted small">마지막 갱신 {new Date(feed.data.fetched_at * 1000).toLocaleString('ko-KR')}</span>}
      </div>
      {refreshErr && (
        <p className="error-text">
          {/quota/i.test(refreshErr) ? '❌ API 할당량이 소진되었습니다. 내일 다시 시도해주세요.' : `❌ 오류: ${refreshErr}`}
        </p>
      )}
      {feed.isLoading && <div className="grid3">{Array.from({ length: 6 }, (_, i) => <div key={i} className="skeleton-card" />)}</div>}
      {feed.data && !videos.length && !refreshing && !refreshErr && <p className="muted">📭 최근 {days}일 내 업로드된 영상이 없습니다.</p>}
      {feed.data && !videos.length && refreshing && !feed.data.fetched_at && (
        <p className="muted">📡 구독 채널 영상을 처음 불러오는 중입니다… (잠시 후 자동으로 표시됩니다)</p>
      )}
      {videos.length > 0 && (
        <>
          <p>
            <strong>최근 {days}일 영상: {videos.length}개</strong>
            {active > 0 && <span> &nbsp;|&nbsp; ⏳ 분석 진행 중: {active}개</span>}
          </p>
          <div className="grid3">
            {videos.map((v) => <Card key={v.video_id} v={v} feedKey={qk.feed(days)} />)}
          </div>
        </>
      )}
    </div>
  )
}
