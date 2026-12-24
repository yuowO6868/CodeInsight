/** 统一知识库入口：基础教材、项目专题与参考资料共用浏览、搜索、阅读与保存。 */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useStore } from 'zustand'
import { BookOpen, FileUp, Link2, Search, Sparkles, Trash2 } from 'lucide-react'
import {
  addReference,
  deleteKnowledgeItem,
  getKnowledgeLibrary,
  importReferenceFile,
  searchKnowledge,
} from '../../api/learning'
import type {
  KnowledgeItemSummary,
  KnowledgeLibraryData,
  KnowledgeSearch,
  KnowledgeTopic,
  LearningTarget,
} from '../../api/types'
import { panelKey, workbenchStore } from '../../store/workbenchStore'
import { projectStore } from '../../store/projectStore'
import { chatStore } from '../../store/chatStore'
import { layoutStore } from '../../store/layoutStore'
import { viewStore } from '../../store/viewStore'
import ConfirmDialog from '../common/ConfirmDialog'

type LibraryTab = 'all' | 'textbook' | 'topic' | 'reference'

const KIND_LABEL: Record<string, string> = {
  textbook: '基础教材',
  topic: '项目专题',
  reference: '参考资料',
}
const SOURCE_LABEL: Record<string, string> = {
  web: '联网资料',
  pdf: 'PDF',
  markdown: 'Markdown',
  text: '文本',
  link: '外部链接',
  project: '项目专题',
}

function kindOfTopicId(topicId: string, fallback?: string): string {
  if (fallback) return fallback
  if (topicId.startsWith('topic-')) return 'topic'
  if (topicId.startsWith('reference-')) return 'reference'
  return 'textbook'
}

function openTarget(target: LearningTarget) {
  workbenchStore.getState().openKnowledge(target)
}

function openSummary(item: KnowledgeItemSummary) {
  openTarget({
    topic_id: item.id,
    title: item.title,
    version: item.version,
    href: item.href,
    section_id: null,
  })
}

function askInChat(prompt: string, pid: number | null) {
  const chat = chatStore.getState()
  if (pid !== null && chat.projectId !== pid) {
    chat.startCompose(pid)
  } else if (!chat.conversationId && !chat.composing) {
    chat.startCompose(pid)
  }
  chatStore.getState().setDraft(prompt)
  viewStore.getState().setCenterTab('chat')
  layoutStore.setState({ full: false, ...(layoutStore.getState().viewport < 1100 ? { right: false } : {}) })
  requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('.wb-center textarea')?.focus())
}

