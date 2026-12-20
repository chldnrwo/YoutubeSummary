import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Market, { fmtPrice } from '../pages/Market'

const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))

const status = {
  providers: [{ name: 'upbit', configured: true, sources: 1, collect_failing: 0 }, { name: 'kis_kr', configured: false, sources: 0, collect_failing: 0 }],
  unknown_providers: [], usage: [{ bucket: 'upbit', period: 'day', cap: null, used: 12 }],
  kis_token: { issued: false }, calendar_warnings: [],
}
const val = (o: object) => ({ price: '177800', currency: 'KRW', price_type: 'trade', session: 'regular', provider: 'kis_kr', external_id: '005930',
  as_of: null, as_of_basis: 'observed', fetched_at: '2026-12-21T01:00:00Z', stale: false, stale_reason: '', ...o })
const inst = (id: number, name: string, valuation: object | null, failing = false) => ({
  id, asset_class: 'KR_STOCK', name, exchange: 'XKRX', country: 'KR', currency: 'KRW', active: true, valuation,
  sources: [{ id, provider: 'kis_kr', external_id: String(id), known_provider: true, quotes: [],
    health: { last_attempt_at: null, last_success_at: null, last_error: null, fail_streak: 0, collect_failing: failing } }],
})

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn((url: string) => url.includes('/status') ? json(status) : json({
    attribution: 'Prices from CardMochi',
    items: [inst(1, '삼성전자', val({})), inst(2, '업비트 BTC', val({ as_of: '2026-12-21T01:00:00Z', as_of_basis: 'source', session: 'continuous' }), true),
      inst(3, '신규', null)],
  })))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('시세 현황 화면', () => {
  it('천 단위 구분은 소수 자릿수를 보존한다', () => {
    expect(fmtPrice('177800')).toBe('177,800')
    expect(fmtPrice('0.00012345')).toBe('0.00012345')
    expect(fmtPrice('1234567.50')).toBe('1,234,567.50')
  })

  it('observed 시세에만 추정 배지, 수집 실패·시세 없음·출처 표기를 보여 준다', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><Market /></QueryClientProvider>)
    await waitFor(() => expect(screen.getByText('삼성전자')).toBeTruthy())
    expect(screen.getAllByText(/추정/)).toHaveLength(1)           // 삼성전자(observed)만, 업비트(source)는 아님
    expect(screen.getByText('⚠️ 수집 실패')).toBeTruthy()
    expect(screen.getByText('아직 수집된 시세가 없습니다')).toBeTruthy()
    expect(screen.getByText('Prices from CardMochi')).toBeTruthy()
    expect(screen.getByText('⚪ 인증정보 없음')).toBeTruthy()
  })
})
