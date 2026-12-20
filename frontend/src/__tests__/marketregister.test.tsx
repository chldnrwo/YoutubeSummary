import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ManualQuoteForm, RegisterPanel, toIsoWithZone } from '../components/MarketRegister'

const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))
const wrap = (ui: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>)
let calls: { url: string; body?: string }[]

beforeEach(() => {
  calls = []
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
    calls.push({ url, body: init?.body as string | undefined })
    if (url.includes('/search')) return json({ items: [{ external_id: 'KRW-BTC', name: '비트코인', currency: 'KRW', asset_class: 'CRYPTO', exchange: null }] })
    return json({ instrument_id: 1, source_id: 1 })
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('시세 상품 등록', () => {
  it('검색 결과를 고르면 ID·이름이 채워지고 등록 요청이 한 번 나간다', async () => {
    wrap(<RegisterPanel />)
    fireEvent.click(screen.getByText('➕ 상품 추가'))
    fireEvent.change(screen.getByLabelText('검색어'), { target: { value: '비트' } })
    fireEvent.click(screen.getByText('🔍 검색'))
    fireEvent.click(await screen.findByText('비트코인'))
    expect((screen.getByLabelText('공급원 ID') as HTMLInputElement).value).toBe('KRW-BTC')
    expect((screen.getByLabelText('표시 이름') as HTMLInputElement).value).toBe('비트코인')
    fireEvent.click(screen.getByText('등록'))
    await waitFor(() => expect(calls.some((c) => c.url === '/api/market/register')).toBe(true))
    const reg = calls.find((c) => c.url === '/api/market/register')!
    expect(JSON.parse(reg.body!)).toMatchObject({ provider: 'upbit', external_id: 'KRW-BTC', name: '비트코인' })
  })

  it('ID가 비어 있으면 등록 버튼이 비활성화된다', () => {
    wrap(<RegisterPanel />)
    fireEvent.click(screen.getByText('➕ 상품 추가'))
    expect((screen.getByText('등록') as HTMLButtonElement).disabled).toBe(true)
  })

  it('수동 시세는 가격을 문자열 그대로, 기준 시각을 UTC ISO로 보낸다', async () => {
    wrap(<ManualQuoteForm sourceId={7} name="박스" />)
    fireEvent.click(screen.getByText('💰 시세 입력'))
    fireEvent.change(screen.getByLabelText('가격'), { target: { value: '89000' } })
    fireEvent.change(screen.getByLabelText('기준 시각'), { target: { value: '2026-12-19T09:00' } })
    fireEvent.click(screen.getByText('저장'))
    await waitFor(() => expect(calls.length).toBe(1))
    expect(calls[0].url).toBe('/api/market/sources/7/manual-quote')
    expect(JSON.parse(calls[0].body!)).toEqual({ price: '89000', price_type: 'ask', as_of: toIsoWithZone('2026-12-19T09:00') })
    expect(toIsoWithZone('2026-12-19T09:00')).toMatch(/Z$/)
  })
})
