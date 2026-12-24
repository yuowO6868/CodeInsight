/** 可复用的只读文件内容：源码分页/跳行、Markdown 预览、PDF 原生预览。 */
import { useEffect, useState } from 'react'
import { Code2, Eye, FileText, Loader2 } from 'lucide-react'
import { readProjectCode } from '../../api/learning'
import { ApiError } from '../../api/client'
import CodeViewer from '../evidence/CodeViewer'
import LearningMarkdown from '../learning/LearningMarkdown'
import PdfPreview from './PdfPreview'

type CodeWindow = Awaited<ReturnType<typeof readProjectCode>>

function languageOf(path: string): string {
  if (path.endsWith('.py')) return 'python'
  if (/\.tsx?$/.test(path)) return 'typescript'
  if (/\.jsx?$/.test(path)) return 'javascript'
  if (path.endsWith('.sql')) return 'sql'
  if (path.endsWith('.md') || path.endsWith('.markdown')) return 'markdown'
  return 'text'
}

export interface FileContentProps {
  projectId: number
  path: string
  line?: number
  version?: string | null
  indexEpoch?: number
  sourceKind?: 'workspace' | 'index'
  contentSha?: string
  versionMissing?: boolean
  onOpenRight?: () => void
  onLoaded?: (data: CodeWindow) => void
}

