import { useState } from 'react'
import { useSummary, type SummarySource } from '../api/hooks'
import { download } from '../lib/format'
import { useToast } from '../lib/jobs'

const DAYS = [3, 7, 14, 28]

export default function Summary() {
  const [days, setDays] = useState(3)
  const [channels, setChannels] = useState<string[]>([])
  const [source, setSource] = useState<SummarySource>('youtube')   // 기본: 유튜브만, 인스타는 버튼으로 전환
  const { data, isLoading, isFetching } = useSummary(days, channels, source)
  const { toast } = useToast()
  const toggle = (c: string) => setChannels((cs) => (cs.includes(c) ? cs.filter((x) => x !== c) : [...cs, c]))

  return (
    <div className="page">
      <h1>📋 요약 Raw 데이터</h1>
      <p className="muted">저장된 분석의 <strong>제목</strong>, <strong>채널</strong>, <strong>업로드 날짜</strong>, <strong>요약 내용</strong>을 텍스트로 확인할 수 있습니다.</p>
      <div className="tabs" role="tablist" aria-label="소스 구분">
        {([['youtube', '📺 유튜브'], ['instagram', '📸 인스타']] as const).map(([k, label]) => (
          <button key={k} role="tab" aria-selected={source === k} className={`tab ${source === k ? 'active' : ''}`}
            onClick={() => { setSource(k); setChannels([]) }}>{label}</button>
        ))}
      </div>
      <div className="toolbar">
        <label>📅 조회 기간{' '}
          <select value={days} onChange={(e) => { setDays(Number(e.target.value)); setChannels([]) }}>
            {DAYS.map((d) => <option key={d} value={d}>{d}일</option>)}
          </select>
        </label>
        {isFetching && <span className="spinner" />}
      </div>
      {data && data.channels.length > 0 && (
        <details className="card">
          <summary>📺 채널 필터 {channels.length ? `(${channels.length}개 선택)` : '(전체)'}</summary>
          <div className="chips">
            {data.channels.map((c) => (
              <label key={c} className={`chip ${channels.includes(c) ? 'on' : ''}`}>
                <input type="checkbox" checked={channels.includes(c)} onChange={() => toggle(c)} /> {c}
              </label>
            ))}
          </div>
        </details>
      )}
      {isLoading && <div className="skeleton-block" />}
      {data && !data.items.length && <p className="muted">📭 최근 {days}일 내 저장된 {source === 'youtube' ? '유튜브' : '인스타'} 분석이 없습니다.</p>}
      {data && data.items.length > 0 && (
        <>
          <div className="toolbar">
            <strong>총 {data.items.length}개의 분석 결과</strong>
            <span className="muted">(최근 {days}일{channels.length ? `, ${channels.join(', ')}` : ''})</span>
            <button className="btn" onClick={() => download(`${source}_summaries_${days}days.txt`, data.full_text)}>📄 전체 텍스트 다운로드</button>
            <button className="btn" onClick={async () => { await navigator.clipboard.writeText(data.full_text); toast({ kind: 'success', text: '📋 복사했습니다.' }) }}>📋 전체 복사</button>
          </div>
          {data.items.map((it) => (
            <details key={it.id} className="card">
              <summary className="sum-title">{it.title} <span className="muted small sum-meta">· {it.channel_title} · {it.published_at?.slice(0, 10)}</span></summary>
              <pre className="pre-wrap">{it.text}</pre>
            </details>
          ))}
        </>
      )}
    </div>
  )
}
