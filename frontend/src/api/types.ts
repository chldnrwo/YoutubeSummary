export type User = { id: number; name: string | null; profile_image: string | null; channel_id: string | null; is_admin?: boolean }
export type Me = { authenticated: boolean; user?: User; dev_login?: boolean; not_allowed?: boolean }

export type InsightListItem = {
  id: number
  video_id: string
  video_url: string
  title: string | null
  created_at: string
  published_at: string | null
  category: string | null
  channel_title: string | null
  is_read: boolean
}
export type InsightPage = { items: InsightListItem[]; next_cursor: string | null }
export type Bucket = 'today' | 'week' | 'past'
export type Counts = Record<Bucket, number>

export type InsightDetail = {
  id: number
  video_id: string
  video_url: string
  title: string | null
  analysis_result: string
  display_title: string
  display_analysis: string
  created_at: string
  published_at: string | null
  category: string | null
  channel_title: string | null
  model_name: string | null
  thumbnail_url: string | null
  transcript_preview?: string
  source?: 'youtube' | 'instagram'
  media_meta?: { duration?: number; prompt_tokens?: number; output_tokens?: number; media_resolution?: string; audio?: boolean | null }
}

export type JobStatus = 'queued' | 'running' | 'done' | 'error' | 'cancelled'
export type Job = {
  id: number
  type: string
  status: JobStatus
  progress: string | null
  result: any
  error: string | null
  attempts: number
  max_attempts: number
  payload: Record<string, any>
  created_at: string
  updated_at: number
}

export type ModelOption = { key: string; model: string; label: string }

export type FeedVideo = {
  video_id: string
  title: string
  channel_title: string
  thumbnail: string
  published_at: string
  status: JobStatus | null
}
export type Feed = { videos: FeedVideo[]; fetched_at: number | null; refresh_job_id: number | null; refresh_error?: string | null }

export type RagSession = { id: number; title: string; created_at: string }
export type RagMessage = { query: string; response: string; created_at?: string; citations?: Citation[] }
export type Citation = { source_type: string; source_id: number; title: string; excerpt: string; url: string | null; date: string | null }

export type WikiEntity = { id: number; name: string; entity_type: string; description: string | null; mention_count: number; last_mentioned: string | null }
export type Claim = {
  id: number
  claim_text: string
  claim_type: string
  sentiment: string
  channel_title: string | null
  source_date: string | null
  insight_id: number
  insight_title: string | null
  video_url: string | null
  related_entity_names?: string | null
}
export type EntityDetail = WikiEntity & {
  aliases: string[]
  insights: { id: number; title: string | null; channel_title: string | null; published_at: string | null; video_url: string | null; relevance: string }[]
  related_entities: { id: number; name: string; entity_type: string }[]
  stocks: { id: number; symbol: string; name: string }[]
  claims: Claim[]
}
export type ChannelSummary = {
  channel_title: string
  insight_count: number
  recent_topics: { name: string; cnt: number }[]
  sentiment_distribution: Record<string, number>
  recent_claims: { claim_text: string; claim_type: string; sentiment: string; source_date: string | null }[]
}
export type WikiStats = { total: number; completed: number; failed: number; pending: number; outdated: number }

export type StockType = 'DAILY' | 'CONSENSUS'
export type Stock = { id: number; symbol: string; name: string; market: string | null; created_at: string; group_id: number | null; group_name: string | null; last_date: string | null; data_count: number }
export type StockGroup = { id: number; name: string }
export type Price = { date: string; open_price: number; high_price: number; low_price: number; close_price: number; volume: number; market_cap: number | null }
export type ConsensusRow = { stock_id: number; symbol: string; name: string; y2026: number | null; y2027: number | null; y2028: number | null; updated_at: string | null }
export type SearchResult = { symbol: string; name: string; market: string }

export type Newspaper = { id: number; title: string; target_period: string; content: string; created_at: string }
export type SummaryData = {
  channels: string[]
  items: { id: number; title: string | null; channel_title: string | null; published_at: string | null; text: string }[]
  full_text: string
}
