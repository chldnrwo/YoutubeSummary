import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import UrlAnalysis from '../pages/UrlAnalysis'

const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}><UrlAnalysis /></QueryClientProvider>)
}

beforeEach(() => {
  sessionStorage.clear()
  vi.stubGlobal('fetch', vi.fn(() => json({ options: [{ key: 'flash-lite', label: 'Flash-Lite', model: 'm' }, { key: 'qwen', label: 'Qwen', model: 'q' }], default: 'flash-lite' })))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('URL 분석 화면: 인스타 옵션', () => {
  it('유튜브 URL에서는 옵션 체크박스가 보이지 않고, 인스타 URL에서만 보인다(기본 해제)', () => {
    mount()
    const input = screen.getByLabelText('YouTube 또는 Instagram URL')
    expect(screen.queryByLabelText(/고해상도 OCR/)).toBeNull()
    fireEvent.change(input, { target: { value: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ' } })
    expect(screen.queryByLabelText(/고해상도 OCR/)).toBeNull()
    fireEvent.change(input, { target: { value: 'https://www.instagram.com/reel/ABCdef12345/?evlk=1' } })
    expect((screen.getByLabelText(/고해상도 OCR/) as HTMLInputElement).checked).toBe(false)
    expect((screen.getByLabelText(/Dry-run/) as HTMLInputElement).checked).toBe(false)
  })

  it('지원하지 않는 URL은 제출 전에 막는다', () => {
    mount()
    fireEvent.change(screen.getByLabelText('YouTube 또는 Instagram URL'), { target: { value: 'https://example.com/a' } })
    fireEvent.click(screen.getByText(/분석 시작/))
    expect(screen.getByText(/YouTube 또는 Instagram 릴스 URL만 지원/)).toBeTruthy()
  })
})
