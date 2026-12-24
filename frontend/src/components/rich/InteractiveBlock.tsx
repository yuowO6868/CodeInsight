/**
 * 受控交互组件：只渲染白名单里预定义的组件，参数由 blocks.ts 校验。
 * 绝不执行模型输出的 JS/HTML/React 源码；交互状态保存在组件自己的 React state 中，
 * 父级因流式 delta 重渲染时不会丢失（块 key 与缓存后的 props 保持稳定）。
 */
import { memo, useState } from 'react'
import { ChevronLeft, ChevronRight, RotateCcw } from 'lucide-react'
import type {
  CallStackProps,
  DpTableProps,
  InteractiveSpec,
  RevealProps,
  StepsProps,
} from './blocks'

function StepControls({ index, count, onChange }: { index: number; count: number; onChange: (next: number) => void }) {
  return (
    <div className="rich-step-controls">
      <button
        type="button"
        className="rich-step-button"
        aria-label="上一步"
        disabled={index <= 0}
        onClick={() => onChange(Math.max(0, index - 1))}
      >
        <ChevronLeft size={15} aria-hidden="true" />
        上一步
      </button>
      <span className="rich-step-count" role="status">
        第 {index + 1} / {count} 步
      </span>
      <button
        type="button"
        className="rich-step-button"
        aria-label="下一步"
        disabled={index >= count - 1}
        onClick={() => onChange(Math.min(count - 1, index + 1))}
      >
        下一步
        <ChevronRight size={15} aria-hidden="true" />
      </button>
      <button
        type="button"
        className="rich-step-button rich-step-reset"
        aria-label="重置步骤"
        onClick={() => onChange(0)}
      >
        <RotateCcw size={14} aria-hidden="true" />
        重置
      </button>
    </div>
  )
}

function StepsView({ props }: { props: StepsProps }) {
  const [index, setIndex] = useState(0)
  const current = props.steps[Math.min(index, props.steps.length - 1)]
  return (
    <section className="rich-block rich-interactive" data-rich-block="interactive" aria-label={props.title ?? '步骤演示'}>
      {props.title && <h4 className="rich-block-title">{props.title}</h4>}
      <ol className="rich-step-list">
        {props.steps.map((step, i) => (
          <li key={`${i}-${step.title}`}>
            <button
              type="button"
              className={i === index ? 'active' : ''}
              aria-current={i === index ? 'step' : undefined}
              onClick={() => setIndex(i)}
            >
              <span className="rich-step-index">{i + 1}</span>
              {step.title}
            </button>
          </li>
        ))}
      </ol>
      <div className="rich-step-card">
        <strong>{current.title}</strong>
        {current.detail && <p className="whitespace-pre-wrap">{current.detail}</p>}
      </div>
      <StepControls index={index} count={props.steps.length} onChange={setIndex} />
    </section>
  )
}

function CallStackView({ props }: { props: CallStackProps }) {
  const [index, setIndex] = useState(0)
  const current = props.steps[Math.min(index, props.steps.length - 1)]
  const frames = [...current.stack].reverse()
  return (
    <section className="rich-block rich-interactive" data-rich-block="interactive" aria-label={props.title ?? '调用栈演示'}>
      {props.title && <h4 className="rich-block-title">{props.title}</h4>}
      {current.label && <p className="rich-step-label">{current.label}</p>}
      <div className="rich-call-stack" aria-label="调用栈，栈顶在上">
        {frames.length === 0 ? (
          <p className="rich-empty">调用栈为空</p>
        ) : (
          frames.map((frame, i) => (
            <div key={`${i}-${frame.name}`} className={`rich-stack-frame${i === 0 ? ' top' : ''}`}>
              <span className="rich-stack-name">{frame.name}</span>
              {frame.detail && <span className="rich-stack-detail">{frame.detail}</span>}
            </div>
          ))
        )}
      </div>
      {current.note && <p className="rich-step-note whitespace-pre-wrap">{current.note}</p>}
      <StepControls index={index} count={props.steps.length} onChange={setIndex} />
    </section>
  )
}

function DpTableView({ props }: { props: DpTableProps }) {
  const [index, setIndex] = useState(0)
  const current = props.steps[Math.min(index, props.steps.length - 1)]
  const highlighted = new Set((current.highlight ?? []).map(([r, c]) => `${r}:${c}`))
  return (
    <section className="rich-block rich-interactive" data-rich-block="interactive" aria-label={props.title ?? '状态表演示'}>
      {props.title && <h4 className="rich-block-title">{props.title}</h4>}
      {current.label && <p className="rich-step-label">{current.label}</p>}
      <div className="rich-table-scroll">
        <table className="rich-state-table">
          <thead>
            <tr>
              <th scope="col" />
              {props.columns.map((column, i) => (
                <th key={`${i}-${column}`} scope="col">{column}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {props.rows.map((rowLabel, r) => (
              <tr key={`${r}-${rowLabel}`}>
                <th scope="row">{rowLabel}</th>
                {props.columns.map((_, c) => (
                  <td key={c} className={highlighted.has(`${r}:${c}`) ? 'rich-cell-active' : undefined}>
                    {String(current.table[r][c])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <StepControls index={index} count={props.steps.length} onChange={setIndex} />
    </section>
  )
}

function RevealView({ props }: { props: RevealProps }) {
  const [open, setOpen] = useState<Set<number>>(() => new Set())
  const toggle = (index: number) => {
    setOpen(prev => {
      const next = new Set(prev)
      if (next.has(index)) next.delete(index)
      else next.add(index)
      return next
    })
  }
  return (
    <section className="rich-block rich-interactive" data-rich-block="interactive" aria-label={props.title ?? '可展开内容'}>
      {props.title && <h4 className="rich-block-title">{props.title}</h4>}
      <ul className="rich-reveal-list">
        {props.items.map((item, index) => {
          const expanded = open.has(index)
          return (
            <li key={`${index}-${item.title}`}>
              <button
                type="button"
                aria-expanded={expanded}
                onClick={() => toggle(index)}
              >
                <span>{item.title}</span>
                <span aria-hidden="true">{expanded ? '−' : '+'}</span>
              </button>
              {expanded && <p className="whitespace-pre-wrap">{item.content}</p>}
            </li>
          )
        })}
      </ul>
    </section>
  )
}

export const InteractiveBlock = memo(function InteractiveBlock({ spec }: { spec: InteractiveSpec }) {
  if (spec.component === 'steps') return <StepsView props={spec.props} />
  if (spec.component === 'call-stack') return <CallStackView props={spec.props} />
  if (spec.component === 'dp-table') return <DpTableView props={spec.props} />
  return <RevealView props={spec.props} />
})

export default InteractiveBlock
