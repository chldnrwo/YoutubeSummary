// 독립 리뷰 보완(L1·L2·L8·중복 제출) 프론트엔드 컴포넌트 테스트 — 서버 없이 fetch를 가짜로 대체
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, type InfiniteData } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api } from '../api/client'
import { restoreLists, snapshotLists, useDeleteInsight, useMarkRead } from '../api/hooks'
import type { InsightListItem, InsightPage, Job } from '../api/types'
import { FactsheetEditor } from '../components/Sidebar'
import { resyncAfterReconnect } from '../lib/jobs'

const item = (id: number, is_read = false): InsightListItem =>
  ({ id, video_id: `v${id}`, title: `t${id}`, is_read } as unknown as InsightListItem)

function seeded() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const data: InfiniteData<InsightPage> = { pages: [{ items: [item(1), item(2)], next_cursor: null }], pageParams: [null] }
  qc.setQueryData(['insights', 'list', 'today'], data)
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  const items = () => qc.getQueryData<InfiniteData<InsightPage>>(['insights', 'list', 'today'])!.pages[0].items
  return { qc, wrapper, items }
}

function Mark({ id }: { id: number }) {
  const m = useMarkRead()
  return <button onClick={() => m.mutate(id)}>mark</button>
}
function Del({ id }: { id: number }) {
  const m = useDeleteInsight()
  return <button onClick={() => m.mutate(id)}>del</button>
}

const json = (status: number, body: unknown) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))

beforeEach(() => { vi.unstubAllGlobals() })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('L2 읽음 처리 낙관적 업데이트 복구', () => {
  it('서버 실패 시 읽지 않음 상태로 되돌린다', async () => {
    const { qc, wrapper, items } = seeded()
    let release!: () => void
    const gate = new Promise<void>((r) => { release = r })
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (String(url).endsWith('/read')) { await gate; return new Response('{"detail":"boom"}', { status: 500 }) }
      return new Response('{}', { status: 200 })  // 이후 재조회 요청
    }))
    render(<Mark id={1} />, { wrapper })
    fireEvent.click(screen.getByText('mark'))
    await waitFor(() => expect(items()[0].is_read).toBe(true))      // 낙관적 반영
    release()
    await waitFor(() => expect(items()[0].is_read).toBe(false))     // 실패 → 복구
    expect(items()[1].is_read).toBe(false)
    expect(qc.isMutating()).toBe(0)
  })

  it('성공하면 읽음 상태 유지', async () => {
    const { wrapper, items } = seeded()
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{"ok":true}', { status: 200 })))
    render(<Mark id={2} />, { wrapper })
    fireEvent.click(screen.getByText('mark'))
    await waitFor(() => expect(items()[1].is_read).toBe(true))
  })

  it('삭제 실패 시 목록 항목 복구', async () => {
    const { wrapper, items } = seeded()
    let release!: () => void
    const gate = new Promise<void>((r) => { release = r })
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'DELETE') { await gate; return new Response('{"detail":"x"}', { status: 500 }) }
      return new Response('{}', { status: 200 })
    }))
    render(<Del id={1} />, { wrapper })
    fireEvent.click(screen.getByText('del'))
    await waitFor(() => expect(items().map((i) => i.id)).toEqual([2]))
    release()
    await waitFor(() => expect(items().map((i) => i.id)).toEqual([1, 2]))
  })

  it('snapshot/restore 헬퍼', () => {
    const { qc, items } = seeded()
    const snap = snapshotLists(qc)
    qc.setQueryData(['insights', 'list', 'today'], { pages: [], pageParams: [] })
    restoreLists(qc, snap)
    expect(items()).toHaveLength(2)
  })
})

describe('L1 SSE 재연결 후 따라잡기', () => {
  it('기다리던 작업의 현재 상태를 조회해 반영하고 목록을 무효화한다', async () => {
    const qc = new QueryClient()
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const done: Job = { id: 7, type: 'analyze_video', status: 'done', payload: {}, progress: null, error: null } as unknown as Job
    vi.stubGlobal('fetch', vi.fn(async (url: string) => (String(url) === '/api/jobs/7' ? json(200, done) : json(404, {}))))
    const applied: Job[] = []
    await resyncAfterReconnect(qc, new Map([[7, '영상 분석'], [8, '다른 작업']]), (j) => applied.push(j))
    expect(applied.map((j) => j.id)).toEqual([7])           // 404인 작업은 건너뜀(일시 오류 허용)
    const keys = invalidate.mock.calls.map((c) => (c[0] as { queryKey: unknown[] }).queryKey[0])
    expect(keys).toEqual(expect.arrayContaining(['insights', 'feed', 'newspapers', 'stocks']))
  })
})

describe('중복 제출(L7)·오류 상세', () => {
  it('409 already_analyzed의 detail 객체를 ApiError로 전달', async () => {
    vi.stubGlobal('fetch', vi.fn(() =>
      json(409, { detail: { code: 'already_analyzed', insight_id: 12, message: '이미 분석한 영상입니다.' } })))
    const err = (await api('/api/analysis', { method: 'POST', body: {} }).catch((e) => e)) as ApiError
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(409)
    expect(err.message).toBe('이미 분석한 영상입니다.')
    expect(err.detail).toEqual({ code: 'already_analyzed', insight_id: 12, message: '이미 분석한 영상입니다.' })
  })

  it('문자열 detail은 그대로 메시지', async () => {
    vi.stubGlobal('fetch', vi.fn(() => json(403, { detail: '관리자만 변경할 수 있습니다.' })))
    const err = (await api('/api/settings/factsheet', { method: 'PUT', body: {} }).catch((e) => e)) as ApiError
    expect(err.message).toBe('관리자만 변경할 수 있습니다.')
    expect(err.detail).toBeNull()
  })
})

describe('L8 팩트시트는 관리자만 수정', () => {
  const wrap = (ui: ReactNode) => {
    const qc = new QueryClient()
    return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
  }
  it('일반 사용자: 읽기 전용, 저장 버튼 숨김', async () => {
    vi.stubGlobal('fetch', vi.fn(() => json(200, { content: '인물 정보' })))
    const { container } = wrap(<FactsheetEditor isAdmin={false} />)
    const details = container.querySelector('details')!
    await act(async () => { details.open = true; details.dispatchEvent(new Event('toggle')) })
    const ta = container.querySelector('textarea')!
    await waitFor(() => expect(ta.value).toBe('인물 정보'))
    expect(ta.readOnly).toBe(true)
    expect(screen.getByText(/관리자만 수정/)).toBeTruthy()
    expect(container.querySelector('button')!.hidden).toBe(true)
  })
  it('관리자: 수정 가능', async () => {
    vi.stubGlobal('fetch', vi.fn(() => json(200, { content: '인물 정보' })))
    const { container } = wrap(<FactsheetEditor isAdmin />)
    const details = container.querySelector('details')!
    await act(async () => { details.open = true; details.dispatchEvent(new Event('toggle')) })
    const ta = container.querySelector('textarea')!
    await waitFor(() => expect(ta.value).toBe('인물 정보'))
    expect(ta.readOnly).toBe(false)
    expect(container.querySelector('button')!.hidden).toBe(false)
  })
})
