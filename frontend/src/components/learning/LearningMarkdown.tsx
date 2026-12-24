/** 站内学习链接仅接受服务端解析目标；流式未落定时保持普通文字。 */
import Markdown from 'react-markdown'
import { memo, useCallback, useMemo, useRef } from 'react'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import rehypeHighlight from 'rehype-highlight'
import 'katex/dist/katex.min.css'
import 'highlight.js/styles/github.css'
import type { Citation, KnowledgeAsset, LearningTarget, WebSource } from '../../api/types'
import { workbenchStore } from '../../store/workbenchStore'
import { resolveLearningLink } from './links'
import './reading.css'
import { sourcePositions } from './selection'
import KnowledgeFigure from './KnowledgeFigure'
import { resolveVisualAsset } from './visualAssets'
import { citationMarkers } from './citationMarkers'
import ReplyCodeBlock from './ReplyCodeBlock'
import { relatedBlock } from './relatedBlock'
import { splitRichBlocks } from '../rich/blocks'
import RichBlockView, { RichPending } from '../rich/RichBlock'
import './reply.css'

type Variant = 'article' | 'answer'

interface PieceProps {
  text: string
  start: number
  targets?: LearningTarget[]
  streaming: boolean
  selectable?: boolean
  assets?: KnowledgeAsset[]
  citations?: Citation[]
  onCitation?: (citation: Citation) => void
  onKnowledge?: (target: LearningTarget) => void
  webSources?: WebSource[]
  onWebSource?: (source: WebSource) => void
  variant: Variant
  citationHref?: (citation: Citation) => string | undefined
  excerptTarget?: LearningTarget
}

function normalizeUrl(url: string): string {
  try {
    const parsed = new URL(url.trim())
    parsed.hash = ''
    return parsed.toString().replace(/\/+$/, '').toLowerCase()
  } catch {
    return url.trim().replace(/#.*$/, '').replace(/\/+$/, '').toLowerCase()
  }
}

// 每个 Markdown 片段独立 memo：已闭合片段不会因尾部 delta 重新解析，
// 回调通过稳定包装函数转发，避免每次流式更新都让整条消息重渲染。
const MarkdownPiece = memo(function MarkdownPiece({
  text,
  start,
  targets = [],
  streaming,
  selectable = false,
  assets = [],
  citations,
  onCitation,
  onKnowledge,
  webSources,
  onWebSource,
  variant,
  citationHref,
  excerptTarget,
}: PieceProps) {
  return (
    <Markdown
      remarkPlugins={[
        remarkGfm,
        remarkMath,
        ...(excerptTarget ? [[relatedBlock, { target: excerptTarget }] as [typeof relatedBlock, { target: LearningTarget }]] : []),
        ...(selectable ? [sourcePositions({ base: start })] : []),
        ...(!streaming && citations?.length ? [[citationMarkers, { citations, label: variant === 'answer' ? 'file' : 'number' }] as [typeof citationMarkers, { citations: Citation[]; label: 'file' | 'number' }]] : []),
      ]}
      rehypePlugins={[
        [rehypeHighlight, { detect: false, ignoreMissing: true }],
        [rehypeKatex, { throwOnError: false, strict: false, trust: false }],
      ]}
      components={{
        p: ({ node, children }) => node?.children.some(child => child.type === 'element' && child.tagName === 'img')
          ? <div className="knowledge-figure-paragraph">{children}</div>
          : <p>{children}</p>,
        img: ({ src, alt, node }) => {
          const asset = resolveVisualAsset(src, assets)
          return asset ? <KnowledgeFigure key={asset.href} asset={asset} caption={alt ?? asset.title}
            sourceMap={typeof node?.properties['data-source-map'] === 'string' ? node.properties['data-source-map'] : undefined} />
            : <span className="knowledge-image-unavailable">{alt || '图片未关联到当前教材，文字仍可阅读。'}</span>
        },
        a: ({ href, children }) => {
          const ref = /^\/__code_ref\/(\d+)$/.exec(href ?? '')
          if (ref) {
            const citation = citations?.[Number(ref[1])]
            if (!citation || !onCitation || streaming) return <span>{children}</span>
            const title = `${citation.path}:${citation.lineno}`
            const address = citationHref?.(citation)
            return address ? <a className="exploration-citation reply-citation" href={address} title={title} onClick={event => {
              if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
              event.preventDefault()
              onCitation(citation)
            }}>{children}</a> : <button className={`exploration-citation${variant === 'answer' ? ' reply-citation' : ''}`} type="button" title={title} onClick={() => onCitation(citation)}>{children}</button>
          }
          if (href?.startsWith('/learn/')) {
            const target = resolveLearningLink(href, targets, streaming)
            return target ? (
              <a
                href={target.href}
                className="inline text-accent underline decoration-accent/35 underline-offset-4 hover:decoration-accent"
                onClick={(event) => {
                  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
                  event.preventDefault()
                  if (onKnowledge) onKnowledge(target)
                  else workbenchStore.getState().openKnowledge(target)
                }}
              >
                {children}
              </a>
            ) : (
              <span>{children}</span>
            )
          }
          const webSource =
            href && /^https?:\/\//.test(href) && !streaming && webSources?.length
              ? webSources.find(source => normalizeUrl(source.url) === normalizeUrl(href))
              : undefined
          if (webSource && onWebSource) {
            return (
              <a
                href={href}
                target="_blank"
                rel="noreferrer"
                title={`网页来源 · ${webSource.site_name || webSource.url}`}
                className="web-citation inline-flex items-baseline gap-0.5 rounded bg-sky-50/80 px-1 text-sky-700 underline decoration-sky-300 underline-offset-2 hover:bg-sky-100"
                onClick={event => {
                  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
                  event.preventDefault()
                  onWebSource(webSource)
                }}
              >
                <span className="mr-0.5 text-[9px] font-semibold uppercase tracking-wide text-sky-500">网页</span>
                {children}
              </a>
            )
          }
          return href && /^https?:\/\//.test(href) ? (
            <a
              href={href}
              target="_blank"
              rel="noreferrer"
              className="text-accent underline underline-offset-4"
            >
              {children}
            </a>
          ) : (
            <span>{children}</span>
          )
        },
        table: ({ children }) => (
          <div className="my-3 overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">{children}</table>
          </div>
        ),
        ...(variant === 'answer' ? { pre: ({ children }: { children?: React.ReactNode }) => <ReplyCodeBlock>{children}</ReplyCodeBlock> } : {}),
        // 引用块在教材里当「答案块」用：自测章节的答案写在这里，
        // 给它边框和底色，读者一眼能看出哪段是答案。
        blockquote: ({ children }) => (
          <blockquote className="my-3 rounded-lg border-l-2 border-accent/40 bg-accent-soft/30 px-3 py-2 text-slate-700">
            {children}
          </blockquote>
        ),
      }}
    >
      {text}
    </Markdown>
  )
})

