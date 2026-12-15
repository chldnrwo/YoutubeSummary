import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { qk } from '../api/hooks'

/**
 * 로그인 화면 + OAuth 콜백 처리
 * Google은 사이트 루트(/?code&state)로 돌아오므로, 여기서 code·state를 API로 넘기고 URL을 정리합니다.
 */
export default function Login({ devLogin }: { devLogin: boolean }) {
  const qc = useQueryClient()
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const handled = useRef(false)

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const code = params.get('code')
    const state = params.get('state')
    if (!code || !state || handled.current) return
    handled.current = true
    setBusy(true)
    window.history.replaceState({}, '', window.location.pathname)
    api('/api/auth/callback', { method: 'POST', body: { code, state } })
      .then(() => qc.invalidateQueries({ queryKey: qk.me }))
      .catch((e) => setError(e.message))
      .finally(() => setBusy(false))
  }, [qc])

  const login = async () => {
    setBusy(true)
    setError(null)
    try {
      const { url } = await api<{ url: string }>('/api/auth/login')
      window.location.assign(url)
    } catch (e: any) {
      setError(e.message)
      setBusy(false)
    }
  }

  return (
    <div className="login">
      <div className="login-card">
        <h1>🔍 Insight Pipeline</h1>
        <p className="muted">YouTube 영상을 심층 분석하여 핵심 지식을 추출합니다.</p>
        <hr />
        <button className="btn btn-primary btn-lg" onClick={login} disabled={busy}>
          {busy ? <span className="spinner" /> : '🔐'} Google 계정으로 로그인
        </button>
        {devLogin && (
          <button
            className="btn btn-ghost"
            disabled={busy}
            onClick={async () => {
              await api('/api/auth/dev-login', { method: 'POST', body: { user_id: 1 } })
              qc.invalidateQueries({ queryKey: qk.me })
            }}
          >
            🧪 개발용 로그인 (user 1)
          </button>
        )}
        {error && <p className="error-text">{error}</p>}
      </div>
    </div>
  )
}