export default function FileContent({ projectId, path, line = 1, version, indexEpoch, sourceKind, contentSha, versionMissing, onOpenRight, onLoaded }: FileContentProps) {
  const lower = path.toLowerCase()
  const isPdf = lower.endsWith('.pdf')
  const isMarkdown = lower.endsWith('.md') || lower.endsWith('.markdown')
  const [currentLine, setCurrentLine] = useState(line)
  const [currentOnly, setCurrentOnly] = useState(false)
  const [retry, setRetry] = useState(0)
  const [jump, setJump] = useState(String(line))
  const [preview, setPreview] = useState(isMarkdown)
  const effectiveVersion = currentOnly ? null : version
  const effectiveEpoch = currentOnly ? undefined : indexEpoch
  const effectiveSource = currentOnly ? 'workspace' : sourceKind
  const effectiveSha = currentOnly ? undefined : contentSha
  const identity = `${projectId}:${path}:${currentLine}:${effectiveVersion ?? ''}:${effectiveEpoch ?? ''}:${effectiveSource ?? ''}:${effectiveSha ?? ''}:${versionMissing ? 1 : 0}`
  const [loaded, setLoaded] = useState<{ identity: string; data: CodeWindow } | null>(null)
  const [failure, setFailure] = useState<{ identity: string; error: string } | null>(null)
  const data = loaded?.identity === identity ? loaded.data : null
  const error = failure?.identity === identity ? failure.error : ''

  useEffect(() => {
    if (isPdf || versionMissing) return
    let alive = true
    readProjectCode(projectId, path, currentLine, effectiveEpoch, effectiveVersion ?? undefined, effectiveSource, effectiveSha)
      .then(result => {
        if (!alive) return
        setLoaded({ identity, data: result })
        setFailure(null)
        onLoaded?.(result)
      })
      .catch(cause => {
        if (!alive) return
        setFailure({ identity, error: cause instanceof ApiError ? `${cause.title}：${cause.hint}` : String(cause) })
      })
    return () => { alive = false }
  }, [projectId, path, currentLine, identity, retry, isPdf, versionMissing, effectiveEpoch, effectiveVersion, effectiveSource, effectiveSha, onLoaded])

  if (versionMissing) {
    return (
      <div role="status" className="p-4 text-sm leading-7 text-slate-600">
        原版本未记录，无法恢复这处历史位置。
        <button type="button" className="wb-button ml-2" onClick={() => { setCurrentOnly(true); setCurrentLine(1) }}>查看当前文件</button>
        {onOpenRight && <button type="button" className="wb-button ml-2" onClick={onOpenRight}>在右侧打开</button>}
      </div>
    )
  }
  if (isPdf) {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <header className="flex flex-wrap items-center gap-2 border-b border-slate-200/70 px-3 py-2 text-xs text-slate-500">
          <span className="flex min-w-0 items-center gap-1.5 font-mono"><FileText size={13} className="shrink-0" aria-hidden="true" /><span className="truncate">{path}</span></span>
          <span className="text-[10px] text-slate-400">PDF 预览</span>
          {onOpenRight && <button type="button" className="wb-button ml-auto" onClick={onOpenRight}>在右侧打开</button>}
        </header>
        <PdfPreview projectId={projectId} path={path} />
      </div>
    )
  }
  if (error) {
    return (
      <div role="alert" className="p-4 text-xs leading-6 text-danger">
        {error}
        <p>可重新读取原版本，或主动打开当前文件。</p>
        <button type="button" className="wb-button" onClick={() => setRetry(v => v + 1)}>重新读取</button>
        <button type="button" className="wb-button ml-2" onClick={() => { setCurrentOnly(true); setCurrentLine(1) }}>查看当前文件</button>
      </div>
    )
  }
  if (!data) {
    return <p role="status" className="flex items-center gap-2 p-4 text-xs text-slate-400"><Loader2 size={13} className="animate-spin" />读取文件…</p>
  }
  if (version && !currentOnly && data.head_commit !== version) {
    return (
      <div role="alert" className="p-4 text-xs leading-6 text-amber-700">
        这个文件的索引版本已更新，原位置未被替换。
        <button type="button" className="wb-button ml-2" onClick={() => { setCurrentOnly(true); setCurrentLine(1) }}>打开当前版本</button>
      </div>
    )
  }
  const move = (target: number) => {
    const next = Math.max(1, Math.min(data.total_lines, target))
    setCurrentLine(next); setJump(String(next))
  }
  const canPrevious = data.start_line > 1
  const canNext = data.end_line < data.total_lines
  return (
    <article className="flex min-h-0 flex-1 flex-col gap-3" data-reading-ready>
      <header className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
        <span className="min-w-0 break-all font-mono">{path}</span>
        <span>{data.start_line}–{data.end_line} / {data.total_lines} 行</span>
        <span title={data.content_sha256} className="text-[10px] text-slate-400">{data.source_kind === 'workspace' ? `工作区 · ${data.content_sha256.slice(0, 8)}` : `索引版本 ${data.head_commit?.slice(0, 8) || data.index_epoch}`}</span>
        {isMarkdown && (
          <button type="button" className="wb-button ml-auto inline-flex items-center gap-1" onClick={() => setPreview(v => !v)}>
            {preview ? <Code2 size={12} aria-hidden="true" /> : <Eye size={12} aria-hidden="true" />}{preview ? '源码' : '预览'}
          </button>
        )}
        {onOpenRight && <button type="button" className={`wb-button ${isMarkdown ? '' : 'ml-auto'}`} onClick={onOpenRight}>在右侧打开</button>}
      </header>
      {data.workspace_changed && <p role="status" className="text-xs leading-6 text-amber-700">当前显示已索引的源码快照，磁盘文件已有修改。可重新打开当前文件或更新索引。</p>}
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="wb-button" disabled={!canPrevious} onClick={() => move(data.start_line - 200)}>前 200 行</button>
        <button type="button" className="wb-button" disabled={!canNext} onClick={() => move(data.end_line + 1)}>后 200 行</button>
        <form className="flex items-center gap-1" onSubmit={event => { event.preventDefault(); const target = Number(jump); if (Number.isInteger(target) && target > 0) move(target) }}>
          <input type="number" aria-label="跳到行号" min={1} max={data.total_lines} value={jump} onChange={event => setJump(event.target.value)} className="wb-input w-20" />
          <button type="submit" className="wb-button">跳行</button>
        </form>
      </div>
      {isMarkdown && preview ? (
        <div className="min-h-0 flex-1 overflow-y-auto rounded-lg border border-slate-200 bg-white p-4">
          {data.end_line < data.total_lines && <p className="mb-3 rounded-md bg-accent-soft/50 px-2.5 py-1.5 text-[11px] text-slate-500">当前预览仅包含前 {data.end_line} 行；可切换源码或用下方按钮继续读取后续内容。</p>}
          <LearningMarkdown text={data.content} variant="article" streaming={false} />
        </div>
      ) : (
        <CodeViewer
          code={data.content}
          startLine={data.start_line}
          language={languageOf(path)}
          viewKey={`${projectId}:${path}:${data.content_sha256}:${data.start_line}`}
        />
      )}
      <p className="text-[10px] text-slate-400">只读文件预览 · 当前窗口 {data.end_line - data.start_line + 1} 行</p>
    </article>
  )
}
