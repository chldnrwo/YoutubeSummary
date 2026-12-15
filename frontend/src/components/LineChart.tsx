// 의존성 없는 경량 SVG 선 차트 (시세 추이용)
type Point = { x: string; y: number }

export default function LineChart({ points, label, height = 180 }: { points: Point[]; label: string; height?: number }) {
  if (points.length < 2) return null
  const W = 800
  const pad = { l: 56, r: 12, t: 12, b: 24 }
  const ys = points.map((p) => p.y)
  const min = Math.min(...ys)
  const max = Math.max(...ys)
  const span = max - min || 1
  const sx = (i: number) => pad.l + (i / (points.length - 1)) * (W - pad.l - pad.r)
  const sy = (v: number) => pad.t + (1 - (v - min) / span) * (height - pad.t - pad.b)
  const d = points.map((p, i) => `${i ? 'L' : 'M'}${sx(i).toFixed(1)},${sy(p.y).toFixed(1)}`).join('')
  const ticks = [min, min + span / 2, max]
  return (
    <figure className="chart">
      <svg viewBox={`0 0 ${W} ${height}`} role="img" aria-label={`${label} 추이`} preserveAspectRatio="none">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={pad.l} x2={W - pad.r} y1={sy(t)} y2={sy(t)} className="chart-grid" />
            <text x={pad.l - 6} y={sy(t) + 4} textAnchor="end" className="chart-label">{Math.round(t).toLocaleString('ko-KR')}</text>
          </g>
        ))}
        <path d={d} className="chart-line" fill="none" />
        <text x={pad.l} y={height - 6} className="chart-label">{points[0].x}</text>
        <text x={W - pad.r} y={height - 6} textAnchor="end" className="chart-label">{points[points.length - 1].x}</text>
      </svg>
      <figcaption className="muted small">{label} 추이 ({points.length}일)</figcaption>
    </figure>
  )
}