// 滚动保存会更新工作台状态；未变正文不应因此重建图片与其阅读状态。
const LearningMarkdown = memo(function LearningMarkdown({
  text,
  targets,
  streaming = false,
  selectable = false,
  assets,
  citations,
  onCitation,
  onKnowledge,
  webSources,
  onWebSource,
  variant = 'article',
  citationHref,
  excerptTarget,
}: {
  text: string
  targets?: LearningTarget[]
  streaming?: boolean
  selectable?: boolean
  assets?: KnowledgeAsset[]
  citations?: Citation[]
  onCitation?: (citation: Citation) => void
  onKnowledge?: (target: LearningTarget) => void
  webSources?: WebSource[]
  onWebSource?: (source: WebSource) => void
  variant?: Variant
  citationHref?: (citation: Citation) => string | undefined
  excerptTarget?: LearningTarget
}) {
  const handlers = useRef({ onCitation, citationHref, onKnowledge, onWebSource })
  handlers.current = { onCitation, citationHref, onKnowledge, onWebSource }
  const stableOnCitation = useCallback((citation: Citation) => { handlers.current.onCitation?.(citation) }, [])
  const stableCitationHref = useCallback((citation: Citation) => handlers.current.citationHref?.(citation), [])
  const stableOnKnowledge = useCallback((target: LearningTarget) => { handlers.current.onKnowledge?.(target) }, [])
  const stableOnWebSource = useCallback((source: WebSource) => { handlers.current.onWebSource?.(source) }, [])

  // 摘录模式只保留与目标链接相关的单个 Markdown 块，沿用整段解析。
  const pieces = useMemo(
    () => (excerptTarget ? [{ type: 'markdown' as const, key: 'md-0', start: 0, text }] : splitRichBlocks(text, streaming)),
    [text, streaming, excerptTarget],
  )

  return (
    <div className={`learning-prose${variant === 'answer' ? ' learning-prose--answer' : ''}`}>
      {pieces.map(piece => {
        if (piece.type === 'markdown') {
          return (
            <MarkdownPiece
              key={piece.key}
              text={piece.text}
              start={piece.start}
              targets={targets}
              streaming={streaming}
              selectable={selectable}
              assets={assets}
              citations={citations}
              onCitation={onCitation ? stableOnCitation : undefined}
              onKnowledge={onKnowledge ? stableOnKnowledge : undefined}
              webSources={webSources}
              onWebSource={onWebSource ? stableOnWebSource : undefined}
              variant={variant}
              citationHref={citationHref ? stableCitationHref : undefined}
              excerptTarget={excerptTarget}
            />
          )
        }
        if (piece.type === 'pending') return <RichPending key={piece.key} lang={piece.lang} />
        return <RichBlockView key={piece.key} lang={piece.lang} content={piece.content} parse={piece.parse} />
      })}
    </div>
  )
})

export default LearningMarkdown
