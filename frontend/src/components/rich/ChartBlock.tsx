/**
 * 纯 React SVG 图表渲染器：不引入图表库，离线可用。
 * 支持折线 / 柱状 / 饼图 / 散点、多系列、图例与悬停 Tooltip。
 * 数据已经在 blocks.ts 校验过；这里只做布局计算与渲染。
 */
import { memo, useMemo, useState } from 'react'
import type { ChartSpec } from './blocks'

const W = 640
const H = 320
const PAD = { l: 56, r: 20, t: 20, b: 48 }
const PLOT_W = W - PAD.l - PAD.r
const PLOT_H = H - PAD.t - PAD.b
const COLORS = [
  'var(--color-accent, #0369a1)',
  '#d97706',
  '#059669',
  '#7c3aed',
  '#db2777',
  '#0891b2',
  '#65a30d',
  '#ea580c',
]

interface Tooltip {
  x: number
  y: number
  text: string
}

function colorAt(index: number): string {
  return COLORS[index % COLORS.length]
}

function niceRange(values: number[], zeroBased: boolean): [number, number] {
  let min = Math.min(...values)
  let max = Math.max(...values)
  if (zeroBased) {
    min = Math.min(0, min)
    max = Math.max(0, max)
  }
  if (min === max) {
    const pad = Math.abs(min || 1) * 0.5
    min -= pad
    max += pad
  }
  const span = max - min
  return [min - span * 0.08, max + span * 0.08]
}

function ticks(lo: number, hi: number, count = 5): number[] {
  const step = (hi - lo) / count
  return Array.from({ length: count + 1 }, (_, i) => lo + step * i)
}

function formatNumber(value: number): string {
  if (Math.abs(value) >= 10000) return value.toFixed(0)
  if (Number.isInteger(value)) return String(value)
  return Number(value.toFixed(2)).toString()
}

function shortLabel(value: string, limit = 10): string {
  return value.length > limit ? `${value.slice(0, limit - 1)}…` : value
}

