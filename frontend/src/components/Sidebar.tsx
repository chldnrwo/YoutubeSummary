import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, matchPath, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import {
  qk, useCounts, useMe, useDeleteInsight, useFactsheet, useInsightList, useMarkAllRead, useMarkRead, useRagSessions,
} from '../api/hooks'
import type { Bucket, InsightListItem } from '../api/types'
import { useToast } from '../lib/jobs'

function InsightRow({ item, currentId }: { item: InsightListItem; currentId: number | null }) {
  const navigate = useNavigate()
  const markRead = useMarkRead()
  const del = useDeleteInsight()
  const title = item.title || `영상 ${item.video_id.slice(0, 8)}...`
  const icon = currentId === item.id ? '👉' : item.is_read ? '✅' : '💾'
  return (
    <li className={`side-item ${currentId === item.id ? 'active' : ''}`}>
      <button
        className="side-link"
        title={title}
        onClick={() => {
          navigate(`/insights/${item.id}`)
          if (!item.is_read) markRead.mutate(item.id)
        }}
      >
        <span className="side-icon">{icon}</span>
        <span className="ellipsis">{title}</span>
      </button>
      <button
        className="icon-btn"
        aria-label="삭제"
        title="삭제"
        onClick={() => {
          if (confirm(`'${title}' 분석을 삭제할까요?`)) {
            del.mutate(item.id)
            if (currentId === item.id) navigate('/')
          }
        }}
      >
        🗑️
      </button>
    </li>
  )
}

function BucketList({ bucket, label, count, currentId, defaultOpen }: {
  bucket: Bucket; label: string; count: number; currentId: number | null; defaultOpen: boolean
}) {
  const [open, setOpen] = useState(defaultOpen)
  const q = useInsightList(bucket, open && count > 0)
  if (!count) return null
  const items = q.data?.pages.flatMap((p) => p.items) ?? []
  return (
    <details open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)} className="bucket">
      <summary><strong>{label}</strong> <span className="muted">({count}개)</span></summary>
      {q.isLoading && <div className="skeleton-list">{Array.from({ length: 5 }, (_, i) => <div key={i} className="skeleton-line" />)}</div>}
      <ul className="side-list">
        {items.map((it) => <InsightRow key={it.id} item={it} currentId={currentId} />)}
      </ul>
      {q.hasNextPage && (
        <button className="btn btn-ghost btn-block" disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()}>
          {q.isFetchingNextPage ? '불러오는 중…' : `더 보기 (${items.length}/${count})`}
        </button>
      )}
    </details>
  )
}

function InsightSidebar() {
  const loc = useLocation()
  const m = matchPath('/insights/:id', loc.pathname)
  const currentId = m?.params.id ? Number(m.params.id) : null
  const counts = useCounts()
  const qc = useQueryClient()
  const markAll = useMarkAllRead()
  const c = counts.data
  return (
    <>
      <div className="side-header">
        <h2>📚 저장된 분석</h2>
        <div className="row-gap">
          <button className="icon-btn" title="모두 읽음 처리" onClick={() => markAll.mutate()}>✅</button>
          <button className="icon-btn" title="분석 목록 새로고침" onClick={() => qc.invalidateQueries({ queryKey: ['insights'] })}>🔄</button>
        </div>
      </div>
      {counts.isLoading && <div className="skeleton-list">{Array.from({ length: 8 }, (_, i) => <div key={i} className="skeleton-line" />)}</div>}
      {c && c.today + c.week + c.past === 0 && <p className="muted">저장된 분석이 없습니다.</p>}
      {c && (
        <>
          <BucketList bucket="today" label="🔹 오늘 분석" count={c.today} currentId={currentId} defaultOpen />
          <BucketList bucket="week" label="🔸 금주 분석" count={c.week} currentId={currentId} defaultOpen={false} />
          <BucketList bucket="past" label="📂 과거 분석" count={c.past} currentId={currentId} defaultOpen={false} />
        </>
      )}
    </>
  )
}

function RagSidebar() {
  const sessions = useRagSessions()
  const navigate = useNavigate()
  const loc = useLocation()
  const m = matchPath('/rag/:sessionId', loc.pathname)
  const qc = useQueryClient()
  const current = m?.params.sessionId ? Number(m.params.sessionId) : null
  return (
    <>
      <div className="side-header"><h2>💬 대화 세션</h2></div>
      <button className="btn btn-block" onClick={() => navigate('/rag')}>➕ 새 대화 시작</button>
      {sessions.data?.length === 0 && <p className="muted">아직 대화 기록이 없습니다.</p>}
      <ul className="side-list">
        {sessions.data?.map((s) => (
          <li key={s.id} className={`side-item ${current === s.id ? 'active' : ''}`}>
            <Link className="side-link" to={`/rag/${s.id}`} title={s.title}>
              <span className="ellipsis">{current === s.id ? `💬 ${s.title}` : s.title}</span>
            </Link>
            <button
              className="icon-btn"
              title="세션 삭제"
              onClick={async () => {
                await api(`/api/rag/sessions/${s.id}`, { method: 'DELETE' })
                qc.invalidateQueries({ queryKey: qk.ragSessions })
                if (current === s.id) navigate('/rag')
              }}
            >
              🗑️
            </button>
          </li>
        ))}
      </ul>
    </>
  )
}

export function FactsheetEditor({ isAdmin = true }: { isAdmin?: boolean }) {
  const [open, setOpen] = useState(false)
  const fs = useFactsheet(open)
  const [draft, setDraft] = useState<string | null>(null)
  const { toast } = useToast()
  const qc = useQueryClient()
  return (
    <details className="factsheet" onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>📋 주요 인물 팩트시트</summary>
      <p className="muted small">요약 시 LLM이 참고하는 인물 정보입니다. 인사 변경 시 수정하세요.</p>
      <textarea
        rows={8}
        value={draft ?? fs.data?.content ?? ''}
        onChange={(e) => setDraft(e.target.value)}
        disabled={!fs.data || !isAdmin}
        readOnly={!isAdmin}
      />
      {!isAdmin && <p className="muted small">전역 설정이라 관리자만 수정할 수 있습니다.</p>}
      <button
        className="btn btn-block"
        hidden={!isAdmin}
        disabled={draft === null}
        onClick={async () => {
          await api('/api/settings/factsheet', { method: 'PUT', body: { content: draft } })
          await qc.invalidateQueries({ queryKey: ['factsheet'] })
          setDraft(null)
          toast({ kind: 'success', text: '✅ 팩트시트 저장 완료' })
        }}
      >
        💾 저장
      </button>
    </details>
  )
}

export default function Sidebar({ children }: { children?: React.ReactNode }) {
  const loc = useLocation()
  const me = useMe()
  return (
    <aside className="sidebar">
      {children}
      <FactsheetEditor isAdmin={!!me.data?.user?.is_admin} />
      <hr />
      {loc.pathname.startsWith('/rag') ? <RagSidebar /> : <InsightSidebar />}
    </aside>
  )
}
