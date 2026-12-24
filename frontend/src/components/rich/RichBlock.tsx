/**
 * 富内容块分发：只有校验通过的块才进入渲染器；未闭合块显示占位，非法块保留可读回退。
 */
import { memo } from 'react'
import type { RichLang, RichParseResult } from './blocks'
import SvgBlock from './SvgBlock'
import ChartBlock from './ChartBlock'
import InteractiveBlock from './InteractiveBlock'
import SuggestionBlock from './SuggestionBlock'
import './rich.css'

const LABELS: Record<RichLang, string> = {
  svg: '图形',
  chart: '图表',
  interactive: '交互演示',
  suggestion: '下一步建议',
}

export const RichPending = memo(function RichPending({ lang }: { lang: RichLang }) {
  return (
    <div className="rich-block rich-pending" data-rich-block={`pending-${lang}`} role="status" aria-live="polite">
      <span className="rich-pending-dot" aria-hidden="true" />
      正在生成{LABELS[lang]}…
    </div>
  )
})

export const RichBlockView = memo(function RichBlockView({
  lang,
  content,
  parse,
}: {
  lang: RichLang
  content: string
  parse: RichParseResult
}) {
  if (!parse.ok) {
    return (
      <figure className="rich-block rich-error" data-rich-block={lang} role="status">
        <figcaption className="rich-block-title">无法渲染{LABELS[lang]}：{parse.error}</figcaption>
        <details>
          <summary>查看生成原文</summary>
          <pre className="rich-raw-source">{content}</pre>
        </details>
      </figure>
    )
  }
  if (parse.kind === 'svg') return <SvgBlock root={parse.root} />
  if (parse.kind === 'chart') return <ChartBlock spec={parse.spec} />
  if (parse.kind === 'interactive') return <InteractiveBlock spec={parse.spec} />
  return <SuggestionBlock spec={parse.spec} />
})

export default RichBlockView
