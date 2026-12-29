import { useState } from 'react'
import { useSummary, type SummaryRange, type SummarySource } from '../api/hooks'
import { download } from '../lib/format'
import { useToast } from '../lib/jobs'

const DAYS = [3, 7, 14, 28] as const
const isoDate = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10)
const daysAgoIso = (n: number) => isoDate(new Date(Date.now() - n * 86400000))

export default function Summary() {
  const [preset, setPreset] = useState<string>('3')
  const [startDate, setStartDate] = useState(() => daysAgoIso(2))
  const [endDate, setEndDate] = useState(() => isoDate(new Date()))
  const [channels, setChannels] = useState<string[]>([])
  const [source, setSource] = useState<SummarySource>('youtube')   // 기본: 유튜브만, 인스타는 버튼으로 전환

  const isCustom = preset === 'custom'
  const days = isCustom ? 3 : Number(preset)
  const missingDate = isCustom && (!startDate || !endDate)
  const reversedRange = isCustom && !!startDate && !!endDate && startDate > endDate
  const invalidRange = missingDate || reversedRange
  const range: SummaryRange = isCustom ? { mode: 'custom', startDate, endDate } : { mode: 'days', days }

  const { data, isLoading, isFetching } = useSummary(range, channels, source)
  const { toast } = useToast()
  const toggle = (c: string) => setChannels((cs) => (cs.includes(c) ? cs.filter((x) => x !== c) : [...cs, c]))

  function onPresetChange(next: string) {
    if (next === 'custom' && preset !== 'custom') {
      const prevDays = Number(preset) || 3
      setStartDate(daysAgoIso(prevDays - 1))
      setEndDate(isoDate(new Date()))
    }
    setPreset(next)
    setChannels([])
  }

  const periodLabel = isCustom ? `${startDate} ~ ${endDate}` : `최근 ${days}일`
  const fileName = isCustom ? `${source}_summaries_${startDate}_${endDate}.txt` : `${source}_summaries_${days}days.txt`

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
          <select aria-label="조회 기간" value={preset} onChange={(e) => onPresetChange(e.target.value)}>
            {DAYS.map((d) => <option key={d} value={String(d)}>최근 {d}일</option>)}
            <option value="custom">기간 직접 지정</option>
          </select>
        </label>
        {isCustom && (
          <>
            <label>시작일 <input type="date" aria-label="시작일" value={startDate} onChange={(e) => { setStartDate(e.target.value); setChannels([]) }} /></label>
            <label>종료일 <input type="date" aria-label="종료일" value={endDate} onChange={(e) => { setEndDate(e.target.value); setChannels([]) }} /></label>
          </>
        )}
        {isFetching && <span className="spinner" />}
      </div>
      {reversedRange && <p className="error-text">종료일이 시작일보다 빠를 수 없습니다.</p>}
      {missingDate && <p className="error-text">시작일과 종료일을 모두 선택해 주세요.</p>}
      {!invalidRange && data && data.channels.length > 0 && (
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
      {!invalidRange && isLoading && <div className="skeleton-block" />}
      {!invalidRange && data && !data.items.length && <p className="muted">📭 {periodLabel} 내 저장된 {source === 'youtube' ? '유튜브' : '인스타'} 분석이 없습니다.</p>}
      {!invalidRange && data && data.items.length > 0 && (
        <>
          <div className="toolbar">
            <strong>총 {data.items.length}개의 분석 결과</strong>
            <span className="muted">({periodLabel}{channels.length ? `, ${channels.join(', ')}` : ''})</span>
            <button className="btn" onClick={() => download(fileName, data.full_text)}>📄 전체 텍스트 다운로드</button>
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
