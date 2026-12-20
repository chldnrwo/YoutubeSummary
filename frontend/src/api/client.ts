// API 클라이언트: 같은 출처 쿠키 세션 + double-submit CSRF 헤더
export class ApiError extends Error {
  constructor(public status: number, message: string, public detail?: { code?: string; insight_id?: number } | null) {
    super(message)
  }
}

let unauthorizedHandler: (() => void) | null = null
export function onUnauthorized(fn: () => void): () => void {
  unauthorizedHandler = fn
  return () => {
    if (unauthorizedHandler === fn) unauthorizedHandler = null
  }
}

export function csrfToken(): string {
  const m = document.cookie.split('; ').find((c) => c.startsWith('csrf_token='))
  return m ? decodeURIComponent(m.slice('csrf_token='.length)) : ''
}

type Opts = { method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'; body?: unknown; signal?: AbortSignal }

async function toError(res: Response): Promise<ApiError> {
  let msg = res.statusText || '요청에 실패했습니다.'
  let detail: ApiError['detail'] = null
  try {
    const j = await res.json()
    if (typeof j.detail === 'string') msg = j.detail
    else if (Array.isArray(j.detail)) msg = j.detail.map((d: { msg?: string }) => d.msg).join(', ')
    else if (j.detail && typeof j.detail === 'object') {
      detail = j.detail
      if (typeof j.detail.message === 'string') msg = j.detail.message
    }
  } catch {
    /* 본문 없음 */
  }
  return new ApiError(res.status, msg, detail)
}

export async function api<T>(path: string, opts: Opts = {}): Promise<T> {
  const method = opts.method ?? 'GET'
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json'
  if (method !== 'GET') headers['X-CSRF-Token'] = csrfToken()
  const res = await fetch(path, {
    method,
    headers,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    credentials: 'same-origin',
    signal: opts.signal,
  })
  if (res.status === 401) {
    unauthorizedHandler?.()
    throw new ApiError(401, '로그인이 필요합니다.')
  }
  if (!res.ok) throw await toError(res)
  return (await res.json()) as T
}

export type SSEMessage = { event: string; data: any }

/** POST 요청의 text/event-stream 응답을 이벤트 단위로 읽음 (EventSource는 POST 미지원) */
export async function* postSSE(path: string, body: unknown, signal?: AbortSignal): AsyncGenerator<SSEMessage> {
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken(), Accept: 'text/event-stream' },
    body: JSON.stringify(body),
    credentials: 'same-origin',
    signal,
  })
  if (res.status === 401) {
    unauthorizedHandler?.()
    throw new ApiError(401, '로그인이 필요합니다.')
  }
  if (!res.ok || !res.body) throw await toError(res)
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      yield* parseBlock(block)
    }
  }
  if (buf.trim()) yield* parseBlock(buf)
}

export function* parseBlock(block: string): Generator<SSEMessage> {
  let event = 'message'
  const data: string[] = []
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''))
  }
  if (data.length) yield { event, data: JSON.parse(data.join('\n')) }
}
