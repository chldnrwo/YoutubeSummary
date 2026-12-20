import { lazy, Suspense, useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { NavLink, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { api, onUnauthorized } from './api/client'
import { qk, useMe } from './api/hooks'
import ErrorBoundary from './components/ErrorBoundary'
import Sidebar from './components/Sidebar'
import { JobsProvider } from './lib/jobs'
import Login from './pages/Login'
import UrlAnalysis from './pages/UrlAnalysis'

// 화면별 코드 분할: 첫 화면(URL 분석) 외에는 필요할 때 로드, 메뉴에 마우스를 올리면 미리 로드
const loaders = {
  feed: () => import('./pages/Feed'),
  wiki: () => import('./pages/Wiki'),
  stocks: () => import('./pages/Stocks'),
  market: () => import('./pages/Market'),
  consensus: () => import('./pages/Consensus'),
  newspapers: () => import('./pages/Newspapers'),
  summary: () => import('./pages/Summary'),
  rag: () => import('./pages/Rag'),
  insight: () => import('./pages/InsightDetail'),
}
const Feed = lazy(loaders.feed)
const Wiki = lazy(loaders.wiki)
const Stocks = lazy(loaders.stocks)
const Market = lazy(loaders.market)
const Consensus = lazy(loaders.consensus)
const Newspapers = lazy(loaders.newspapers)
const Summary = lazy(loaders.summary)
const Rag = lazy(loaders.rag)
const InsightDetail = lazy(loaders.insight)

const MENUS: { to: string; label: string; load?: () => Promise<unknown> }[] = [
  { to: '/', label: '🔗 URL 분석' },
  { to: '/feed', label: '📺 구독 피드', load: loaders.feed },
  { to: '/wiki', label: '📖 위키', load: loaders.wiki },
  { to: '/stocks', label: '📈 주식 데이터', load: loaders.stocks },
  { to: '/consensus', label: '📊 컨센서스 분석', load: loaders.consensus },
  { to: '/newspapers', label: '📰 내 신문', load: loaders.newspapers },
  { to: '/summary', label: '📋 요약 데이터', load: loaders.summary },
  { to: '/rag', label: '💬 RAG 챗봇', load: loaders.rag },
]
const ADMIN_MENUS: typeof MENUS = [{ to: '/market', label: '💹 시세 현황', load: loaders.market }]

function PageFallback() {
  return (
    <div className="page">
      <div className="skeleton-title" />
      {Array.from({ length: 6 }, (_, i) => <div key={i} className="skeleton-line" />)}
    </div>
  )
}

function Shell({ name, image, isAdmin }: { name: string | null; image: string | null; isAdmin: boolean }) {
  const menus = isAdmin ? [...MENUS, ...ADMIN_MENUS] : MENUS
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [menuOpen, setMenuOpen] = useState(false)
  const loc = useLocation()
  useEffect(() => { setMenuOpen(false) }, [loc.pathname])
  // 첫 화면이 그려진 뒤 유휴 시간에 나머지 화면 코드를 미리 받아 둠
  useEffect(() => {
    const t = setTimeout(() => Object.values(loaders).forEach((l) => l()), 1500)
    return () => clearTimeout(t)
  }, [])

  return (
    <div className={`app ${menuOpen ? 'side-open' : ''}`}>
      <header className="topbar">
        <button className="icon-btn mobile-only" aria-label="사이드바" onClick={() => setMenuOpen((v) => !v)}>☰</button>
        <NavLink to="/" className="brand">🔍 <span className="brand-text">Insight Pipeline</span></NavLink>
        <span className="page-name mobile-only ellipsis">{menus.find((m) => (m.to === '/' ? loc.pathname === '/' : loc.pathname.startsWith(m.to)))?.label.replace(/^\S+\s/, '') ?? ''}</span>
        <nav className="menus" aria-label="메뉴">
          {menus.map((m) => (
            <NavLink key={m.to} to={m.to} end={m.to === '/'} onMouseEnter={() => m.load?.()} onFocus={() => m.load?.()}
              className={({ isActive }) => `menu ${isActive ? 'active' : ''}`}>
              {m.label}
            </NavLink>
          ))}
        </nav>
        <div className="profile">
          {image && <img src={image} alt="" width={28} height={28} />}
          <span className="ellipsis">👤 {name}</span>
          <button
            className="icon-btn"
            title="로그아웃"
            onClick={async () => {
              await api('/api/auth/logout', { method: 'POST' })
              qc.clear()
              navigate('/')
              qc.invalidateQueries({ queryKey: qk.me })
            }}
          >
            🚨
          </button>
        </div>
      </header>
      <div className="backdrop" onClick={() => setMenuOpen(false)} />
      <Sidebar>
        <nav className="drawer-menus" aria-label="모바일 메뉴">
          {menus.map((m) => (
            <NavLink key={m.to} to={m.to} end={m.to === '/'} className={({ isActive }) => `drawer-menu ${isActive ? 'active' : ''}`}>
              {m.label}
            </NavLink>
          ))}
          <hr />
        </nav>
      </Sidebar>
      <main className="main">
        <ErrorBoundary resetKey={loc.pathname}>
        <Suspense fallback={<PageFallback />}>
          <Routes>
            <Route path="/" element={<UrlAnalysis />} />
            <Route path="/insights/:id" element={<InsightDetail />} />
            <Route path="/feed" element={<Feed />} />
            <Route path="/wiki" element={<Wiki />} />
            <Route path="/wiki/entity/:id" element={<Wiki />} />
            <Route path="/stocks" element={<Stocks />} />
            {isAdmin && <Route path="/market" element={<Market />} />}
            <Route path="/consensus" element={<Consensus />} />
            <Route path="/newspapers" element={<Newspapers />} />
            <Route path="/summary" element={<Summary />} />
            <Route path="/rag" element={<Rag />} />
            <Route path="/rag/:sessionId" element={<Rag />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </Suspense>
        </ErrorBoundary>
      </main>
    </div>
  )
}

export default function App() {
  const qc = useQueryClient()
  const me = useMe()
  useEffect(() => onUnauthorized(() => qc.setQueryData(qk.me, { authenticated: false })), [qc])

  if (me.isLoading) return <div className="boot"><span className="spinner" /></div>
  const authed = !!me.data?.authenticated && !!me.data.user
  return (
    <JobsProvider enabled={authed}>
      {authed ? <Shell name={me.data!.user!.name} image={me.data!.user!.profile_image} isAdmin={!!me.data!.user!.is_admin} /> : <Login devLogin={!!me.data?.dev_login} />}
    </JobsProvider>
  )
}
