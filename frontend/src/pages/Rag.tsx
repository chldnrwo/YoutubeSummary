import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useNavigate, useParams } from 'react-router-dom'
import { api, postSSE } from '../api/client'
import { qk, useRagMessages } from '../api/hooks'
import type { Citation } from '../api/types'
import { useToast } from '../lib/jobs'

type Msg = { query: string; response: string; citations?: Citation[]; log?: unknown; stage?: string; error?: string; pending?: boolean }

const PERIODS = [['', '전체'], ['7d', '최근 7일'], ['14d', '최근 14일'], ['30d', '최근 30일']] as const
const CATEGORIES = ['전체', '경제', 'IT', '문화', '그 외']

export default function Rag() {
  const params = useParams()
  const sessionId = params.sessionId ? Number(params.sessionId) : null
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { toast } = useToast()
  const history = useRagMessages(sessionId)
  const [msgs, setMsgs] = useState<Msg[]>([])
  const [input, setInput] = useState('')
  const [period, setPeriod] = useState('')
  const [category, setCategory] = useState('전체')
  const [busy, setBusy] = useState(false)
  const abort = useRef<AbortController | null>(null)
  const bottom = useRef<HTMLDivElement>(null)
  const justCreated = useRef<number | null>(null)

  // 세션 전환 시 기록 로드 (방금 만든 세션은 화면 상태 유지)
  useEffect(() => {
    if (sessionId && justCreated.current === sessionId) return
    setMsgs(sessionId ? (history.data ?? []).map((m) => ({ query: m.query, response: m.response, citations: m.citations })) : [])
  }, [sessionId, history.data])
  // 화면을 떠나도 요청은 끊지 않는다: 서버가 답변·인용을 끝까지 만들어 저장하므로, 돌아오면 대화 기록에 나타난다 (L3).
  // 언마운트 후에는 상태 갱신만 무시.
  const alive = useRef(true)
  useEffect(() => () => { alive.current = false; qc.invalidateQueries({ queryKey: ['rag'] }) }, [qc])
  useEffect(() => { bottom.current?.scrollIntoView({ block: 'end' }) }, [msgs])

  const update = (fn: (m: Msg) => Msg) => setMsgs((ms) => [...ms.slice(0, -1), fn(ms[ms.length - 1])])

  const ask = async (e: React.FormEvent) => {
    e.preventDefault()
    const q = input.trim()
    if (!q || busy) return
    setInput('')
    setBusy(true)
    setMsgs((ms) => [...ms, { query: q, response: '', pending: true, stage: 'search' }])
    abort.current = new AbortController()
    try {
      const body = { query: q, session_id: sessionId, category: category === '전체' ? null : category, period: period || null }
      for await (const ev of postSSE('/api/rag/ask', body, abort.current.signal)) {
        if (!alive.current) continue // 화면을 떠난 뒤에는 읽기만 하고 화면·라우팅은 건드리지 않음
        if (ev.event === 'stage') update((m) => ({ ...m, stage: ev.data.stage }))
        else if (ev.event === 'delta') update((m) => ({ ...m, response: m.response + ev.data.text }))
        else if (ev.event === 'error') update((m) => ({ ...m, pending: false, error: ev.data.message }))
        else if (ev.event === 'done') {
          update((m) => ({ ...m, pending: false, response: ev.data.answer, citations: ev.data.citations, log: ev.data.retrieval_log }))
          qc.invalidateQueries({ queryKey: qk.ragSessions })
          if (!sessionId) {
            justCreated.current = ev.data.session_id
            navigate(`/rag/${ev.data.session_id}`, { replace: true })
          } else {
            qc.invalidateQueries({ queryKey: qk.ragMessages(sessionId) })
          }
        }
      }
    } catch (err: any) {
      if (err.name !== 'AbortError') update((m) => ({ ...m, pending: false, error: `RAG 검색/답변 중 오류가 발생했습니다: ${err.message}` }))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page rag">
      <h1>💬 내 지식베이스 챗봇 (RAG)</h1>
      <p className="muted">지금까지 분석한 영상들의 내용을 바탕으로 무엇이든 물어보세요!</p>
      <details className="card">
        <summary>🔧 검색 필터 및 설정</summary>
        <div className="row-gap wrap">
          <label>📅 기간 필터 <select value={period} onChange={(e) => setPeriod(e.target.value)}>
            {PERIODS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select></label>
          <label>🏷️ 카테고리 필터 <select value={category} onChange={(e) => setCategory(e.target.value)}>
            {CATEGORIES.map((c) => <option key={c}>{c}</option>)}
          </select></label>
          <button
            className="btn"
            disabled={busy}
            onClick={async () => {
              if (sessionId) {
                await api(`/api/rag/sessions/${sessionId}/messages`, { method: 'DELETE' })
                qc.invalidateQueries({ queryKey: qk.ragMessages(sessionId) })
              }
              setMsgs([])
              toast({ kind: 'info', text: '현재 대화 기록이 초기화되었습니다. 🗑️' })
            }}
          >
            🗑️ 현재 대화 비우기
          </button>
        </div>
      </details>

      <div className="chat">
        {history.isLoading && <div className="skeleton-block" />}
        {msgs.map((m, i) => (
          <div key={i} className="turn">
            <div className="bubble user">{m.query}</div>
            <div className="bubble assistant">
              {m.pending && !m.response && (
                <span className="muted"><span className="spinner" /> {m.stage === 'answer' ? '답변 작성 중…' : '지식베이스 검색 및 답변 생성 중 (Agentic RAG)…'}</span>
              )}
              <div className="pre-wrap">{m.response}</div>
              {m.error && <p className="error-text">{m.error}</p>}
              {!!m.citations?.length && (
                <div className="citations">
                  <hr />
                  <strong>📑 참고 자료 (근거)</strong>
                  {m.citations.map((c, j) => (
                    <div key={j} className="citation">
                      <strong>[{j + 1}] {c.title}{c.date ? ` (${c.date})` : ''}</strong>
                      {c.url && <> <a href={c.url} target="_blank" rel="noopener noreferrer">📎 원본</a></>}
                      <blockquote>{c.excerpt}</blockquote>
                    </div>
                  ))}
                </div>
              )}
              {m.log != null && (
                <details><summary>🛠️ RAG 검색 로그 보기</summary><pre className="log">{JSON.stringify(m.log, null, 2)}</pre></details>
              )}
            </div>
          </div>
        ))}
        <div ref={bottom} />
      </div>
      <form className="chat-input" onSubmit={ask}>
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="질문을 입력하세요 (예: 최근 경제 영상들의 공통 메시지를 정리해줘)..."
          aria-label="질문"
          disabled={busy}
        />
        <button className="btn btn-primary" disabled={busy || !input.trim()}>보내기</button>
      </form>
    </div>
  )
}
