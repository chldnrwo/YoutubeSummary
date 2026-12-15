import { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { usePrices, useStocks } from '../api/hooks'
import type { Price, Stock } from '../api/types'
import LineChart from '../components/LineChart'
import StockManager from '../components/StockManager'
import { download, num } from '../lib/format'
import { useToast } from '../lib/jobs'

export function groupStocks(list: Stock[]) {
  const g = new Map<string, Stock[]>()
  for (const s of list) {
    const k = s.group_name ?? '미지정 (기본)'
    g.set(k, [...(g.get(k) ?? []), s])
  }
  return [...g.entries()]
}

export function pricesCsv(prices: Price[]) {
  return ['날짜,시가,고가,저가,종가,거래량,시가총액',
    ...prices.map((p) => `${p.date},${p.open_price},${p.high_price},${p.low_price},${p.close_price},${p.volume},${p.market_cap ?? ''}`)].join('\n')
}

export default function Stocks() {
  const stocks = useStocks('DAILY')
  const qc = useQueryClient()
  const { toast, watch } = useToast()
  const [selected, setSelected] = useState<number | null>(null)
  const [limit, setLimit] = useState(50)
  const watched = stocks.data ?? []
  const current = watched.find((s) => s.id === selected) ?? watched[0]
  const prices = usePrices(current?.id ?? null, limit)
  const grouped = useMemo(() => groupStocks(watched), [watched])

  const fetchOne = async (s: Stock) => {
    const r = await api<{ job_id: number }>(`/api/stocks/${s.id}/fetch`, { method: 'POST' })
    watch(r.job_id, `${s.name} 시세 수집`)
  }

  return (
    <div className="page">
      <StockManager type="DAILY" />
      <section>
        <h3>📋 관심 종목</h3>
        {stocks.isLoading && <div className="skeleton-block" />}
        {stocks.data && !watched.length && <p className="muted">📭 등록된 종목이 없습니다. 위에서 종목코드를 추가해주세요.</p>}
        {watched.length > 0 && (
          <>
            <p className="muted small">⏰ 자동 수집: 평일 18:00 (Worker)</p>
            <button className="btn" onClick={async () => {
              const r = await api<{ job_ids: number[] }>('/api/stocks/fetch-all?type=DAILY', { method: 'POST' })
              r.job_ids.forEach((id) => watch(id, `시세 수집 #${id}`))
              toast({ kind: 'info', text: `📥 ${r.job_ids.length}개 종목 수집을 시작했습니다.` })
            }}>📥 전체 수동 수집</button>
            {grouped.map(([g, list]) => (
              <div key={g}>
                <h4>📁 {g} ({list.length})</h4>
                <ul className="plain">
                  {list.map((s) => (
                    <li key={s.id} className="row-between stock-row">
                      <button className="link-btn" onClick={() => setSelected(s.id)}><strong>{s.name}</strong> <code>{s.symbol}</code></button>
                      <span className="muted small">최근: {s.last_date ?? '-'} | {s.data_count ?? 0}건</span>
                      <span className="row-gap">
                        <button className="icon-btn" title="수동 수집" onClick={() => fetchOne(s)}>📥</button>
                        <button className="icon-btn" title="종목 삭제" onClick={async () => {
                          if (!confirm(`${s.name}을(를) 삭제할까요? 수집된 데이터도 삭제됩니다.`)) return
                          await api(`/api/stocks/${s.id}`, { method: 'DELETE' })
                          toast({ kind: 'info', text: `🗑️ ${s.name} 삭제 완료` })
                          qc.invalidateQueries({ queryKey: ['stocks'] })
                        }}>🗑️</button>
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </>
        )}
      </section>
      <hr />
      <section>
        <h3>📊 데이터 조회</h3>
        {!watched.length ? <p className="muted">📭 종목을 먼저 추가해주세요.</p> : (
          <>
            <div className="toolbar">
              <label>종목 선택 <select value={current?.id} onChange={(e) => setSelected(Number(e.target.value))}>
                {watched.map((s) => <option key={s.id} value={s.id}>{s.name} ({s.symbol})</option>)}
              </select></label>
              <label>조회 수 <select value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
                {[50, 100, 200, 9999].map((n) => <option key={n} value={n}>{n === 9999 ? '전체' : n}</option>)}
              </select></label>
              {!!prices.data?.length && current && (
                <button className="btn" onClick={() => download(`${current.symbol}_prices.csv`, pricesCsv(prices.data!), 'text/csv')}>📄 CSV 다운로드</button>
              )}
            </div>
            {prices.isLoading && <div className="skeleton-block" />}
            {prices.data && !prices.data.length && <p className="muted">📭 저장된 시세 데이터가 없습니다. 📥 버튼으로 데이터를 수집해주세요.</p>}
            {!!prices.data?.length && (
              <>
                <LineChart points={[...prices.data].reverse().map((p) => ({ x: p.date, y: p.close_price }))} label="종가" />
                <div className="table-wrap">
                  <table>
                    <thead><tr><th>날짜</th><th>시가</th><th>고가</th><th>저가</th><th>종가</th><th>거래량</th><th>시가총액</th></tr></thead>
                    <tbody>
                      {prices.data.map((p) => (
                        <tr key={p.date}>
                          <td>{p.date}</td><td>{num(p.open_price)}</td><td>{num(p.high_price)}</td><td>{num(p.low_price)}</td>
                          <td>{num(p.close_price)}</td><td>{p.volume.toLocaleString('ko-KR')}</td><td>{p.market_cap ? num(p.market_cap) : '-'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </>
        )}
      </section>
    </div>
  )
}
