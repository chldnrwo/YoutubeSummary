import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

/** 분석 본문 렌더링 (원문 HTML은 렌더링하지 않음 — XSS 방지) */
export default function Markdown({ children }: { children: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{ a: ({ node: _n, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" /> }}
      >
        {children}
      </ReactMarkdown>
    </div>
  )
}
