import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData } from '@tanstack/react-query'
import { api } from './client'
import type {
  Bucket, ChannelSummary, Claim, ConsensusRow, Counts, EntityDetail, Feed, InsightDetail, InsightPage, Job, Me,
  MarketInstrument, MarketStatus, ModelOption, Newspaper, Price, RagMessage, RagSession, SearchResult, Stock, StockGroup, StockType, SummaryData,
  WikiEntity, WikiStats,
} from './types'

export const qk = {
  me: ['me'] as const,
  counts: ['insights', 'counts'] as const,
  list: (bucket: Bucket) => ['insights', 'list', bucket] as const,
  insight: (id: number) => ['insight', id] as const,
  job: (id: number) => ['job', id] as const,
  feed: (days: number) => ['feed', days] as const,
  ragSessions: ['rag', 'sessions'] as const,
  ragMessages: (id: number) => ['rag', 'messages', id] as const,
}

// ---------------------------------------------------------------- 인증
export const useMe = () => useQuery({ queryKey: qk.me, queryFn: () => api<Me>('/api/auth/me'), staleTime: 5 * 60_000 })

// ---------------------------------------------------------------- 분석 목록
const PAGE = { today: 200, week: 20, past: 20 } as const

export const useCounts = () => useQuery({ queryKey: qk.counts, queryFn: () => api<Counts>('/api/insights/counts') })

export const useInsightList = (bucket: Bucket, enabled = true) =>
  useInfiniteQuery({
    queryKey: qk.list(bucket),
    enabled,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api<InsightPage>(`/api/insights?bucket=${bucket}&limit=${PAGE[bucket]}${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ''}`),
    getNextPageParam: (last) => last.next_cursor,
  })

export const useInsight = (id: number, transcriptPreview = false) =>
  useQuery({
    queryKey: [...qk.insight(id), transcriptPreview],
    queryFn: () => api<InsightDetail>(`/api/insights/${id}${transcriptPreview ? '?transcript_preview=true' : ''}`),
    staleTime: 60_000,
  })

type ListSnapshot = [readonly unknown[], InfiniteData<InsightPage> | undefined][]
export function snapshotLists(qc: ReturnType<typeof useQueryClient>): ListSnapshot {
  return qc.getQueriesData<InfiniteData<InsightPage>>({ queryKey: ['insights', 'list'] })
}
export function restoreLists(qc: ReturnType<typeof useQueryClient>, snapshot?: ListSnapshot) {
  for (const [key, data] of snapshot ?? []) qc.setQueryData(key, data)
}

export function patchListItems(qc: ReturnType<typeof useQueryClient>, fn: (items: InsightPage['items']) => InsightPage['items']) {
  qc.setQueriesData<InfiniteData<InsightPage>>({ queryKey: ['insights', 'list'] }, (data) =>
    data ? { ...data, pages: data.pages.map((p) => ({ ...p, items: fn(p.items) })) } : data,
  )
}

export function useMarkRead() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api(`/api/insights/${id}/read`, { method: 'POST' }),
    onMutate: async (id) => {
      await qc.cancelQueries({ queryKey: ['insights', 'list'] })
      const snapshot = snapshotLists(qc)
      patchListItems(qc, (items) => items.map((i) => (i.id === id ? { ...i, is_read: true } : i)))
      return { snapshot }
    },
    // 서버 반영에 실패하면 낙관적 변경을 되돌림 (L2)
    onError: (_e, _id, ctx) => restoreLists(qc, ctx?.snapshot),
    onSettled: () => qc.invalidateQueries({ queryKey: ['insights', 'list'] }),
  })
}

export function useMarkAllRead() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api('/api/insights/read-all', { method: 'POST' }),
    onMutate: async () => {
      await qc.cancelQueries({ queryKey: ['insights', 'list'] })
      const snapshot = snapshotLists(qc)
      patchListItems(qc, (items) => items.map((i) => ({ ...i, is_read: true })))
      return { snapshot }
    },
    onError: (_e, _v, ctx) => restoreLists(qc, ctx?.snapshot),
    onSettled: () => qc.invalidateQueries({ queryKey: ['insights', 'list'] }),
  })
}

export function useDeleteInsight() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api(`/api/insights/${id}`, { method: 'DELETE' }),
    onMutate: async (id) => {
      await qc.cancelQueries({ queryKey: ['insights', 'list'] })
      const snapshot = snapshotLists(qc)
      patchListItems(qc, (items) => items.filter((i) => i.id !== id))
      return { snapshot }
    },
    onError: (_e, _id, ctx) => restoreLists(qc, ctx?.snapshot),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['insights'] })
      qc.invalidateQueries({ queryKey: ['feed'] })
    },
  })
}

// ---------------------------------------------------------------- 분석·작업
export const useModels = () =>
  useQuery({ queryKey: ['models'], queryFn: () => api<{ options: ModelOption[]; default: string }>('/api/analysis/models'), staleTime: Infinity })

export type SubmitResult = { job_id: number; created: boolean; video_id?: string }
export const submitAnalysis = (body: { url?: string; video_id?: string; model?: string; high_res?: boolean; dry_run?: boolean }) =>
  api<SubmitResult>('/api/analysis', { method: 'POST', body })

const TERMINAL = new Set(['done', 'error', 'cancelled'])
export const isTerminal = (s?: string | null) => !!s && TERMINAL.has(s)

export const useJob = (id: number | null | undefined) =>
  useQuery({
    queryKey: qk.job(id ?? 0),
    enabled: !!id,
    queryFn: () => api<Job>(`/api/jobs/${id}`),
    // SSE가 즉시 갱신하므로 폴링은 연결 끊김 대비용
    refetchInterval: (q) => (isTerminal(q.state.data?.status) ? false : 3000),
  })