export default function KnowledgeDirectory() {
  const projectId = useStore(projectStore, s => s.currentProjectId)
  const [library, setLibrary] = useState<KnowledgeLibraryData | null>(null)
  const [tab, setTab] = useState<LibraryTab>('all')
  const [initialQuery] = useState(workbenchStore.getState().directoryQuery)
  const [query, setQuery] = useState(initialQuery)
  const [result, setResult] = useState<KnowledgeSearch | null>(null)
  const [error, setError] = useState('')
  const [actionError, setActionError] = useState('')
  const [notice, setNotice] = useState<{ text: string; target?: LearningTarget } | null>(null)
  const [searching, setSearching] = useState(Boolean(initialQuery))
  const [busy, setBusy] = useState('')
  const [showLink, setShowLink] = useState(false)
  const [linkTitle, setLinkTitle] = useState('')
  const [linkUrl, setLinkUrl] = useState('')
  const [linkSummary, setLinkSummary] = useState('')
  const [linkNotes, setLinkNotes] = useState('')
  const [deleting, setDeleting] = useState<KnowledgeItemSummary | null>(null)
  const root = useRef<HTMLDivElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const sequence = useRef(0)
  const aliveRef = useRef(false)
  const reloadRef = useRef(0)

  const loadLibrary = () => {
    const request = ++reloadRef.current
    getKnowledgeLibrary({ project_id: projectId })
      .then(r => {
        if (aliveRef.current && request === reloadRef.current) {
          setLibrary(r)
          setError('')
        }
      })
      .catch(e => {
        if (aliveRef.current && request === reloadRef.current) setError(String(e))
      })
  }

  useEffect(() => {
    let alive = true
    aliveRef.current = true
    loadLibrary()
    if (initialQuery)
      searchKnowledge(initialQuery, { projectId })
        .then(r => {
          if (alive) setResult(r)
        })
        .catch(e => {
          if (alive) setError(String(e))
        })
        .finally(() => {
          if (alive) setSearching(false)
        })
    return () => {
      alive = false
      aliveRef.current = false
    }
  }, [initialQuery, projectId]) // eslint-disable-line react-hooks/exhaustive-deps

  useLayoutEffect(() => {
    const scroll = root.current?.closest('[data-reading-scroll]') as HTMLElement | null
    if (scroll)
      scroll.scrollTop =
        workbenchStore.getState().scrollPositions[panelKey(workbenchStore.getState().rightPanel)] ?? 0
  }, [library, result, tab])

  const grouped = useMemo(() => {
    if (!result) return []
    const byTopic = new Map<
      string,
      { topicId: string; target: LearningTarget; sections: LearningTarget[]; snippet: string; kind: string }
    >()
    for (const hit of result.items) {
      const topicId = hit.target.topic_id
      const existing = byTopic.get(topicId)
      if (existing) {
        if (hit.target.section_title && !existing.sections.some(s => s.section_id === hit.target.section_id))
          existing.sections.push(hit.target)
        continue
      }
      byTopic.set(topicId, {
        topicId,
        target: { ...hit.target, section_id: null, section_title: null, href: `/learn/${topicId}` },
        sections: hit.target.section_title ? [hit.target] : [],
        snippet: hit.summary || hit.snippet,
        kind: kindOfTopicId(topicId, hit.kind),
      })
    }
    return [...byTopic.values()]
  }, [result])

  const search = async () => {
    const request = ++sequence.current
    workbenchStore.getState().setDirectoryQuery(query)
    if (!query.trim()) {
      setResult(null)
      setSearching(false)
      return
    }
    setSearching(true)
    setError('')
    try {
      const r = await searchKnowledge(query, { projectId })
      if (aliveRef.current && request === sequence.current) setResult(r)
    } catch (e) {
      if (aliveRef.current && request === sequence.current) setError(String(e))
    } finally {
      if (aliveRef.current && request === sequence.current) setSearching(false)
    }
  }

  const generateTopic = () => {
    setActionError('')
    if (projectId === null) {
      setActionError('先在左侧选择一个项目，再让 AI 结合当前项目生成专题。')
      return
    }
    askInChat(
      `请围绕当前项目生成一篇系统化的知识专题：结合真实源码实现、相关技术原理与必要的联网资料，说明关键模块、流程与设计取舍，并用 save_knowledge_topic 保存为知识库里的项目专题。`,
      projectId,
    )
  }

  const importFile = async (file: File | undefined) => {
    if (!file) return
    setBusy('import')
    setActionError('')
    setNotice(null)
    try {
      const topic: KnowledgeTopic = await importReferenceFile(file, projectId)
      setNotice({
        text: `已导入参考资料《${topic.title}》`,
        target: { topic_id: topic.id, title: topic.title, version: topic.version, href: `/learn/${topic.id}`, section_id: null },
      })
      loadLibrary()
    } catch (e) {
      setActionError(String(e))
    } finally {
      setBusy('')
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const submitLink = async () => {
    const url = linkUrl.trim()
    const title = linkTitle.trim() || url
    if (!url) {
      setActionError('请填写外部资料链接。')
      return
    }
    if (!/^https?:\/\//.test(url)) {
      setActionError('外部链接需以 http:// 或 https:// 开头。')
      return
    }
    setBusy('link')
    setActionError('')
    try {
      const topic = await addReference({
        title,
        body: linkNotes.trim(),
        summary: linkSummary.trim(),
        source_type: 'link',
        source_url: url,
        project_id: projectId,
      })
      setNotice({
        text: `已保存外部链接《${topic.title}》`,
        target: { topic_id: topic.id, title: topic.title, version: topic.version, href: `/learn/${topic.id}`, section_id: null },
      })
      setShowLink(false)
      setLinkTitle('')
      setLinkUrl('')
      setLinkSummary('')
      setLinkNotes('')
      loadLibrary()
    } catch (e) {
      setActionError(String(e))
    } finally {
      setBusy('')
    }
  }

  const confirmDelete = async () => {
    if (!deleting) return
    setBusy('delete')
    setActionError('')
    try {
      await deleteKnowledgeItem(deleting.id)
      setNotice({ text: `已删除《${deleting.title}》` })
      setDeleting(null)
      loadLibrary()
    } catch (e) {
      setActionError(String(e))
    } finally {
      setBusy('')
    }
  }

  const totalTextbooks = library ? library.textbooks.reduce((sum, g) => sum + g.topics.length, 0) : 0
  const counts = {
    all: totalTextbooks + (library?.topics.length ?? 0) + (library?.references.length ?? 0),
    textbook: totalTextbooks,
    topic: library?.topics.length ?? 0,
    reference: library?.references.length ?? 0,
  }
  const tabs: Array<{ id: LibraryTab; label: string }> = [
    { id: 'all', label: '全部' },
    { id: 'textbook', label: '基础教材' },
    { id: 'topic', label: '项目专题' },
    { id: 'reference', label: '参考资料' },
  ]

  const renderItem = (item: KnowledgeItemSummary) => {
    const kind = kindOfTopicId(item.id, item.kind)
    return (
      <article key={item.id} className="knowledge-result">
        <div className="flex items-start justify-between gap-2">
          <button
            type="button"
            className="text-left text-sm font-medium text-slate-700 hover:text-accent"
            onClick={() => openSummary(item)}
          >
            {item.title}
          </button>
          <button
            type="button"
            aria-label={`删除知识资料 ${item.title}`}
            title="删除资料"
            className="shrink-0 rounded p-1 text-slate-300 hover:bg-danger-soft hover:text-danger"
            onClick={() => setDeleting(item)}
          >
            <Trash2 size={13} />
          </button>
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-slate-400">
          <span className="rounded bg-accent-soft/60 px-1.5 py-0.5 text-accent">{KIND_LABEL[kind] ?? '资料'}</span>
          {item.source_type && <span>{SOURCE_LABEL[item.source_type] ?? item.source_type}</span>}
          {item.section_count ? <span>· {item.section_count} 节</span> : null}
          {item.project_id !== null && item.project_id === projectId ? <span>· 当前项目</span> : null}
        </div>
        {item.summary && (
          <p className="mt-1 line-clamp-3 whitespace-pre-line text-[11px] leading-6 text-slate-500">{item.summary}</p>
        )}
      </article>
    )
  }

  return (
    <div ref={root} data-reading-ready={library || result ? true : undefined} className="space-y-4">
      <div className="border-b border-slate-200 pb-3">
        <div className="flex items-center gap-2 text-accent">
          <BookOpen size={18} />
          <h3 className="text-base font-semibold">知识库</h3>
          <span className="text-[10px] font-normal text-slate-400">教材 · 项目专题 · 参考资料</span>
        </div>
        <form
          className="mt-3 flex gap-2"
          onSubmit={e => {
            e.preventDefault()
            void search()
          }}
        >
          <input
            aria-label="搜索知识"
            placeholder="手眼标定、React state、坐标变换…"
            value={query}
            onChange={e => setQuery(e.target.value)}
            className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-transparent px-3 py-2 text-xs outline-none focus:border-accent"
          />
          <button type="submit" aria-label="搜索章节" disabled={searching} className="rounded-lg bg-accent px-3 text-accent-foreground disabled:opacity-50">
            <Search size={14} />
          </button>
        </form>
        <div className="mt-2 flex flex-wrap gap-1.5">
          <button type="button" className="wb-button inline-flex items-center gap-1 text-[11px]" onClick={generateTopic}>
            <Sparkles size={12} /> 生成项目专题
          </button>
          <button
            type="button"
            className="wb-button inline-flex items-center gap-1 text-[11px]"
            disabled={busy === 'import'}
            onClick={() => fileRef.current?.click()}
          >
            <FileUp size={12} /> {busy === 'import' ? '导入中…' : '导入文档'}
          </button>
          <input
            ref={fileRef}
            type="file"
            accept=".md,.markdown,.txt,.text,.rst,.pdf"
            className="hidden"
            aria-label="导入 Markdown 文本或 PDF"
            onChange={e => void importFile(e.target.files?.[0])}
          />
          <button
            type="button"
            className="wb-button inline-flex items-center gap-1 text-[11px]"
            aria-expanded={showLink}
            onClick={() => setShowLink(v => !v)}
          >
            <Link2 size={12} /> 添加链接
          </button>
        </div>
        {showLink && (
          <form
            className="mt-2 space-y-2 rounded-lg border border-slate-200 p-2"
            onSubmit={e => {
              e.preventDefault()
              void submitLink()
            }}
          >
            <input aria-label="链接标题" placeholder="资料标题" value={linkTitle} onChange={e => setLinkTitle(e.target.value)} className="w-full rounded border border-slate-200 bg-transparent px-2 py-1 text-xs outline-none focus:border-accent" />
            <input aria-label="外部链接地址" placeholder="https://…" value={linkUrl} onChange={e => setLinkUrl(e.target.value)} className="w-full rounded border border-slate-200 bg-transparent px-2 py-1 text-xs outline-none focus:border-accent" />
            <input aria-label="链接摘要" placeholder="摘要（可选）" value={linkSummary} onChange={e => setLinkSummary(e.target.value)} className="w-full rounded border border-slate-200 bg-transparent px-2 py-1 text-xs outline-none focus:border-accent" />
            <textarea aria-label="链接笔记" placeholder="笔记/正文（可选；不填则只保存链接与摘要）" value={linkNotes} onChange={e => setLinkNotes(e.target.value)} rows={2} className="w-full resize-y rounded border border-slate-200 bg-transparent px-2 py-1 text-xs outline-none focus:border-accent" />
            <div className="flex justify-end gap-2">
              <button type="button" className="wb-button text-[11px]" onClick={() => setShowLink(false)}>取消</button>
              <button type="submit" className="wb-primary text-[11px]" disabled={busy === 'link'}>
                {busy === 'link' ? '保存中…' : '保存链接'}
              </button>
            </div>
          </form>
        )}
        {notice && (
          <p role="status" className="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-emerald-50 px-2 py-1.5 text-[11px] text-emerald-700">
            {notice.text}
            {notice.target && (
              <button type="button" className="text-accent underline" onClick={() => notice.target && openTarget(notice.target)}>
                打开阅读
              </button>
            )}
          </p>
        )}
        {actionError && <p role="alert" className="mt-2 text-[11px] leading-5 text-danger">{actionError}</p>}
      </div>
      {error && (
        <p role="alert" className="text-xs leading-6 text-danger">
          {error}
        </p>
      )}
      {searching && <p className="text-xs text-slate-400">正在查找相关资料…</p>}
      {result ? (
        <div className="space-y-2">
          <div className="flex justify-between text-xs text-slate-500">
            <span>找到 {grouped.length} 份资料</span>
            <button
              className="text-accent"
              onClick={() => {
                sequence.current++
                setResult(null)
                setQuery('')
                workbenchStore.getState().setDirectoryQuery('')
              }}
            >
              返回浏览
            </button>
          </div>
          {grouped.map(item => (
            <article key={item.topicId} className="knowledge-result">
              <div className="flex items-center gap-1.5">
                <span className="rounded bg-accent-soft/60 px-1.5 py-0.5 text-[10px] text-accent">
                  {KIND_LABEL[item.kind] ?? '资料'}
                </span>
                <button type="button" className="text-left text-sm font-medium text-slate-700 hover:text-accent" onClick={() => openTarget(item.target)}>
                  {item.target.title}
                </button>
              </div>
              {item.sections.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
                  {item.sections.map(section => (
                    <button key={`${section.topic_id}:${section.section_id}`} type="button" className="text-xs text-accent hover:underline" onClick={() => openTarget(section)}>
                      {section.section_title}
                    </button>
                  ))}
                </div>
              )}
              <p className="mt-1 line-clamp-3 whitespace-pre-line text-[11px] leading-6 text-slate-500">{item.snippet}</p>
            </article>
          ))}
          {!result.total && <p className="py-4 text-xs text-slate-400">没有匹配资料，换个关键词，或联网检索后收藏。</p>}
        </div>
      ) : (
        <>
          <div role="tablist" aria-label="知识库分类" className="flex flex-wrap gap-1 border-b border-slate-100 pb-2">
            {tabs.map(item => (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={tab === item.id}
                onClick={() => setTab(item.id)}
                className={`rounded-lg px-2.5 py-1 text-[11px] transition-colors ${tab === item.id ? 'bg-accent-soft text-accent' : 'text-slate-500 hover:bg-slate-50'}`}
              >
                {item.label} <span className="font-mono text-[10px] opacity-70">{counts[item.id]}</span>
              </button>
            ))}
          </div>
          {!library && !error ? (
            <p className="text-xs text-slate-400">读取知识库…</p>
          ) : library ? (
            <div className="space-y-5">
              {(tab === 'all' || tab === 'textbook') && library.textbooks.length > 0 && (
                <section>
                  {tab === 'all' && <h4 className="mb-2 text-xs font-semibold text-slate-500">基础教材</h4>}
                  {library.textbooks.map(group => (
                    <div key={group.title} className="mb-4">
                      <h5 className="mb-2 flex items-center gap-2 text-xs font-semibold text-slate-500">
                        {group.title}
                        <span className="font-mono text-[10px] font-normal text-slate-400">{group.topics.length}</span>
                      </h5>
                      <div className="divide-y divide-slate-100 border-y border-slate-100">
                        {group.topics.map((topic, index) => (
                          <button
                            key={topic.id}
                            type="button"
                            onClick={() =>
                              openTarget({ topic_id: topic.id, title: topic.title, version: topic.version, href: topic.href, section_id: null })
                            }
                            className="group flex w-full gap-3 px-1 py-3 text-left hover:bg-accent-soft/30"
                          >
                            <span className="pt-0.5 font-mono text-[10px] text-slate-300">
                              {String(index + 1).padStart(2, '0')}
                            </span>
                            <span>
                              <span className="block text-xs font-medium text-slate-700 group-hover:text-accent">{topic.title}</span>
                              <span className="mt-1 block line-clamp-2 text-[11px] leading-5 text-slate-400">{topic.summary}</span>
                            </span>
                          </button>
                        ))}
                      </div>
                    </div>
                  ))}
                </section>
              )}
              {(tab === 'all' || tab === 'topic') && (
                <section>
                  <h4 className="mb-2 text-xs font-semibold text-slate-500">项目专题</h4>
                  {library.topics.length ? (
                    <div className="space-y-2">{library.topics.map(renderItem)}</div>
                  ) : (
                    <p className="rounded-lg border border-dashed border-slate-200 p-3 text-[11px] leading-6 text-slate-400">
                      还没有项目专题。可以在对话里让 AI 结合真实源码和联网资料生成，或点上方「生成项目专题」。
                    </p>
                  )}
                </section>
              )}
              {(tab === 'all' || tab === 'reference') && (
                <section>
                  <h4 className="mb-2 text-xs font-semibold text-slate-500">参考资料</h4>
                  {library.references.length ? (
                    <div className="space-y-2">{library.references.map(renderItem)}</div>
                  ) : (
                    <p className="rounded-lg border border-dashed border-slate-200 p-3 text-[11px] leading-6 text-slate-400">
                      还没有参考资料。可以导入 Markdown/文本/PDF，收藏已读网页，或保存外部链接（仅正文建立检索索引）。
                    </p>
                  )}
                </section>
              )}
            </div>
          ) : null}
        </>
      )}
      <ConfirmDialog
        open={deleting !== null}
        title="删除知识资料？"
        message={`将删除《${deleting?.title ?? ''}》及其章节与检索索引，且无法恢复。`}
        confirmLabel="删除资料"
        cancelLabel="取消"
        danger
        confirmBusy={busy === 'delete'}
        onCancel={() => { if (busy !== 'delete') setDeleting(null) }}
        onConfirm={() => void confirmDelete()}
      />
    </div>
  )
}
