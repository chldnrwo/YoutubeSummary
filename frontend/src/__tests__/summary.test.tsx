// 요약 Raw 데이터 화면 — 기간 직접 지정(날짜만 선택) UI·요청 테스트
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Summary from '../pages/Summary'

const okJson = (body: unknown) =>
  Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))

function renderSummary() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  )
  return render(<Summary />, { wrapper })
}

beforeEach(() => { vi.unstubAllGlobals() })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('요약 Raw 데이터 기간 지정', () => {
  it('기본 최근 3일 조회 후 기간 직접 지정 시 시간 없이 날짜(type=date)만 선택해 API를 호출한다', async () => {
    const urls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      urls.push(String(url))
      return okJson({
        channels: ['채널A'],
        items: [{ id: 1, title: '테스트 영상', channel_title: '채널A', published_at: '2026-07-13T00:00:00Z', text: '요약본문' }],
        full_text: '요약본문',
      })
    }))

    renderSummary()
    await waitFor(() => expect(urls.some((u) => u.includes('/api/summary?') && u.includes('days=3'))).toBe(true))

    // 기간 직접 지정 모드로 전환
    fireEvent.change(screen.getByLabelText('조회 기간'), { target: { value: 'custom' } })
    const startInput = screen.getByLabelText('시작일') as HTMLInputElement
    const endInput = screen.getByLabelText('종료일') as HTMLInputElement
    expect(startInput.type).toBe('date')
    expect(endInput.type).toBe('date')

    fireEvent.change(startInput, { target: { value: '2026-07-10' } })
    fireEvent.change(endInput, { target: { value: '2026-07-15' } })

    await waitFor(() =>
      expect(urls.some((u) => u.includes('start_date=2026-07-10') && u.includes('end_date=2026-07-15') && !u.includes('days='))).toBe(true),
    )
    expect(screen.getByText(/2026-07-10 ~ 2026-07-15/)).toBeTruthy()
  })

  it('종료일이 시작일보다 빠르면 오류를 표시하고 API를 호출하지 않는다', async () => {
    const urls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      urls.push(String(url))
      return okJson({ channels: [], items: [], full_text: '' })
    }))

    renderSummary()
    await waitFor(() => expect(urls.length).toBeGreaterThan(0))

    fireEvent.change(screen.getByLabelText('조회 기간'), { target: { value: 'custom' } })
    fireEvent.change(screen.getByLabelText('시작일'), { target: { value: '2026-07-20' } })
    fireEvent.change(screen.getByLabelText('종료일'), { target: { value: '2026-07-10' } })

    expect(screen.getByText('종료일이 시작일보다 빠를 수 없습니다.')).toBeTruthy()
    expect(urls.some((u) => u.includes('start_date=2026-07-20') && u.includes('end_date=2026-07-10'))).toBe(false)

    // 다시 프리셋(7일)으로 돌아오면 정상 호출
    fireEvent.change(screen.getByLabelText('조회 기간'), { target: { value: '7' } })
    await waitFor(() => expect(urls.some((u) => u.includes('days=7'))).toBe(true))
  })
})
