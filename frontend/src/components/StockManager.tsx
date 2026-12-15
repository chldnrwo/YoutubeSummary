// 주식·컨센서스 공용: 그룹 관리 + 종목 추가(검색/코드 직접 입력)
import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { useGroups, useStockSearch } from '../api/hooks'
import type { StockType } from '../api/types'
import { useToast } from '../lib/jobs'

function useDebounced<T>(value: T, ms = 300) {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

export default function StockManager({ type }: { type: StockType }) {
  const groups = useGroups(type)
  const qc = useQueryClient()
  const { toast } = useToast()
  const [newGroup, setNewGroup] = useState('')
  const [groupId, setGroupId] = useState<number | ''>('')
  const [query, setQuery] = useState('')
  const q = useDebounced(query.trim())
  const isCode = /^\d{6}$/.test(q)
  const search = useStockSearch(q)
  const [adding, setAdding] = useState<string | null>(null)

  const refreshGroups = () => {
    qc.invalidateQueries({ queryKey: ['stock-groups', type] })
    qc.invalidateQueries({ queryKey: ['stocks', type] })
  }
  const add = async (symbol: string, name?: string) => {
    setAdding(symbol)
    try {
      const r = await api<{ id: number; name: string }>('/api/stocks', { method: 'POST', body: { symbol, name, type, group_id: groupId || null } })
      toast({ kind: 'success', text: `✅ ${r.name} (${symbol}) 등록 완료!` })
      qc.invalidateQueries({ queryKey: ['stocks', type] })
      qc.invalidateQueries({ queryKey: ['consensus'] })
    } catch (e: any) {
      toast({ kind: 'error', text: `❌ ${e.message}` })
    } finally {
      setAdding(null)
    }
  }

  return (
    <section className="card">
      <h3>➕ 종목 추가</h3>
      <details>
        <summary>📂 그룹 관리 (추가/삭제)</summary>
        <div className="row-gap">
          <input placeholder="새 그룹 이름" value={newGroup} onChange={(e) => setNewGroup(e.target.value)} aria-label="새 그룹 이름" />
          <button className="btn" disabled={!newGroup.trim()} onClick={async () => {
            await api('/api/stock-groups', { method: 'POST', body: { name: newGroup.trim(), type } })
            setNewGroup('')
            toast({ kind: 'success', text: '그룹 생성 완료' })
            refreshGroups()
          }}>추가</button>
        </div>
        <ul className="plain">
          {groups.data?.map((g) => (
            <li key={g.id} className="row-between">
              <strong>{g.name}</strong>
              <button className="btn btn-sm" onClick={async () => {
                if (!confirm(`'${g.name}' 그룹을 삭제할까요? (종목은 미지정으로 이동)`)) return
                await api(`/api/stock-groups/${g.id}`, { method: 'DELETE' })
                if (groupId === g.id) setGroupId('')
                refreshGroups()
              }}>삭제</button>
            </li>
          ))}
        </ul>
      </details>
      <div className="row-gap wrap">
        <label>추가할 그룹 선택 <select value={groupId} onChange={(e) => setGroupId(e.target.value ? Number(e.target.value) : '')}>
          <option value="">미지정 (기본)</option>
          {groups.data?.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
        </select></label>
        <input
          className="grow"
          placeholder="종목명 또는 종목코드 입력 (예: 삼성전자, 005930)"
          aria-label="종목 검색"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      {isCode && (
        <div className="row-between result-row">
          <span>🔢 종목코드 직접 입력: <strong>{q}</strong></span>
          <button className="btn btn-sm" disabled={adding === q} onClick={() => add(q)}>➕ 추가</button>
        </div>
      )}
      {search.isFetching && <span className="spinner" />}
      {search.data && search.data.length > 0 && (
        <ul className="plain search-results">
          {search.data.slice(0, 30).map((r) => (
            <li key={r.symbol} className="row-between result-row">
              <span><strong>{r.name}</strong> ({r.symbol}) {r.market?.includes('유가증권') ? '🟦 코스피' : '🟩 코스닥'}</span>
              <button className="btn btn-sm" disabled={adding === r.symbol} onClick={() => add(r.symbol, r.name)}>➕</button>
            </li>
          ))}
        </ul>
      )}
      {q && !isCode && search.data?.length === 0 && <p className="muted small">🔍 '{q}'에 대한 검색 결과가 없습니다.</p>}
    </section>
  )
}
