import { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api } from '../api/client'
import { useChannelSummary, useClaimChannels, useClaims, useEntity, useWikiEntities, useWikiStats } from '../api/hooks'
import type { WikiEntity } from '../api/types'
import { SENTIMENT_EMOJI, TYPE_EMOJI, TYPE_LABEL } from '../lib/format'
import { useToast } from '../lib/jobs'

const PERIODS = [['all', '전체'], ['1d', '최근 1일(24시간)'], ['3d', '최근 3일'], ['7d', '최근 7일'], ['30d', '최근 30일'], ['90d', '최근 90일']] as const
const TABS = [['explore', '🏷️ 주제 탐색'], ['claims', '📢 주장 추적'], ['channels', '📺 채널 분석'], ['admin', '⚙️ 관리']] as const

function PeriodSelect({ value, onChange, label = '기간' }: { value: string; onChange: (v: string) => void; label?: string }) {
  return (
    <label>{label} <select value={value} onChange={(e) => onChange(e.target.value)}>
      {PERIODS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </select></label>
  )
}

// ---------------------------------------------------------------- 주제 탐색
function Explore() {
  const [search, setSearch] = useState('')
  const [type, setType] = useState('')
  const [period, setPeriod] = useState('30d')
  const { data, isLoading } = useWikiEntities({ type: type || undefined, search: search.trim() || undefined, period })
  const [subtab, setSubtab] = useState<string | null>(null)
  const groups = useMemo(() => {
    const g: Record<string, WikiEntity[]> = {}
    for (const e of data ?? []) (g[e.entity_type] ??= []).push(e)
    return g
  }, [data])
  const types = Object.keys(groups)
  const active = subtab && groups[subtab] ? subtab : types[0]

  return (
    <>
      <div className="toolbar">
        <input placeholder="기업, 인물, 주제..." aria-label="검색" value={search} onChange={(e) => setSearch(e.target.value)} />
        <label>분류 <select value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">전체</option><option value="COMPANY">기업</option><option value="PERSON">인물</option><option value="TOPIC">주제</option>
        </select></label>
        <PeriodSelect value={period} onChange={setPeriod} />
      </div>
      {isLoading && <div className="skeleton-block" />}
      {data && !data.length && <p className="muted">아직 위키 데이터가 없습니다. 영상을 분석하면 자동으로 엔터티가 추출됩니다.</p>}
      {data && data.length > 0 && (
        <>
          <h3>🔥 자주 언급되는 주제</h3>
          <div className="hot-grid">
            {data.slice(0, 8).map((e) => (
              <Link key={e.id} to={`/wiki/entity/${e.id}`} className="hot-card">
                {TYPE_EMOJI[e.entity_type] ?? '📌'} {e.name}<span className="muted small">({e.mention_count}건)</span>
              </Link>
            ))}
          </div>
          <hr />
          <div className="tabs small-tabs">
            {types.map((t) => (
              <button key={t} className={`tab ${active === t ? 'active' : ''}`} onClick={() => setSubtab(t)}>
                {TYPE_LABEL[t] ?? t} ({groups[t].length}개)
              </button>
            ))}
          </div>
          <ul className="entity-list">
            {(groups[active] ?? []).map((e) => (
              <li key={e.id}>
                <Link to={`/wiki/entity/${e.id}`}>{TYPE_EMOJI[e.entity_type] ?? '📌'} {e.name}</Link>
                <span className="muted small"> · {e.mention_count}건{e.last_mentioned ? ` · 최근 ${e.last_mentioned.slice(0, 10)}` : ''}</span>
                {e.description && <div className="muted small">{e.description}</div>}
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  )
}

// ---------------------------------------------------------------- 엔터티 상세
function EntityPage({ id }: { id: number }) {
  const { data, isLoading, error } = useEntity(id)
  const navigate = useNavigate()
  const { toast } = useToast()
  if (isLoading) return <div className="skeleton-block" />
  if (error || !data) return <p className="error-text">엔터티를 찾을 수 없습니다.</p>
  const sentKr: Record<string, string> = { BULLISH: '🟢강세', BEARISH: '🔴약세', NEUTRAL: '🟡중립' }
  const prompt = [
    `너는 월스트리트의 탑 티어 애널리스트야. 아래는 내가 유튜브 경제 방송에서 수집한 '${data.name}'에 대한 최근 전문가들의 주장 Raw Data야.`,
    '이 데이터를 바탕으로 다음 3가지를 정리해서 완벽한 투자 리포트를 작성해 줘.',
    '1. 현재 시장의 핵심 쟁점 및 비관론/낙관론 요약',
    '2. 투자자들이 놓치고 있는 숨은 리스크',
    '3. 향후 대응 전략\n',
    '[Data Start]',
    ...data.claims.map((c) => `- ${c.source_date || '날짜 미상'} | ${c.channel_title || '알 수 없음'} | ${sentKr[c.sentiment] ?? '중립'}: ${c.claim_text}`),
    '[Data End]',
  ].join('\n')
  const related = data.related_entities.filter((r, i, a) => a.findIndex((x) => x.id === r.id) === i)

  return (
    <div>
      <button className="btn btn-ghost" onClick={() => navigate(-1)}>← 목록으로</button>
      <h2>{TYPE_EMOJI[data.entity_type] ?? '📌'} {data.name}</h2>
      {data.aliases.length > 0 && <p className="muted small">별칭: {data.aliases.join(', ')}</p>}
      {data.stocks.length > 0 && (
        <><strong>📈 연결된 종목</strong><ul>{data.stocks.map((s) => <li key={s.id}>{s.name} ({s.symbol})</li>)}</ul></>
      )}
      {data.claims.length > 0 && (
        <>
          <strong>📢 주요 주장 ({data.claims.length}건)</strong>
          <details className="card">
            <summary>🤖 뭉탱이로 ChatGPT Pro에 던지기 (프롬프트 복사)</summary>
            <button className="btn btn-sm" onClick={async () => { await navigator.clipboard.writeText(prompt); toast({ kind: 'success', text: '📋 프롬프트를 복사했습니다.' }) }}>📋 복사</button>
            <pre className="log">{prompt}</pre>
          </details>
          <div className="scroll-box">
            {data.claims.map((c) => (
              <div key={c.id} className="claim">
                <strong>{c.source_date || '날짜 미상'}</strong> {c.channel_title || '알 수 없음'} | {SENTIMENT_EMOJI[c.sentiment] ?? '⚪'} {c.claim_text}
                {c.video_url && <> <a href={c.video_url} target="_blank" rel="noopener noreferrer">📎 원본</a></>}
              </div>
            ))}
          </div>
        </>
      )}
      {related.length > 0 && (
        <>
          <strong>🔗 관련 주제</strong>
          <div className="chips">
            {related.map((r) => <Link key={r.id} className="chip" to={`/wiki/entity/${r.id}`}>{TYPE_EMOJI[r.entity_type] ?? '📌'} {r.name}</Link>)}
          </div>
        </>
      )}
      {data.insights.length > 0 && (
        <>
          <strong>📺 관련 영상 ({data.insights.length}건)</strong>
          <div className="scroll-box short">
            {data.insights.map((ins) => (
              <div key={ins.id}>
                {{ PRIMARY: '⭐', SECONDARY: '◾', MENTION: '·' }[ins.relevance] ?? '·'} <strong>{ins.published_at?.slice(0, 10)}</strong> {ins.channel_title} —{' '}
                <Link to={`/insights/${ins.id}`}>{ins.title || `영상 ${ins.id}`}</Link>
                {ins.video_url && <> <a href={ins.video_url} target="_blank" rel="noopener noreferrer">📎</a></>}
              </div>
            ))}
          </div>
        </>
      )}
      <p className="muted small">⚠️ 이 페이지는 AI가 원본 분석에서 추출한 데이터를 구조화한 것입니다. 정확한 내용은 📎원본 영상을 확인하세요.</p>
    </div>
  )
}

// ---------------------------------------------------------------- 주장 추적
function Claims() {
  const channels = useClaimChannels()
  const [channel, setChannel] = useState('')
  const [period, setPeriod] = useState('30d')
  const [sentiment, setSentiment] = useState('')
  const { data, isLoading } = useClaims({ channel: channel || undefined, period, sentiment: sentiment || undefined })
  return (
    <>
      <div className="toolbar">
        <label>📺 채널 <select value={channel} onChange={(e) => setChannel(e.target.value)}>
          <option value="">전체</option>{channels.data?.map((c) => <option key={c}>{c}</option>)}
        </select></label>
        <PeriodSelect value={period} onChange={setPeriod} label="📅 기간" />
        <label>논조 <select value={sentiment} onChange={(e) => setSentiment(e.target.value)}>
          <option value="">전체</option><option value="BULLISH">🟢 강세</option><option value="BEARISH">🔴 약세</option><option value="NEUTRAL">🟡 중립</option>
        </select></label>
      </div>
      {isLoading && <div className="skeleton-block" />}
      {data && !data.length && <p className="muted">조건에 맞는 주장이 없습니다.</p>}
      {data && data.length > 0 && <p><strong>총 {data.length}건의 주장</strong></p>}
      {data?.map((c) => (
        <div key={c.id} className="claim card">
          <div>{SENTIMENT_EMOJI[c.sentiment] ?? '⚪'} {c.claim_text}</div>
          <div className="muted small">
            {c.source_date} · {c.channel_title} · {c.claim_type}
            {c.related_entity_names && <> · 🏷️ {c.related_entity_names}</>}
            {' · '}<Link to={`/insights/${c.insight_id}`}>{c.insight_title}</Link>
            {c.video_url && <> <a href={c.video_url} target="_blank" rel="noopener noreferrer">📎</a></>}
          </div>
        </div>
      ))}
    </>
  )
}

// ---------------------------------------------------------------- 채널 분석
function Channels() {
  const { data, isLoading } = useChannelSummary()
  const [idx, setIdx] = useState(0)
  if (isLoading) return <div className="skeleton-block" />
  if (!data?.length) return <p className="muted">아직 위키 데이터가 없습니다.</p>
  const ch = data[Math.min(idx, data.length - 1)]
  const dist = ch.sentiment_distribution
  const total = Object.values(dist).reduce((a, b) => a + b, 0)
  return (
    <>
      <label>채널 선택 <select value={idx} onChange={(e) => setIdx(Number(e.target.value))}>
        {data.map((c, i) => <option key={c.channel_title} value={i}>{c.channel_title} ({c.insight_count}건)</option>)}
      </select></label>
      <h2>📺 {ch.channel_title}</h2>
      <p>총 분석 영상: <strong>{ch.insight_count}건</strong></p>
      {ch.recent_topics.length > 0 && <><strong>🏷️ 최근 30일 주요 주제</strong><p>{ch.recent_topics.map((t) => `${t.name}(${t.cnt})`).join(' · ')}</p></>}
      {total > 0 && (
        <>
          <strong>📊 논조 분포</strong>
          <div className="metrics">
            {([['BULLISH', '🟢 강세'], ['BEARISH', '🔴 약세'], ['NEUTRAL', '🟡 중립']] as const).map(([k, l]) => (
              <div key={k} className="metric"><div className="muted small">{l}</div><div className="metric-value">{dist[k] ?? 0}건</div><div className="muted small">{Math.round(((dist[k] ?? 0) / total) * 100)}%</div></div>
            ))}
          </div>
        </>
      )}
      {ch.recent_claims.length > 0 && (
        <><strong>📢 최근 주장</strong>{ch.recent_claims.map((c, i) => <p key={i}>{c.source_date} {SENTIMENT_EMOJI[c.sentiment] ?? '⚪'} {c.claim_text}</p>)}</>
      )}
    </>
  )
}

// ---------------------------------------------------------------- 관리
function Admin() {
  const stats = useWikiStats()
  const entities = useWikiEntities({ period: 'all', limit: 200 })
  const [keep, setKeep] = useState<number | ''>('')
  const [remove, setRemove] = useState<number | ''>('')
  const { toast, watch } = useToast()
  const qc = useQueryClient()
  const s = stats.data
  return (
    <>
      <h3>📊 위키 추출 상태</h3>
      {s && (
        <div className="metrics">
          {([['✅ 완료', s.completed], ['⏳ 미처리', s.pending], ['❌ 실패', s.failed], ['🔄 구버전', s.outdated]] as const).map(([l, v]) => (
            <div key={l} className="metric"><div className="muted small">{l}</div><div className="metric-value">{v ?? 0}</div></div>
          ))}
        </div>
      )}
      {!!s?.failed && (
        <button className="btn" onClick={async () => {
          const r = await api<{ job_ids: number[] }>('/api/wiki/retry-failed', { method: 'POST' })
          r.job_ids.forEach((id) => watch(id, `위키 재추출 #${id}`))
          toast({ kind: 'info', text: `${r.job_ids.length}건 재시도를 등록했습니다.` })
        }}>❌ 실패한 항목 재시도</button>
      )}
      <hr />
      <h3>🔀 엔터티 병합</h3>
      <p className="muted small">동일한 대상이 다른 이름으로 등록된 경우, 하나로 합칠 수 있습니다.</p>
      {(entities.data?.length ?? 0) < 2 ? <p className="muted">병합할 엔터티가 충분하지 않습니다.</p> : (
        <div className="row-gap wrap">
          {([['유지할 엔터티', keep, setKeep], ['삭제할 엔터티 (이 쪽이 합쳐짐)', remove, setRemove]] as const).map(([l, v, set]) => (
            <label key={l}>{l} <select value={v} onChange={(e) => set(e.target.value ? Number(e.target.value) : '')}>
              <option value="">선택…</option>
              {entities.data!.map((e) => <option key={e.id} value={e.id}>{e.name} ({e.entity_type}, {e.mention_count}건)</option>)}
            </select></label>
          ))}
          <button className="btn btn-primary" disabled={!keep || !remove || keep === remove} onClick={async () => {
            if (!confirm('병합하면 되돌릴 수 없습니다. 진행할까요?')) return
            try {
              await api('/api/wiki/merge', { method: 'POST', body: { keep_id: keep, remove_id: remove } })
              toast({ kind: 'success', text: '✅ 병합 완료' })
              setRemove('')
              qc.invalidateQueries({ queryKey: ['wiki'] })
            } catch (e: any) {
              toast({ kind: 'error', text: e.message })
            }
          }}>🔀 병합 실행</button>
        </div>
      )}
      {keep !== '' && keep === remove && <p className="error-text">같은 엔터티는 병합할 수 없습니다.</p>}
    </>
  )
}

export default function Wiki() {
  const { id } = useParams()
  const [sp, setSp] = useSearchParams()
  const tab = sp.get('tab') ?? 'explore'
  return (
    <div className="page">
      <h1>📖 투자 위키</h1>
      <div className="tabs">
        {TABS.map(([k, l]) => (
          <Link key={k} to={`/wiki?tab=${k}`} className={`tab ${!id && tab === k ? 'active' : ''}`} onClick={() => setSp({ tab: k })}>{l}</Link>
        ))}
      </div>
      {id ? <EntityPage id={Number(id)} /> : tab === 'claims' ? <Claims /> : tab === 'channels' ? <Channels /> : tab === 'admin' ? <Admin /> : <Explore />}
    </div>
  )
}
