import { lazy, Suspense } from 'react'

// 마크다운 렌더러(약 50KB gzip)는 본문을 처음 표시할 때 로드 → 첫 화면 번들에서 제외
const Markdown = lazy(() => import('./Markdown'))

export default function LazyMarkdown({ children }: { children: string }) {
  return (
    <Suspense fallback={<div className="pre-wrap">{children}</div>}>
      <Markdown>{children}</Markdown>
    </Suspense>
  )
}
