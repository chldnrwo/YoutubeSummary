import { Component, type ReactNode } from 'react'

/** 한 화면의 렌더 오류가 앱 전체를 비우지 않도록 화면 단위로 격리 (경로가 바뀌면 초기화) */
export default class ErrorBoundary extends Component<{ resetKey: string; children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }
  static getDerivedStateFromError(error: Error) {
    return { error }
  }
  componentDidUpdate(prev: { resetKey: string }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null })
  }
  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="page">
        <p className="error-text">화면을 표시하는 중 오류가 발생했습니다: {this.state.error.message}</p>
        <button className="btn" onClick={() => this.setState({ error: null })}>다시 시도</button>
      </div>
    )
  }
}
