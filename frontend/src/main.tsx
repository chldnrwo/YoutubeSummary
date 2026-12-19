import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import { ApiError } from './api/client'
import { extractSharedUrl, PENDING_SHARE_KEY } from './lib/instagram'
import './styles/app.css'

// 공유(Android 공유 시트·iOS 단축어)로 열린 경우: URL을 보관하고 주소창 쿼리를 정리.
// 로그인(OAuth 리다이렉트)을 거쳐도 URL 분석 화면이 보관분을 꺼내 입력칸에 채운다. 자동 분석 시작은 하지 않음.
const sharedUrl = extractSharedUrl(new URLSearchParams(location.search))
if (sharedUrl) {
  localStorage.setItem(PENDING_SHARE_KEY, sharedUrl)
  history.replaceState(null, '', location.pathname)
}

if ('serviceWorker' in navigator && location.protocol === 'https:') {
  window.addEventListener('load', () => { navigator.serviceWorker.register('/sw.js').catch(() => {}) })
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,          // 메뉴를 오가도 30초간은 캐시로 즉시 표시
      gcTime: 10 * 60_000,
      refetchOnWindowFocus: false,
      retry: (n, e) => !(e instanceof ApiError && e.status < 500) && n < 2,
    },
  },
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
)
