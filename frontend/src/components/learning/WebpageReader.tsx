/** 右侧网页阅读：显示标题、正文与原始链接，并可收藏为知识库参考资料。 */
import { useEffect, useRef, useState } from 'react'
import { useStore } from 'zustand'
import { BookmarkPlus, CheckCircle2, ExternalLink, Globe, Loader2, RefreshCw } from 'lucide-react'
import { openWebPage, saveWebReference } from '../../api/web'
import type { KnowledgeTopic, WebPage } from '../../api/types'
import { projectStore } from '../../store/projectStore'
import { workbenchStore } from '../../store/workbenchStore'
import LearningMarkdown from './LearningMarkdown'

export default function WebpageReader({
  url,
  title,
  snippet,
  pageId,
}: {
  url: string
  title?: string
  snippet?: string
  pageId?: number
}) {
  const projectId = useStore(projectStore, s => s.currentProjectId)
  const [page, setPage] = useState<WebPage | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [code, setCode] = useState('')
  const [fetched, setFetched] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [saved, setSaved] = useState<KnowledgeTopic | null>(null)
  const alive = useRef(true)
  const load = () => {
    setLoading(true)
    setError('')
    setCode('')
    setSaveError('')
    openWebPage({ url, title, snippet })
      .then(result => {
        if (!alive.current) return
        setPage(result.page)
        setFetched(result.fetched)
        setError(result.error ?? '')
        setCode(result.code ?? '')
      })
      .catch(err => {
        if (alive.current) setError(String(err))
      })
      .finally(() => {
        if (alive.current) setLoading(false)
      })
  }
  useEffect(() => {
    alive.current = true
    const timer = window.setTimeout(load, 0)
    return () => {
      window.clearTimeout(timer)
      alive.current = false
    }
  }, [url, pageId]) // eslint-disable-line react-hooks/exhaustive-deps
  const save = async () => {
    if (saving || saved) return
    setSaving(true)
    setSaveError('')
    try {
      const result = await saveWebReference({
        url: page?.url ?? url,
        page_id: page?.id ?? pageId ?? null,
        title: title || page?.title,
        project_id: projectId,
        summary: page?.summary || snippet,
      })
      if (alive.current) setSaved(result.topic)
    } catch (err) {
      if (alive.current) setSaveError(String(err))
    } finally {
      if (alive.current) setSaving(false)
    }
  }
  const heading = page?.title || title || url
  return (
    <article className="space-y-4 pb-6 text-sm text-slate-700" data-webpage-reader data-reading-ready={!loading ? true : undefined}>
      <header className="space-y-2 border-b border-slate-200 pb-3">
        <div className="flex items-center gap-2 text-[11px] font-medium text-sky-700">
          <Globe size={14} aria-hidden="true" />
          网页资料
          {fetched && <span className="rounded bg-sky-50 px-1.5 py-0.5 text-[10px] text-sky-600">刚刚获取正文</span>}
        </div>
        <h2 className="text-base font-semibold leading-7 text-slate-800">{heading}</h2>
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <a href={url} target="_blank" rel="noreferrer" className="inline-flex max-w-full items-center gap-1 truncate text-accent hover:underline">
            <ExternalLink size={12} aria-hidden="true" />
            <span className="truncate">{url}</span>
          </a>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {saved ? (
            <>
              <span role="status" className="inline-flex items-center gap-1 text-[11px] text-emerald-700">
                <CheckCircle2 size={13} /> 已收藏为参考资料
              </span>
              <button
                type="button"
                className="wb-button text-[11px]"
                onClick={() => workbenchStore.getState().openKnowledge({
                  topic_id: saved.id,
                  title: saved.title,
                  version: saved.version,
                  href: `/learn/${saved.id}`,
                  section_id: null,
                })}
              >
                打开资料
              </button>
            </>
          ) : (
            <button
              type="button"
              className="wb-button inline-flex items-center gap-1 text-[11px]"
              disabled={saving}
              onClick={() => void save()}
            >
              {saving ? <Loader2 size={12} className="animate-spin" /> : <BookmarkPlus size={13} />}
              {saving ? '收藏中…' : '收藏到知识库'}
            </button>
          )}
          <button type="button" className="wb-button inline-flex items-center gap-1 text-[11px]" disabled={loading} onClick={load}>
            <RefreshCw size={12} className={loading ? 'animate-spin' : ''} /> 重新读取
          </button>
        </div>
        {saveError && <p role="alert" className="text-[11px] text-danger">{saveError}</p>}
      </header>
      {loading && (
        <p role="status" className="flex items-center gap-2 text-xs text-slate-500">
          <Loader2 size={13} className="animate-spin" /> 正在读取网页正文…
        </p>
      )}
      {!loading && error && (
        <div role="alert" className="rounded-lg bg-amber-50 p-3 text-xs leading-6 text-amber-800">
          <p>{error}</p>
          {code && <p className="mt-1 font-mono text-[10px] text-amber-600">原因：{code}</p>}
          <p className="mt-1">仍可点击上方原始链接在浏览器中查看该网页。</p>
        </div>
      )}
      {!loading && snippet && !page?.content && (
        <p className="rounded-lg bg-slate-50 p-3 text-xs leading-6 text-slate-500">{snippet}</p>
      )}
      {!loading && page?.content ? (
        <div className="learning-prose">
          <LearningMarkdown variant="article" text={page.content} />
        </div>
      ) : null}
    </article>
  )
}
