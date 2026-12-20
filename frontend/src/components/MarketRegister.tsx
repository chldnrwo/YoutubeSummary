import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { useToast } from '../lib/jobs'

type Found = { external_id: string; name: string; currency: string; asset_class: string; exchange: string | null }

const PROVIDERS: { key: string; label: string; hint: string; search: boolean }[] = [
  { key: 'upbit', label: '업비트(코인)', hint: '예: KRW-BTC (이름으로 검색)', search: true },
  { key: 'frankfurter', label: '환율(Frankfurter)', hint: '통화쌍 예: USD/KRW, JPY/KRW', search: false },
  { key: 'kis_kr', label: '국내 주식(KIS)', hint: '종목명·6자리 코드로 검색', search: true },
  { key: 'kis_overseas', label: '미국 주식(KIS)', hint: '티커 예: AAPL', search: false },
  { key: 'manual', label: '수동 입력(한국판 박스 등)', hint: '직접 이름을 정하고 시세를 입력합니다', search: false },
]
const US_EXCHANGES = [['XNAS', '나스닥'], ['XNYS', '뉴욕'], ['ARCX', 'NYSE Arca']]

export function toIsoWithZone(local: string): string {
  return new Date(local).toISOString()      // datetime-local은 브라우저 시간대 기준 → UTC ISO
}

export function RegisterPanel() {
  const qc = useQueryClient()
  const { toast } = useToast()
  const [open, setOpen] = useState(false)
  const [provider, setProvider] = useState('upbit')
  const [q, setQ] = useState('')
  const [found, setFound] = useState<Found[]>([])
  const [externalId, setExternalId] = useState('')
  const [name, setName] = useState('')
  const [exchange, setExchange] = useState('XNAS')
  const [busy, setBusy] = useState(false)
  const p = PROVIDERS.find((x) => x.key === provider)!

  const reset = (next: string) => { setProvider(next); setQ(''); setFound([]); setExternalId(''); setName('') }

  async function search() {
    if (!q.trim()) return
    try {
      const r = await api<{ items: Found[] }>(`/api/market/search?provider=${provider}&q=${encodeURIComponent(q.trim())}`)
      setFound(r.items.slice(0, 20))
      if (!r.items.length) toast({ kind: 'info', text: '검색 결과가 없습니다.' })
    } catch (e) {
      toast({ kind: 'error', text: (e as Error).message })
    }
  }

  async function submit() {
    setBusy(true)
    try {
      await api('/api/market/register', {
        method: 'POST',
        body: { provider, external_id: externalId.trim(), name: name.trim() || undefined, exchange: provider === 'kis_overseas' ? exchange : undefined },
      })
      toast({ kind: 'success', text: '✅ 상품을 등록했습니다. 다음 수집부터 시세가 채워집니다.' })
      reset(provider)
      qc.invalidateQueries({ queryKey: ['market'] })
    } catch (e) {
      toast({ kind: 'error', text: (e as Error).message })
    } finally {
      setBusy(false)
    }
  }

  return (
    <section>
      <button className="btn" onClick={() => setOpen((v) => !v)}>{open ? '▲ 닫기' : '➕ 상품 추가'}</button>
      {open && (
        <div className="toolbar" style={{ flexDirection: 'column', alignItems: 'stretch', gap: '0.6rem', marginTop: '0.6rem' }}>
          <label>공급원{' '}
            <select value={provider} onChange={(e) => reset(e.target.value)}>
              {PROVIDERS.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
            </select>
          </label>
          <p className="muted small">{p.hint}</p>
          {p.search && (
            <div>
              <input aria-label="검색어" value={q} onChange={(e) => setQ(e.target.value)} placeholder="검색어"
                onKeyDown={(e) => { if (e.key === 'Enter') search() }} />{' '}
              <button className="btn" onClick={search}>🔍 검색</button>
              <div className="chips">
                {found.map((f) => (
                  <button key={f.external_id} className={`chip ${externalId === f.external_id ? 'on' : ''}`}
                    onClick={() => { setExternalId(f.external_id); setName(f.name) }}>
                    {f.name} <span className="muted">{f.external_id}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
          <label>공급원 ID{' '}
            <input aria-label="공급원 ID" value={externalId} onChange={(e) => setExternalId(e.target.value)}
              placeholder={provider === 'frankfurter' ? 'USD/KRW' : provider === 'kis_overseas' ? 'AAPL' : '식별자'} />
          </label>
          {provider === 'kis_overseas' && (
            <label>거래소{' '}
              <select value={exchange} onChange={(e) => setExchange(e.target.value)}>
                {US_EXCHANGES.map(([k, l]) => <option key={k} value={k}>{l} ({k})</option>)}
              </select>
            </label>
          )}
          <label>표시 이름{' '}
            <input aria-label="표시 이름" value={name} onChange={(e) => setName(e.target.value)} placeholder="비우면 공급원 ID를 씁니다" />
          </label>
          <div><button className="btn btn-primary" disabled={busy || !externalId.trim()} onClick={submit}>등록</button></div>
          {(provider === 'kis_kr' || provider === 'kis_overseas') && (
            <p className="muted small">KIS 인증정보가 서버에 없으면 종목 확인 없이 등록되고, 키를 넣은 뒤 첫 수집에서 확인됩니다.</p>
          )}
        </div>
      )}
    </section>
  )
}

export function ManualQuoteForm({ sourceId, name }: { sourceId: number; name: string }) {
  const qc = useQueryClient()
  const { toast } = useToast()
  const [open, setOpen] = useState(false)
  const [price, setPrice] = useState('')
  const [type, setType] = useState('ask')
  const nowLocal = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16)
  const [asOf, setAsOf] = useState(nowLocal())

  async function save() {
    try {
      await api(`/api/market/sources/${sourceId}/manual-quote`, {
        method: 'POST', body: { price: price.trim(), price_type: type, as_of: toIsoWithZone(asOf) },
      })
      toast({ kind: 'success', text: `✅ ${name} 시세를 저장했습니다.` })
      setOpen(false); setPrice('')
      qc.invalidateQueries({ queryKey: ['market'] })
    } catch (e) {
      toast({ kind: 'error', text: (e as Error).message })
    }
  }

  if (!open) return <button className="btn" onClick={() => { setAsOf(nowLocal()); setOpen(true) }}>💰 시세 입력</button>
  return (
    <div className="toolbar">
      <input aria-label="가격" inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} placeholder="가격(원)" />
      <select aria-label="가격 종류" value={type} onChange={(e) => setType(e.target.value)}>
        <option value="ask">판매 호가</option><option value="bid">구매 호가</option>
        <option value="trade">체결가</option><option value="estimate">추정가</option>
      </select>
      <input aria-label="기준 시각" type="datetime-local" value={asOf} onChange={(e) => setAsOf(e.target.value)} />
      <button className="btn btn-primary" disabled={!price.trim()} onClick={save}>저장</button>
      <button className="btn" onClick={() => setOpen(false)}>취소</button>
    </div>
  )
}
