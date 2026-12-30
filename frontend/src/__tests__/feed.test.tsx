// 구독 피드 — 분석 완료 카드의 요약 바로가기 링크 동작 테스트
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Feed from '../pages/Feed'

const okJson = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))

function InsightStub() {
  const { id } = useParams()
  return <div>요약 상세 페이지 #{id}</div>
}

function renderFeed() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/feed']}>
        <Routes>
          <Route path="/feed" element={<Feed />} />
          <Route path="/insights/:id" element={<InsightStub />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => { vi.unstubAllGlobals() })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('구독 피드 요약 바로가기', () => {
  it('분석 완료된 영상 카드는 해당 요약본(/insights/:id)으로 바로 이동한다', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => okJson({
      fetched_at: 1700000000,
      refresh_job_id: null,
      videos: [
        {
          video_id: 'done1',
          title: '분석 완료 영상',
          channel_title: '채널A',
          thumbnail: 'https://example.com/1.jpg',
          published_at: '2026-12-29T00:00:00Z',
          status: 'done',
          insight_id: 42,
        },
        {
          video_id: 'todo1',
          title: '미분석 영상',
          channel_title: '채널B',
          thumbnail: 'https://example.com/2.jpg',
          published_at: '2026-12-29T00:00:00Z',
          status: null,
          insight_id: null,
        },
      ],
    })))

    renderFeed()
    const link = await screen.findByRole('link', { name: /요약 바로가기/ })
    expect(link.getAttribute('href')).toBe('/insights/42')
    expect(screen.getByRole('button', { name: /분석/ })).toBeTruthy()

    fireEvent.click(link)
    expect(await screen.findByText('요약 상세 페이지 #42')).toBeTruthy()
  })

  it('이미 분석된 영상(409 already_analyzed) 응답을 받으면 즉시 바로가기 버튼으로 전환된다', async () => {
    let analyzed = false
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (String(url).startsWith('/api/analysis')) {
        analyzed = true
        return okJson({ detail: { code: 'already_analyzed', insight_id: 99, message: '이미 분석한 영상입니다.' } }, 409)
      }
      return okJson({
        fetched_at: 1700000000,
        refresh_job_id: null,
        videos: [
          {
            video_id: 'dup1',
            title: '중복 분석 영상',
            channel_title: '채널C',
            thumbnail: 'https://example.com/3.jpg',
            published_at: '2026-12-29T00:00:00Z',
            status: analyzed ? 'done' : null,
            insight_id: analyzed ? 99 : null,
          },
        ],
      })
    }))

    renderFeed()
    const btn = await screen.findByRole('button', { name: /분석/ })
    fireEvent.click(btn)

    await waitFor(() => {
      const link = screen.getByRole('link', { name: /요약 바로가기/ })
      expect(link.getAttribute('href')).toBe('/insights/99')
    })
  })
})
