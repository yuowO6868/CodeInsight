import { useMemo, useState } from 'react'
import { useStore } from 'zustand'
import { chatStore } from '../../store/chatStore'
import { projectStore } from '../../store/projectStore'
import { layoutStore } from '../../store/layoutStore'
import { Archive, ChevronDown, ChevronRight, Folder, Loader2, MoreHorizontal, Search, SlidersHorizontal, SquarePen, X } from 'lucide-react'
import ActionMenu from '../common/ActionMenu'
import ProjectActions from '../tree/ProjectActions'
import { conversationGroups } from './conversationGroups'
import type { Conversation, ProjectSummary } from '../../api/types'

function updatedLabel(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' }) + ' ' + date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
}

function preview(text: string): string {
  return text.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/[#*`\n]+/g, ' ').trim()
}

export default function ConversationList({ onRelocate }: { onRelocate: (project: ProjectSummary) => void }) {
  const state = useStore(chatStore)
  const projects = useStore(projectStore, s => s.projects)
  const currentDetail = useStore(projectStore, s => s.currentDetail)
  const [rename, setRename] = useState<string | null>(null)
  const [title, setTitle] = useState('')
  const [filtersOpen, setFiltersOpen] = useState<boolean | null>(null)
  const [collapsed, setCollapsed] = useState<Record<number, boolean>>({})
  const showFilters = filtersOpen ?? Boolean(state.search || state.allProjects || state.archived)
  const searching = state.search.trim().length > 0
  const grouped = useMemo(() => {
    const byProject = new Map<number, Conversation[]>()
    for (const conversation of state.conversations) {
      const list = byProject.get(conversation.project_id) ?? []
      list.push(conversation)
      byProject.set(conversation.project_id, list)
    }
    return projects.map(project => ({ project, items: byProject.get(project.id) ?? [] }))
  }, [projects, state.conversations])
  const visibleGroups = searching ? grouped.filter(group => group.items.length > 0) : grouped
  const open = async (pid: number, cid: string, request?: string) => {
    if (projectStore.getState().currentProjectId !== pid) await projectStore.getState().selectProject(pid)
    await chatStore.getState().openConversation(pid, cid, request)
    if (layoutStore.getState().viewport < 1280) layoutStore.setState({ left: false })
  }
  return <section aria-label="对话列表" className="sidebar-conversations flex min-h-0 flex-1 flex-col">
    <div className="sidebar-conversation-controls">
      <button type="button" className="sidebar-new-chat" disabled={state.projectId === null} onClick={() => { if (state.projectId !== null) void state.newConversation(state.projectId) }}><SquarePen size={17} />新建对话</button>
      <div className="sidebar-search-row"><div className="sidebar-search-field"><Search size={15} aria-hidden="true" /><input aria-label="搜索历史对话" placeholder="搜索对话…" value={state.search} onChange={e => state.searchConversations(e.target.value, state.allProjects, state.archived)} />{state.search && <button aria-label="清空对话搜索" onClick={() => state.searchConversations('', state.allProjects, state.archived)}><X size={14} /></button>}</div>
        <button className="wb-icon-button sidebar-filter-toggle" aria-label="对话筛选" aria-expanded={showFilters} data-active={state.allProjects || state.archived || undefined} onClick={() => setFiltersOpen(!showFilters)}><SlidersHorizontal size={16} /></button></div>
      {showFilters && <div className="sidebar-search-filters">
        <label><input type="checkbox" checked={state.allProjects} onChange={e => state.searchConversations(state.search, e.target.checked, state.archived)} /> 全部项目</label>
        <label><input type="checkbox" checked={state.archived} onChange={e => state.searchConversations(state.search, state.allProjects, e.target.checked)} /> 已归档</label>
      </div>}
    </div>
    <div className="sidebar-conversation-scroll min-h-0 flex-1 overflow-auto">
      {state.error && <p role="alert" className="p-2 text-xs text-danger">{state.error} <button onClick={() => void state.refreshConversations()}>重试</button></p>}
      {state.listLoading && <p role="status" className="sidebar-list-status"><Loader2 size={12} className="animate-spin" />更新对话列表…</p>}
      {!state.listLoading && searching && !state.conversations.length && <p className="p-3 text-xs leading-6 text-slate-400">没有找到匹配的对话。</p>}
      {!state.listLoading && !projects.length && !searching && <p className="p-3 text-xs leading-6 text-slate-400">还没有项目，导入项目后开始对话。</p>}
      <div className="sidebar-project-groups" role="list" aria-label="项目列表">
        {visibleGroups.map(({ project: p, items }) => {
          const active = p.id === state.projectId
          const expanded = !collapsed[p.id]
          const detail = active ? (currentDetail ?? p) : p
          const groups = conversationGroups(items)
          return (
            <section key={p.id} className={`sidebar-project-group${active ? ' active' : ''}`} role="listitem" aria-label={`项目 ${p.name}`}>
              <div className="sidebar-project-group-head">
                <button
                  type="button"
                  className="sidebar-project-toggle"
                  aria-label={p.name}
                  aria-expanded={expanded}
                  aria-current={active ? 'page' : undefined}
                  title={p.name}
                  onClick={() => {
                    if (!active) {
                      void projectStore.getState().selectProject(p.id)
                      setCollapsed(previous => ({ ...previous, [p.id]: false }))
                    } else {
                      setCollapsed(previous => ({ ...previous, [p.id]: !previous[p.id] }))
                    }
                  }}
                >
                  {expanded ? <ChevronDown size={14} strokeWidth={1.8} aria-hidden="true" /> : <ChevronRight size={14} strokeWidth={1.8} aria-hidden="true" />}
                  <Folder size={15} strokeWidth={1.7} className="sidebar-project-icon" aria-hidden="true" />
                  <span className="sidebar-project-group-name">{p.name}</span>
                  <span className="sidebar-project-count">{items.length}</span>
                </button>
                {active && <ProjectActions key={p.id} project={detail} onRelocate={() => onRelocate(detail)} />}
              </div>
              {expanded && (items.length ? groups.map(group => (
                <section key={group.title} className="sidebar-conversation-group" aria-label={group.title}>
                  <h3>{state.archived && <Archive size={12} aria-hidden="true" />}{group.title}</h3>
                  {group.items.map(c => <article key={`${c.project_id}:${c.id}`} data-conversation-id={c.id} data-status={c.status} className={`conversation-row sidebar-conversation-row ${c.id === state.conversationId && c.project_id === state.projectId ? 'active' : ''}`}>
                    <div className="sidebar-conversation-main">
                      <button className="sidebar-chat-open" title={`${c.title}\n${updatedLabel(c.updated_at)}`} type="button" onClick={() => void open(c.project_id, c.id, state.search ? c.match_request_id : undefined)}>
                        <span className="sidebar-chat-heading"><span className="sidebar-chat-title">{c.pinned && <span className="sidebar-pin" aria-label="已置顶">◆</span>}{c.title}</span>
                          {c.status === 'running' ? <span className="sidebar-chat-status" title="生成中" aria-label="生成中"><Loader2 size={12} className="animate-spin" /></span> : c.status === 'interrupted' || c.status === 'failed' ? <span className="sidebar-chat-status">{c.status === 'interrupted' ? '中断' : '失败'}</span> : null}
                          {c.unread && c.status !== 'running' && <span className="sidebar-unread" aria-label="有新结果" />}
                        </span>
                        {state.search && c.snippet && <span className="conversation-preview">{preview(c.snippet)}</span>}
                      </button>
                      <ActionMenu label={`对话操作 ${c.title}`} className="sidebar-conversation-more" trigger={<MoreHorizontal size={17} />}>
                        {close => <>
                          <button role="menuitem" onClick={() => { close(); setRename(c.id); setTitle(c.title) }}>改名</button>
                          <button role="menuitem" onClick={() => { void state.updateConversation(c.id, { pinned: !c.pinned }, c.project_id); close() }}>{c.pinned ? '取消置顶' : '置顶'}</button>
                          <button role="menuitem" disabled={c.status === 'running'} onClick={() => { void state.updateConversation(c.id, { archived: !c.archived }, c.project_id); close() }}>{c.archived ? '恢复归档' : '归档'}</button>
                        </>}
                      </ActionMenu>
                    </div>
                    {rename === c.id && <form className="mt-2 flex gap-1" onSubmit={e => { e.preventDefault(); void state.updateConversation(c.id, { title }, c.project_id); setRename(null) }}>
                      <input aria-label="对话名称" className="wb-input min-w-0 flex-1" value={title} onChange={e => setTitle(e.target.value)} maxLength={120} autoFocus />
                      <button type="submit" disabled={!title.trim()} className="text-xs text-accent">保存</button><button type="button" className="text-xs" onClick={() => setRename(null)}>取消</button>
                    </form>}
                  </article>)}
                </section>
              )) : <p className="sidebar-project-empty-chats">{searching ? '没有匹配的对话。' : '暂无对话'}</p>)}
            </section>
          )
        })}
      </div>
      {state.nextCursor !== null && <button className="wb-button w-full" onClick={() => void state.refreshConversations(true)}>加载更多对话</button>}
    </div>
  </section>
}