export const ChartBlock = memo(function ChartBlock({ spec }: { spec: ChartSpec }) {
  const [tip, setTip] = useState<Tooltip | null>(null)
  const title = spec.title ?? ''
  const chart = useMemo(() => {
    if (spec.type === 'pie') return pieChart(spec.data)
    if (spec.type === 'scatter') return scatterChart(spec.series, spec.xLabel, spec.yLabel)
    return cartesianChart(spec.type, spec.x, spec.series, spec.xLabel, spec.yLabel)
  }, [spec])
  const legend = spec.type === 'pie'
    ? spec.data.map(item => `${item.label}  ${formatNumber(item.value)}`)
    : chart.legend

  return (
    <figure className="rich-block rich-chart" data-rich-block="chart">
      {title && <figcaption className="rich-block-title">{title}</figcaption>}
      <div className="rich-chart-scroll">
        <div className="rich-chart-canvas">
          <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title || '图表'}>
            {chart.body}
          </svg>
          {tip && (
            <div
              className="rich-chart-tooltip"
              role="status"
              style={{ left: `${(tip.x / W) * 100}%`, top: `${(tip.y / H) * 100}%` }}
            >
              {tip.text}
            </div>
          )}
        </div>
      </div>
      {legend.length > 0 && (
        <ul className="rich-chart-legend" aria-label="图例">
          {legend.map((item, index) => (
            <li key={`${item}-${index}`}>
              <span className="rich-chart-swatch" style={{ background: colorAt(index) }} aria-hidden="true" />
              {item}
            </li>
          ))}
        </ul>
      )}
    </figure>
  )

  function pieChart(data: Array<{ label: string; value: number }>) {
    const total = data.reduce((sum, item) => sum + item.value, 0)
    const cx = 190
    const cy = 160
    const r = 112
    let angle = -Math.PI / 2
    const slices = data.map((item, index) => {
      const sweep = (item.value / total) * Math.PI * 2
      const start = angle
      const end = angle + sweep
      angle = end
      const percent = ((item.value / total) * 100).toFixed(1)
      if (sweep >= Math.PI * 2 - 1e-6) {
        return (
          <circle
            key={item.label}
            cx={cx}
            cy={cy}
            r={r}
            fill={colorAt(index)}
            onMouseEnter={() => setTip({ x: cx, y: cy, text: `${item.label}：${formatNumber(item.value)}（${percent}%）` })}
            onMouseLeave={() => setTip(null)}
          />
        )
      }
      const x1 = cx + r * Math.cos(start)
      const y1 = cy + r * Math.sin(start)
      const x2 = cx + r * Math.cos(end)
      const y2 = cy + r * Math.sin(end)
      const large = sweep > Math.PI ? 1 : 0
      const d = `M ${cx} ${cy} L ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)} Z`
      return (
        <path
          key={item.label}
          d={d}
          fill={colorAt(index)}
          stroke="var(--color-bg-elevated, #fff)"
          strokeWidth={2}
          onMouseEnter={() => setTip({ x: cx, y: cy - 40, text: `${item.label}：${formatNumber(item.value)}（${percent}%）` })}
          onMouseLeave={() => setTip(null)}
        />
      )
    })
    return {
      legend: [] as string[],
      body: (
        <g>
          {slices}
          <text x={cx} y={cy + 4} textAnchor="middle" className="rich-chart-total">
            {formatNumber(total)}
          </text>
        </g>
      ),
    }
  }

  function cartesianChart(
    type: 'line' | 'bar',
    xLabels: string[],
    series: Array<{ name: string; data: number[] }>,
    xLabel?: string,
    yLabel?: string,
  ) {
    const values = series.flatMap(item => item.data)
    const [lo, hi] = niceRange(values, type === 'bar')
    const yTicks = ticks(lo, hi)
    const n = xLabels.length
    const band = PLOT_W / n
    const xPos = (i: number) => PAD.l + band * (i + 0.5)
    const yPos = (v: number) => PAD.t + PLOT_H * (1 - (v - lo) / (hi - lo))
    const zeroY = yPos(0)
    const labelEvery = Math.max(1, Math.ceil(n / 8))

    return {
      legend: series.map(item => item.name),
      body: (
        <g>
          {yTicks.map((tick, i) => (
            <g key={`grid-${i}`}>
              <line
                x1={PAD.l}
                x2={W - PAD.r}
                y1={yPos(tick)}
                y2={yPos(tick)}
                stroke="currentColor"
                strokeOpacity={0.12}
              />
              <text x={PAD.l - 8} y={yPos(tick) + 4} textAnchor="end" className="rich-chart-axis">
                {formatNumber(tick)}
              </text>
            </g>
          ))}
          <line
            x1={PAD.l}
            x2={W - PAD.r}
            y1={PAD.t + PLOT_H}
            y2={PAD.t + PLOT_H}
            stroke="currentColor"
            strokeOpacity={0.35}
          />
          {type === 'line' &&
            series.map((item, si) => (
              <g key={`line-${si}`}>
                <polyline
                  fill="none"
                  stroke={colorAt(si)}
                  strokeWidth={2.5}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  points={item.data.map((value, i) => `${xPos(i).toFixed(2)},${yPos(value).toFixed(2)}`).join(' ')}
                />
                {item.data.map((value, i) => (
                  <circle
                    key={`pt-${si}-${i}`}
                    cx={xPos(i)}
                    cy={yPos(value)}
                    r={4}
                    fill={colorAt(si)}
                    stroke="var(--color-bg-elevated, #fff)"
                    strokeWidth={1.5}
                    onMouseEnter={() =>
                      setTip({ x: xPos(i), y: yPos(value) - 6, text: `${xLabels[i]} · ${item.name}：${formatNumber(value)}` })
                    }
                    onMouseLeave={() => setTip(null)}
                  />
                ))}
              </g>
            ))}
          {type === 'bar' &&
            series.map((item, si) => {
              const groupW = band * 0.68
              const barW = Math.max(2, groupW / series.length)
              return (
                <g key={`bars-${si}`}>
                  {item.data.map((value, i) => {
                    const x = xPos(i) - groupW / 2 + si * barW
                    const top = Math.min(yPos(value), zeroY)
                    const height = Math.max(1, Math.abs(zeroY - yPos(value)))
                    return (
                      <rect
                        key={`bar-${si}-${i}`}
                        x={x}
                        y={top}
                        width={Math.max(1, barW - 1)}
                        height={height}
                        rx={2}
                        fill={colorAt(si)}
                        onMouseEnter={() =>
                          setTip({ x: x + barW / 2, y: top - 4, text: `${xLabels[i]} · ${item.name}：${formatNumber(value)}` })
                        }
                        onMouseLeave={() => setTip(null)}
                      />
                    )
                  })}
                </g>
              )
            })}
          {xLabels.map((label, i) =>
            i % labelEvery === 0 ? (
              <text key={`x-${i}`} x={xPos(i)} y={H - PAD.b + 18} textAnchor="middle" className="rich-chart-axis">
                {shortLabel(label)}
              </text>
            ) : null,
          )}
          {xLabel && (
            <text x={PAD.l + PLOT_W / 2} y={H - 6} textAnchor="middle" className="rich-chart-axis">
              {xLabel}
            </text>
          )}
          {yLabel && (
            <text x={14} y={PAD.t + PLOT_H / 2} textAnchor="middle" transform={`rotate(-90 14 ${PAD.t + PLOT_H / 2})`} className="rich-chart-axis">
              {yLabel}
            </text>
          )}
        </g>
      ),
    }
  }

  function scatterChart(
    series: Array<{ name: string; points: Array<[number, number]> }>,
    xLabel?: string,
    yLabel?: string,
  ) {
    const all = series.flatMap(item => item.points)
    const [xLo, xHi] = niceRange(all.map(p => p[0]), false)
    const [yLo, yHi] = niceRange(all.map(p => p[1]), false)
    const xPos = (v: number) => PAD.l + PLOT_W * ((v - xLo) / (xHi - xLo))
    const yPos = (v: number) => PAD.t + PLOT_H * (1 - (v - yLo) / (yHi - yLo))
    const xTicks = ticks(xLo, xHi)
    const yTicks = ticks(yLo, yHi)
    return {
      legend: series.map(item => item.name),
      body: (
        <g>
          {yTicks.map((tick, i) => (
            <g key={`yg-${i}`}>
              <line x1={PAD.l} x2={W - PAD.r} y1={yPos(tick)} y2={yPos(tick)} stroke="currentColor" strokeOpacity={0.12} />
              <text x={PAD.l - 8} y={yPos(tick) + 4} textAnchor="end" className="rich-chart-axis">
                {formatNumber(tick)}
              </text>
            </g>
          ))}
          {xTicks.map((tick, i) => (
            <text key={`xg-${i}`} x={xPos(tick)} y={H - PAD.b + 18} textAnchor="middle" className="rich-chart-axis">
              {formatNumber(tick)}
            </text>
          ))}
          <line x1={PAD.l} x2={W - PAD.r} y1={PAD.t + PLOT_H} y2={PAD.t + PLOT_H} stroke="currentColor" strokeOpacity={0.35} />
          {series.map((item, si) => (
            <g key={`scatter-${si}`}>
              {item.points.map(([x, y], pi) => (
                <circle
                  key={`dot-${si}-${pi}`}
                  cx={xPos(x)}
                  cy={yPos(y)}
                  r={4.5}
                  fill={colorAt(si)}
                  fillOpacity={0.85}
                  stroke="var(--color-bg-elevated, #fff)"
                  strokeWidth={1}
                  onMouseEnter={() =>
                    setTip({ x: xPos(x), y: yPos(y) - 6, text: `${item.name}：(${formatNumber(x)}, ${formatNumber(y)})` })
                  }
                  onMouseLeave={() => setTip(null)}
                />
              ))}
            </g>
          ))}
          {xLabel && (
            <text x={PAD.l + PLOT_W / 2} y={H - 6} textAnchor="middle" className="rich-chart-axis">
              {xLabel}
            </text>
          )}
          {yLabel && (
            <text x={14} y={PAD.t + PLOT_H / 2} textAnchor="middle" transform={`rotate(-90 14 ${PAD.t + PLOT_H / 2})`} className="rich-chart-axis">
              {yLabel}
            </text>
          )}
        </g>
      ),
    }
  }
})

export default ChartBlock
