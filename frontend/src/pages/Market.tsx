import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { useMarketInstruments, useMarketStatus } from '../api/hooks'
import type { MarketInstrument, MarketQuote } from '../api/types'
import { ManualQuoteForm, RegisterPanel } from '../components/MarketRegister'
import { useToast } from '../lib/jobs'

const TYPE_LABEL: Record<string, string> = { trade: '체결가', ask: '판매 호가', bid: '구매 호가', estimate: '추정가', reference: '기준환율' }
const SESSION_LABEL: Record<string, string> = { regular: '장중', close: '종가', extended: '장외', continuous: '24시간', none: '' }

const fmtTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString('ko-KR', { hour12: false }) : '-')

/** 정수부에만 천 단위 구분 — 문자열 그대로 다뤄 소수 자릿수를 잃지 않는다 */
export function fmtPrice(price: string): string {
  const [i, f] = price.split('.')
  return i.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (f ? `.${f}` : '')
}

/** 기준시각 표시: 원천 시각이 없으면(observed) 수집 시각을 쓰고 '추정'을 붙인다 */
export function QuoteTime({ q }: { q: Pick<MarketQuote, 'as_of' | 'as_of_basis' | 'fetched_at' | 'estimated_time'> | { as_of: string | null; as_of_basis: string; fetched_at: string } }) {
  const observed = q.as_of_basis === 'observed' || !q.as_of
  return (
    <span>
      {fmtTime(observed ? q.fetched_at : q.as_of)}
      {observed && <span className="chip" title="원천이 체결 시각을 주지 않아 수집 시각을 표시합니다"> 추정</span>}
    </span>
  )
}

function Row({ inst }: { inst: MarketInstrument }) {
  const qc = useQueryClient()
  const { toast } = useToast()
  const manualSrc = inst.sources.find((s) => s.provider === 'manual')
  async function toggle() {
    try {
      await api(`/api/market/instruments/${inst.id}`, { method: 'PATCH', body: { active: !inst.active } })
      qc.invalidateQueries({ queryKey: ['market'] })
    } catch (e) {
      toast({ kind: 'error', text: (e as Error).message })
    }
  }
  const v = inst.valuation
  const failing = inst.sources.some((s) => s.health.collect_failing)
  return (
    <tr className={inst.active ? '' : 'muted'}>
      <td>{inst.name}<div className="muted small">{inst.asset_class}{inst.exchange ? ` · ${inst.exchange}` : ''}</div></td>
      {v ? (
        <>
          <td><strong>{fmtPrice(v.price)}</strong> {v.currency}</td>
          <td>{TYPE_LABEL[v.price_type] ?? v.price_type}{SESSION_LABEL[v.session] ? ` · ${SESSION_LABEL[v.session]}` : ''}</td>
          <td><QuoteTime q={v} /></td>
          <td>{v.provider}</td>
        </>
      ) : (
        <td colSpan={4} className="muted">아직 수집된 시세가 없습니다</td>
      )}
      <td>
        {v?.stale && <span className="chip" title={v.stale_reason}>⏳ 오래됨</span>}
        {failing && <span className="chip" title="예정된 수집에서 성공이 없거나 연속 실패 중입니다">⚠️ 수집 실패</span>}
        {inst.sources.some((s) => !s.known_provider) && <span className="chip">❓ 알 수 없는 공급원</span>}
      </td>
      <td>
        {manualSrc && inst.active && <ManualQuoteForm sourceId={manualSrc.id} name={inst.name} />}
        <button className="btn" title={inst.active ? '수집 대상에서 제외' : '다시 수집'} onClick={toggle}>{inst.active ? '⏸ 중지' : '▶ 재개'}</button>
      </td>
    </tr>
  )
}

export default function Market() {
  const inst = useMarketInstruments()
  const status = useMarketStatus()
  const qc = useQueryClient()
  const { toast } = useToast()
  const [busy, setBusy] = useState<string | null>(null)

  async function collect(provider: string) {
    setBusy(provider)
    try {
      const r = await api<{ created: boolean }>('/api/market/collect', { method: 'POST', body: { provider } })
      toast({ kind: 'info', text: r.created ? `📥 ${provider} 수집을 대기열에 등록했습니다.` : `ℹ️ ${provider} 수집이 이미 진행 중입니다.` })
      setTimeout(() => qc.invalidateQueries({ queryKey: ['market'] }), 5000)
    } catch (e) {
      toast({ kind: 'error', text: (e as Error).message })
    } finally {
      setBusy(null)
    }
  }

  const st = status.data
  return (
    <div className="page">
      <h1>💹 시세 현황</h1>
      <p className="muted">관리자 전용 · 자동 수집된 시세의 최신값과 수집 상태입니다. 보유 수량·평가금액은 다음 단계에서 다룹니다.</p>

      {st?.calendar_warnings.map((w) => <p key={w} className="error-text">📅 휴장일 목록 갱신 필요: {w}</p>)}
      {!!st?.unknown_providers.length && <p className="error-text">❓ 코드에 없는 공급원의 행이 있습니다: {st.unknown_providers.join(', ')}</p>}

      <section>
        <h2>공급원</h2>
        <div className="table-wrap">
          <table>
            <thead><tr><th>공급원</th><th>상태</th><th>등록 항목</th><th>수집 실패</th><th /></tr></thead>
            <tbody>
              {st?.providers.map((p) => (
                <tr key={p.name}>
                  <td>{p.name}</td>
                  <td>{p.configured ? '✅ 설정됨' : '⚪ 인증정보 없음'}</td>
                  <td>{p.sources}</td>
                  <td>{p.collect_failing ? `⚠️ ${p.collect_failing}` : '-'}</td>
                  <td>
                    {p.name !== 'manual' && (
                      <button className="btn" disabled={!p.configured || !p.sources || busy === p.name} onClick={() => collect(p.name)}>📥 지금 수집</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {st && (
          <p className="muted small">
            오늘·이번 달 사용량: {st.usage.filter((u) => u.used > 0).map((u) => `${u.bucket} ${u.used}${u.cap ? `/${u.cap}` : ''}`).join(' · ') || '없음'}
            {st.kis_token.issued && ` · KIS 토큰 만료 ${fmtTime(st.kis_token.expires_at ?? null)}`}
          </p>
        )}
      </section>

      <section>
        <h2>상품별 최신 시세</h2>
        <RegisterPanel />
        {inst.isLoading && <div className="skeleton-block" />}
        {inst.error && <p className="error-text">{(inst.error as Error).message}</p>}
        {inst.data && !inst.data.items.length && <p className="muted">📭 등록된 상품이 없습니다.</p>}
        {!!inst.data?.items.length && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>상품</th><th>평가가</th><th>종류</th><th>기준 시각</th><th>공급원</th><th>상태</th><th /></tr></thead>
              <tbody>{inst.data.items.map((i) => <Row key={i.id} inst={i} />)}</tbody>
            </table>
          </div>
        )}
        <p className="muted small">{inst.data?.attribution}</p>
      </section>
    </div>
  )
}
