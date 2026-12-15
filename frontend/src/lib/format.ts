export const date10 = (s?: string | null) => (s ? s.slice(0, 10) : '')

export function download(filename: string, content: string, mime = 'text/plain') {
  const blob = new Blob([content], { type: `${mime};charset=utf-8` })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const num = (v: number | null | undefined) => (v == null ? '-' : Math.round(v).toLocaleString('ko-KR'))

/** 컨센서스 금액 표시 (레거시 fmt_val: 억원 단위, 1만억 이상은 조) */
export function fmtEok(v: number | null | undefined): string {
  if (v == null) return '-'
  const n = Number(v)
  if (Math.abs(n) >= 10000) return `${(n / 10000).toLocaleString('ko-KR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}조`
  return `${Math.round(n).toLocaleString('ko-KR')}억`
}

/** 레거시 calc_yoy */
export function yoy(cur: number | null, prev: number | null): string {
  if (cur == null || prev == null || prev === 0) return '-'
  const rate = ((cur - prev) / Math.abs(prev)) * 100
  return `${rate > 0 ? '+' : ''}${rate.toFixed(1)}%`
}

export const yoyValue = (cur: number | null, prev: number | null) =>
  cur != null && prev != null && prev !== 0 ? (cur - prev) / Math.abs(prev) : -999999

export const SENTIMENT_EMOJI: Record<string, string> = { BULLISH: '🟢', BEARISH: '🔴', NEUTRAL: '🟡' }
export const TYPE_EMOJI: Record<string, string> = { COMPANY: '🏢', PERSON: '👤', TOPIC: '📌' }
export const TYPE_LABEL: Record<string, string> = { COMPANY: '기업', PERSON: '인물', TOPIC: '주제' }
