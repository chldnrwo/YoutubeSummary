import { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { useConsensusSummary, useStocks } from '../api/hooks'
import type { ConsensusRow } from '../api/types'
import StockManager from '../components/StockManager'
import { download, fmtEok, yoy, yoyValue } from '../lib/format'
import { useToast } from '../lib/jobs'

const SORTS = {
  name: '종목명순',
  y2026_desc: '26년 영업이익 높은순',
  y2027_desc: '27년 영업이익 높은순',
  y2028_desc: '28년 영업이익 높은순',
  yoy27_desc: '27년 YoY 성장률 높은순',
  yoy28_desc: '28년 YoY 성장률 높은순',
} as const
type SortKey = keyof typeof SORTS
type Row = ConsensusRow & { group_name: string }

/** 레거시와 동일한 그룹 내 정렬 */
export function sortRows(rows: Row[], key: SortKey): Row[] {
  const by = (f: (r: Row) => number) => [...rows].sort((a, b) => f(b) - f(a))
  switch (key) {
    case 'y2026_desc': return by((r) => r.y2026 || -999999)
    case 'y2027_desc': return by((r) => r.y2027 || -999999)
    case 'y2028_desc': return by((r) => r.y2028 || -999999)
    case 'yoy27_desc': return by((r) => yoyValue(r.y2027, r.y2026))
    case 'yoy28_desc': return by((r) => yoyValue(r.y2028, r.y2027))
    default: return [...rows].sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)) // 레거시: 코드포인트 순
  }
}

export default function Consensus() {
  const watched = useStocks('CONSENSUS')
  const summary = useConsensusSummary()
  const qc = useQueryClient()
  const { toast, watch } = useToast()
  const [sort, setSort] = useState<SortKey>('name')

  const groups = useMemo(() => {
    const gm = new Map((watched.data ?? []).map((s) => [s.id, s.group_name ?? '미지정 (기본)']))
    const g = new Map<string, Row[]>()
    for (const r of summary.data ?? []) {
      if (!gm.has(r.stock_id) || (r.y2026 == null && r.y2027 == null)) continue
      const name = gm.get(r.stock_id)!
      g.set(name, [...(g.get(name) ?? []), { ...r, group_name: name }])
    }
    return [...g.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)).map(([n, rows]) => [n, sortRows(rows, sort)] as const)
  }, [watched.data, summary.data, sort])

  const csv = () => {
    const lines = ['그룹명,종목코드,종목명,26년(E),27년(E),28년(E),YoY_26_27,YoY_27_28']
    for (const [g, rows] of groups)
      for (const r of rows) lines.push(`${g},${r.symbol},${r.name},${r.y2026 ?? ''},${r.y2027 ?? ''},${r.y2028 ?? ''},${yoy(r.y2027, r.y2026)},${yoy(r.y2028, r.y2027)}`)
    download('consensus_operating_profit_grouped.csv', lines.join('\n'), 'text/csv')
  }

  return (
    <div className="page">
      <StockManager type="CONSENSUS" />
      <h3>📊 영업이익 컨센서스</h3>
      <p className="muted small">네이버 금융 WiseReport 기반 · 단위: 억원 · (E) = 추정치</p>
      {watched.data && !watched.data.length && <p className="muted">📭 관심 종목을 등록하면 데이터를 수집할 수 있습니다.</p>}
      {!!watched.data?.length && (
        <>
          <button className="btn" onClick={async () => {
            const r = await api<{ job_ids: number[] }>('/api/stocks/fetch-all?type=CONSENSUS', { method: 'POST' })
            r.job_ids.forEach((id) => watch(id, `컨센서스 수집 #${id}`))
            toast({ kind: 'info', text: `📥 ${r.job_ids.length}개 종목 수집을 시작했습니다. (1초 간격)` })
          }}>📥 전체 수집 및 갱신</button>
          <details className="card">
            <summary>⚙️ 관심 종목 관리 (삭제)</summary>
            <ul className="plain">
              {watched.data.map((s) => (
                <li key={s.id} className="row-between">
                  <span><strong>{s.name}</strong> ({s.symbol})</span>
                  <button className="btn btn-sm" onClick={async () => {
                    if (!confirm(`${s.name}을(를) 삭제할까요?`)) return
                    await api(`/api/stocks/${s.id}`, { method: 'DELETE' })
                    qc.invalidateQueries({ queryKey: ['stocks'] })
                    qc.invalidateQueries({ queryKey: ['consensus'] })
                  }}>🗑️ 삭제</button>
                </li>
              ))}
            </ul>
          </details>
          {summary.isLoading && <div className="skeleton-block" />}
          {summary.data && !groups.length && <p className="muted">📭 수집된 데이터가 없습니다. 위의 <strong>📥 전체 수집 및 갱신</strong> 버튼을 눌러주세요.</p>}
          {groups.length > 0 && (
            <>
              <label>정렬 기준 (그룹 내 정렬) <select value={sort} onChange={(e) => setSort(e.target.value as SortKey)}>
                {Object.entries(SORTS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select></label>
              {groups.map(([g, rows]) => (
                <div key={g}>
                  <h4>📁 {g} ({rows.length}종목)</h4>
                  <div className="table-wrap">
                    <table>
                      <thead><tr><th>종목</th><th>26년(E)</th><th>27년(E)</th><th>28년(E)</th><th>YoY 26→27</th><th>YoY 27→28</th><th>수집일</th></tr></thead>
                      <tbody>
                        {rows.map((r) => (
                          <tr key={r.stock_id}>
                            <td>{r.name} ({r.symbol})</td><td>{fmtEok(r.y2026)}</td><td>{fmtEok(r.y2027)}</td><td>{fmtEok(r.y2028)}</td>
                            <td>{yoy(r.y2027, r.y2026)}</td><td>{yoy(r.y2028, r.y2027)}</td><td>{r.updated_at?.slice(0, 10) ?? '-'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
              <button className="btn" onClick={csv}>📄 컨센서스 전체 CSV 다운로드</button>
            </>
          )}
        </>
      )}
    </div>
  )
}