// ---------------------------------------------------------------- 피드
export const useFeed = (days: number) =>
  useQuery({
    queryKey: qk.feed(days),
    queryFn: () => api<Feed>(`/api/feed?days=${days}`),
    refetchInterval: (q) => {
      const d = q.state.data
      if (!d) return false
      return d.refresh_job_id || d.videos.some((v) => v.status === 'queued' || v.status === 'running') ? 2500 : false
    },
  })

// ---------------------------------------------------------------- RAG
export const useRagSessions = (enabled = true) =>
  useQuery({ queryKey: qk.ragSessions, enabled, queryFn: async () => (await api<{ items: RagSession[] }>('/api/rag/sessions')).items })

export const useRagMessages = (id: number | null) =>
  useQuery({
    queryKey: qk.ragMessages(id ?? 0),
    enabled: !!id,
    queryFn: async () => (await api<{ items: RagMessage[] }>(`/api/rag/sessions/${id}/messages`)).items,
  })

// ---------------------------------------------------------------- 위키
const items = <T,>(url: string) => async () => (await api<{ items: T[] }>(url)).items

export const useWikiEntities = (p: { type?: string; search?: string; period: string; limit?: number }) => {
  const qs = new URLSearchParams({ period: p.period, limit: String(p.limit ?? 100) })
  if (p.type) qs.set('type', p.type)
  if (p.search) qs.set('search', p.search)
  return useQuery({ queryKey: ['wiki', 'entities', p], queryFn: items<WikiEntity>(`/api/wiki/entities?${qs}`), placeholderData: (prev) => prev })
}
export const useEntity = (id: number) =>
  useQuery({ queryKey: ['wiki', 'entity', id], queryFn: () => api<EntityDetail>(`/api/wiki/entities/${id}`) })
export const useClaims = (p: { channel?: string; period: string; sentiment?: string }) => {
  const qs = new URLSearchParams({ period: p.period })
  if (p.channel) qs.set('channel', p.channel)
  if (p.sentiment) qs.set('sentiment', p.sentiment)
  return useQuery({ queryKey: ['wiki', 'claims', p], queryFn: items<Claim>(`/api/wiki/claims?${qs}`), placeholderData: (prev) => prev })
}
export const useClaimChannels = () => useQuery({ queryKey: ['wiki', 'claim-channels'], queryFn: items<string>('/api/wiki/claim-channels') })
export const useChannelSummary = () => useQuery({ queryKey: ['wiki', 'channels'], queryFn: items<ChannelSummary>('/api/wiki/channels') })
export const useWikiStats = () => useQuery({ queryKey: ['wiki', 'stats'], queryFn: () => api<WikiStats>('/api/wiki/stats') })

// ---------------------------------------------------------------- 주식
export const useStocks = (type: StockType) => useQuery({ queryKey: ['stocks', type], queryFn: items<Stock>(`/api/stocks?type=${type}`) })
export const useGroups = (type: StockType) => useQuery({ queryKey: ['stock-groups', type], queryFn: items<StockGroup>(`/api/stock-groups?type=${type}`) })
export const usePrices = (id: number | null, limit: number) =>
  useQuery({ queryKey: ['prices', id, limit], enabled: !!id, queryFn: items<Price>(`/api/stocks/${id}/prices?limit=${limit}`) })
export const useConsensusSummary = () => useQuery({ queryKey: ['consensus', 'summary'], queryFn: items<ConsensusRow>('/api/consensus/summary') })
export const useStockSearch = (q: string) =>
  useQuery({
    queryKey: ['stock-search', q],
    enabled: q.trim().length >= 1,
    queryFn: items<SearchResult>(`/api/stocks/search?q=${encodeURIComponent(q.trim())}`),
    staleTime: 10 * 60_000,
  })

// ---------------------------------------------------------------- 기타
export const useNewspapers = () => useQuery({ queryKey: ['newspapers'], queryFn: items<Newspaper>('/api/newspapers') })
export type SummarySource = 'youtube' | 'instagram'
export type SummaryRange =
  | { mode: 'days'; days: number }
  | { mode: 'custom'; startDate: string; endDate: string }

export const useSummary = (range: SummaryRange, channels: string[], source: SummarySource = 'youtube') => {
  const valid = range.mode === 'days' || (!!range.startDate && !!range.endDate && range.startDate <= range.endDate)
  const qs = new URLSearchParams({ source })
  if (range.mode === 'days') {
    qs.set('days', String(range.days))
  } else if (valid) {
    qs.set('start_date', range.startDate)
    qs.set('end_date', range.endDate)
  }
  channels.forEach((c) => qs.append('channels', c))
  return useQuery({
    queryKey: ['summary', range, channels, source],
    enabled: valid,
    queryFn: () => api<SummaryData>(`/api/summary?${qs}`),
    placeholderData: (prev) => prev,
  })
}
export const useFactsheet = (enabled: boolean) =>
  useQuery({ queryKey: ['factsheet'], enabled, queryFn: () => api<{ content: string }>('/api/settings/factsheet') })

// ---------------------------------------------------------------- 시세 현황 (관리자 전용)
export const useMarketInstruments = (enabled = true) =>
  useQuery({ queryKey: ['market', 'instruments'], enabled, refetchInterval: 60_000,
    queryFn: () => api<{ items: MarketInstrument[]; attribution: string }>('/api/market/instruments') })

export const useMarketStatus = (enabled = true) =>
  useQuery({ queryKey: ['market', 'status'], enabled, refetchInterval: 60_000,
    queryFn: () => api<MarketStatus>('/api/market/status') })
