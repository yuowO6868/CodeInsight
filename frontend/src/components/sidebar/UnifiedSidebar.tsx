/** 统一左侧栏：顶部全局操作、中部项目/会话树、底部全局管理；切换模块不改变这里。 */
import { useEffect, useMemo, useState } from 'react'
import { useStore } from 'zustand'
import {
  Archive, Brain, ChevronDown, ChevronRight, Folder, FolderInput, Loader2, MoreHorizontal,
  Search, Settings, SlidersHorizontal, SquarePen, X,
} from 'lucide-react'
import { projectStore } from '../../store/projectStore'
import { chatStore } from '../../store/chatStore'
import { conversationTreeStore } from '../../store/conversationTreeStore'
import { sidebarUiStore } from '../../store/sidebarUiStore'
import { deleteConversation, focusProject, newConversation, openConversation as openConversationAction } from '../../store/workspaceActions'
import { conversationGroups } from '../chat/conversationGroups'
import ActionMenu from '../common/ActionMenu'
import ConfirmDialog from '../common/ConfirmDialog'
import ImportProjectDialog from '../tree/ImportProjectDialog'
import RelocateProjectDialog from '../tree/RelocateProjectDialog'
import ProjectActions from '../tree/ProjectActions'
import { projectStatusView } from '../tree/projectStatusView'
import type { Conversation, ProjectSummary } from '../../api/types'

function updatedLabel(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' }) + ' ' + date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
}

function preview(text: string): string {
  return text.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/[#*`\n]+/g, ' ').trim()
}

function StatusLine({ onRelocate }: { onRelocate: () => void }) {
  const detail = useStore(projectStore, s => s.currentDetail)
  if (!detail || detail.status === 'indexing') return null
  if (detail.source_available === false || detail.status === 'failed') {
    return (
      <div role="status" className="sidebar-status-warning">
        <p>{detail.index_error || (detail.source_available === false ? '找不到源码目录，历史和教材仍可阅读。' : '索引失败，请重新选择目录后重试。')}</p>
        <p className="truncate text-slate-500" title={detail.root_path}>{detail.root_path}</p>
        <button type="button" className="mt-1 rounded text-accent hover:underline" onClick={onRelocate}>重新定位</button>
      </div>
    )
  }
  const view = projectStatusView(detail.status)
  if (view.tone === 'none') return null
  const cls = view.tone === 'danger' ? 'text-danger' : view.tone === 'warning' ? 'text-warning' : 'text-accent'
  return (
    <p className={`sidebar-status-line ${cls}`} title={view.title} role="status">
      {view.tone === 'info' && <Loader2 size={11} strokeWidth={1.8} className="shrink-0 animate-spin" />}
      {view.label}
      {view.tone === 'warning' && <span className="text-slate-400">· 将自动更新</span>}
    </p>
  )
}

export default function UnifiedSidebar({ onOpenSettings, onOpenCognition }: { onOpenSettings: () => void; onOpenCognition?: () => void }) {
  const projects = useStore(projectStore, s => s.projects)
  const currentProjectId = useStore(projectStore, s => s.currentProjectId)
  const currentDetail = useStore(projectStore, s => s.currentDetail)
  const indexActivities = useStore(projectStore, s => s.indexActivities)
  const loadingProject = useStore(projectStore, s => s.loading)
  const chatProjectId = useStore(chatStore, s => s.projectId)
  const conversationId = useStore(chatStore, s => s.conversationId)
  const tree = useStore(conversationTreeStore)
  const sidebarUi = useStore(sidebarUiStore)
  const [importOpen, setImportOpen] = useState(false)
  const [relocate, setRelocate] = useState<ProjectSummary | null>(null)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [rename, setRename] = useState<{ pid: number; cid: string } | null>(null)
  const [renameTitle, setRenameTitle] = useState('')
  const [deleting, setDeleting] = useState<Conversation | null>(null)
  const [deleteBusy, setDeleteBusy] = useState(false)
  const [deleteError, setDeleteError] = useState('')

  const query = sidebarUi.query.trim()
  const searching = query.length > 0
  const showFilters = filtersOpen || sidebarUi.archived

  useEffect(() => {
    if (!tree.loaded) void conversationTreeStore.getState().load({ archived: false })
  }, [tree.loaded])

  useEffect(() => {
    if (sidebarUi.archived && !tree.archivedLoaded) void conversationTreeStore.getState().load({ archived: true })
  }, [sidebarUi.archived, tree.archivedLoaded])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (!query) { conversationTreeStore.getState().clearSearch(); return }
      void conversationTreeStore.getState().search(query, {
        allProjects: sidebarUi.allProjects, archived: sidebarUi.archived, projectId: currentProjectId,
      })
    }, 220)
    return () => window.clearTimeout(timer)
  }, [query, sidebarUi.allProjects, sidebarUi.archived, currentProjectId])

  const searchByProject = useMemo(() => {
    const map = new Map<number, Conversation[]>()
    for (const item of tree.searchResults) {
      const list = map.get(item.project_id) ?? []
      list.push(item)
      map.set(item.project_id, list)
    }
    return map
  }, [tree.searchResults])

  const visibleProjects = useMemo(() => {
    if (!searching) return projects
    const base = sidebarUi.allProjects ? projects : projects.filter(p => p.id === currentProjectId)
    const lower = query.toLowerCase()
    return base.filter(p => p.name.toLowerCase().includes(lower) || searchByProject.has(p.id))
  }, [projects, searching, sidebarUi.allProjects, currentProjectId, query, searchByProject])

  const currentActivity = currentProjectId === null ? undefined : indexActivities[currentProjectId]
  const showIndexing = currentDetail?.status === 'indexing'
    && currentActivity?.phase !== 'unavailable' && currentActivity?.phase !== 'paused'
  const totalSymbols = currentDetail?.symbols ?? 0

  const deleteSelected = async () => {
    if (!deleting) return
    setDeleteBusy(true); setDeleteError('')
    try {
      await deleteConversation(deleting.project_id, deleting.id)
      setDeleting(null)
    } catch (error) {
      setDeleteError(error instanceof Error ? error.message : String(error))
    } finally { setDeleteBusy(false) }
  }

  return (
    <aside className="agent-sidebar unified-sidebar flex h-full min-h-0 w-full shrink-0" aria-label="项目与对话导航" aria-busy={loadingProject || (currentProjectId !== null && !currentDetail)}>
      <div className="sidebar-top">
        <div className="sidebar-top-actions">
          <button type="button" className="sidebar-new-chat" disabled={currentProjectId === null} onClick={() => { if (currentProjectId !== null) void newConversation(currentProjectId) }}>
            <SquarePen size={16} aria-hidden="true" />新建对话
          </button>
          <button type="button" onClick={() => setImportOpen(true)} className="wb-icon-button sidebar-import" title="导入项目并建索引" aria-label="导入项目并建索引"><FolderInput size={17} strokeWidth={1.7} /></button>
        </div>
        <div className="sidebar-search-row">
          <div className="sidebar-search-field">
            <Search size={15} aria-hidden="true" />
            <input
              aria-label="搜索项目或对话"
              placeholder="搜索项目或对话…"
              value={sidebarUi.query}
              onChange={event => sidebarUi.setQuery(event.target.value)}
            />
            {sidebarUi.query && <button type="button" aria-label="清空搜索" onClick={() => sidebarUi.setQuery('')}><X size={14} /></button>}
          </div>
          <button type="button" className="wb-icon-button sidebar-filter-toggle" aria-label="对话筛选" aria-expanded={showFilters} data-active={sidebarUi.allProjects || sidebarUi.archived || undefined} onClick={() => setFiltersOpen(!showFilters)}><SlidersHorizontal size={16} /></button>
        </div>
        {showFilters && (
          <div className="sidebar-search-filters">
            <label><input type="checkbox" checked={sidebarUi.allProjects} onChange={event => sidebarUi.setAllProjects(event.target.checked)} /> 全部项目</label>
            <label><input type="checkbox" checked={sidebarUi.archived} onChange={event => sidebarUi.setArchived(event.target.checked)} /> 已归档</label>
          </div>
        )}
        <StatusLine onRelocate={() => { if (currentDetail) setRelocate(currentDetail) }} />
      </div>

      <div className="sidebar-tree-scroll min-h-0 flex-1 overflow-y-auto" role="region" aria-label="对话列表">
        {tree.error && <p role="alert" className="sidebar-list-error">{tree.error} <button onClick={() => void conversationTreeStore.getState().load({ archived: sidebarUi.archived })}>重试</button></p>}
        {(tree.loading || tree.searchLoading) && <p role="status" className="sidebar-list-status"><Loader2 size={12} className="animate-spin" />更新对话列表…</p>}
        {!searching && !tree.loaded && !tree.loading && projects.length > 0 && <p className="p-3 text-xs leading-6 text-slate-400">正在加载项目对话…</p>}
        {searching && tree.searchError && <p role="alert" className="sidebar-list-error">搜索失败：{tree.searchError} <button type="button" onClick={() => void conversationTreeStore.getState().search(query, { allProjects: sidebarUi.allProjects, archived: sidebarUi.archived, projectId: currentProjectId })}>重试</button></p>}
        {!projects.length && !searching && <p className="p-3 text-xs leading-6 text-slate-400">还没有项目，导入项目后开始对话。</p>}
        {searching && !tree.searchLoading && !visibleProjects.length && <p className="p-3 text-xs leading-6 text-slate-400">没有找到匹配的项目或对话。</p>}

        <div className="sidebar-project-groups sidebar-project-list" role="list" aria-label="项目列表">
          {visibleProjects.map(project => {
            const active = project.id === currentProjectId
            const expanded = sidebarUi.isExpanded(project.id, currentProjectId)
            const searchItems = searchByProject.get(project.id)
            const nameMatched = searching && project.name.toLowerCase().includes(query.toLowerCase())
            const items = searching
              ? (searchItems ?? (nameMatched ? (sidebarUi.archived ? tree.archivedByProject[project.id] : tree.byProject[project.id]) ?? [] : []))
              : (sidebarUi.archived ? tree.archivedByProject[project.id] : tree.byProject[project.id]) ?? []
            const detail = active ? (currentDetail ?? project) : project
            const groups = conversationGroups(items)
            return (
              <section key={project.id} className={`sidebar-project-group${active ? ' active' : ''}`} role="listitem" aria-label={`项目 ${project.name}`}>
                <div className="sidebar-project-group-head">
                  <button
                    type="button"
                    className="sidebar-project-chevron"
                    aria-label={`${expanded ? '折叠' : '展开'}项目 ${project.name}`}
                    aria-expanded={expanded}
                    onClick={() => sidebarUi.toggleProject(project.id, project.id === currentProjectId)}
                  >
                    {expanded ? <ChevronDown size={14} strokeWidth={1.8} aria-hidden="true" /> : <ChevronRight size={14} strokeWidth={1.8} aria-hidden="true" />}
                  </button>
                  <button
                    type="button"
                    className="sidebar-project-toggle"
                    aria-label={project.name}
                    aria-current={active ? 'page' : undefined}
                    title={project.name}
                    onClick={() => { if (!active) void focusProject(project.id); else if (!expanded) sidebarUi.expandProject(project.id) }}
                  >
                    <Folder size={15} strokeWidth={1.7} className="sidebar-project-icon" aria-hidden="true" />
                    <span className="sidebar-project-group-name">{project.name}</span>
                    {active && showIndexing && <span className="sidebar-project-status">索引中</span>}
                  </button>
                  <span className="sidebar-project-count">{items.length}</span>
                  {active && <ProjectActions key={project.id} project={detail} onRelocate={() => setRelocate(detail)} />}
                </div>
                {expanded && (
                  items.length ? groups.map(group => (
                    <section key={group.title} className="sidebar-conversation-group" aria-label={group.title}>
                      <h3>{sidebarUi.archived && <Archive size={12} aria-hidden="true" />}{group.title}</h3>
                      {group.items.map(conversation => {
                        const activeConversation = conversation.id === conversationId && chatProjectId === project.id
                        return (
                          <article key={`${conversation.project_id}:${conversation.id}`} data-conversation-id={conversation.id} data-project-id={conversation.project_id} data-status={conversation.status} className={`conversation-row sidebar-conversation-row ${activeConversation ? 'active' : ''}`}>
                            <div className="sidebar-conversation-main">
                              <button className="sidebar-chat-open" title={`${conversation.title}\n${updatedLabel(conversation.updated_at)}`} type="button" onClick={() => void openConversationAction(conversation.project_id, conversation.id, searching ? conversation.match_request_id : undefined)}>
                                <span className="sidebar-chat-heading">
                                  <span className="sidebar-chat-title">{conversation.pinned && <span className="sidebar-pin" aria-label="已置顶">◆</span>}{conversation.title}</span>
                                  {conversation.status === 'running' ? <span className="sidebar-chat-status" title="生成中" aria-label="生成中"><Loader2 size={12} className="animate-spin" /></span> : conversation.status === 'interrupted' || conversation.status === 'failed' ? <span className="sidebar-chat-status">{conversation.status === 'interrupted' ? '中断' : '失败'}</span> : null}
                                  {conversation.unread && conversation.status !== 'running' && <span className="sidebar-unread" aria-label="有新结果" />}
                                </span>
                                {searching && conversation.snippet && <span className="conversation-preview">{preview(conversation.snippet)}</span>}
                              </button>
                              <ActionMenu label={`对话操作 ${conversation.title}`} className="sidebar-conversation-more" trigger={<MoreHorizontal size={17} />}>
                                {close => <>
                                  <button role="menuitem" onClick={() => { close(); setRename({ pid: conversation.project_id, cid: conversation.id }); setRenameTitle(conversation.title) }}>改名</button>
                                  <button role="menuitem" onClick={() => { void chatStore.getState().updateConversation(conversation.id, { pinned: !conversation.pinned }, conversation.project_id); close() }}>{conversation.pinned ? '取消置顶' : '置顶'}</button>
                                  <button role="menuitem" disabled={conversation.status === 'running'} onClick={() => { void chatStore.getState().updateConversation(conversation.id, { archived: !conversation.archived }, conversation.project_id); close() }}>{conversation.archived ? '恢复归档' : '归档'}</button>
                                  <button role="menuitem" className="sidebar-danger" disabled={conversation.status === 'running'} onClick={() => { close(); setDeleteError(''); setDeleting(conversation) }}>删除对话…</button>
                                </>}
                              </ActionMenu>
                            </div>
                            {rename?.pid === conversation.project_id && rename?.cid === conversation.id && (
                              <form className="mt-2 flex gap-1" onSubmit={event => {
                                event.preventDefault()
                                if (!renameTitle.trim()) return
                                void chatStore.getState().updateConversation(conversation.id, { title: renameTitle }, conversation.project_id)
                                setRename(null)
                              }}>
                                <input aria-label="对话名称" className="wb-input min-w-0 flex-1" value={renameTitle} onChange={event => setRenameTitle(event.target.value)} maxLength={120} autoFocus />
                                <button type="submit" disabled={!renameTitle.trim()} className="text-xs text-accent">保存</button>
                                <button type="button" className="text-xs" onClick={() => setRename(null)}>取消</button>
                              </form>
                            )}
                          </article>
                        )
                      })}
                    </section>
                  )) : <p className="sidebar-project-empty-chats">{searching ? (nameMatched ? '项目名称匹配；展开或搜索会话查看对话。' : '没有匹配的对话。') : '暂无对话'}</p>
                )}
              </section>
            )
          })}
        </div>
        {!searching && !sidebarUi.archived && tree.nextCursor !== null && (
          <button type="button" className="wb-button sidebar-load-more" onClick={() => void conversationTreeStore.getState().load({ archived: false, more: true })} disabled={tree.loadingMore}>
            {tree.loadingMore ? '加载中…' : '加载更多对话'}
          </button>
        )}
        {!searching && sidebarUi.archived && tree.archivedNextCursor !== null && (
          <button type="button" className="wb-button sidebar-load-more" onClick={() => void conversationTreeStore.getState().load({ archived: true, more: true })} disabled={tree.loadingMore}>
            {tree.loadingMore ? '加载中…' : '加载更多已归档对话'}
          </button>
        )}
      </div>

      <div className="sidebar-bottom">
        {!projects.length && <button type="button" className="sidebar-empty-import" onClick={() => setImportOpen(true)}><FolderInput size={17} />导入第一个项目</button>}
        <button type="button" className="sidebar-settings" onClick={onOpenSettings}><Settings size={16} strokeWidth={1.8} aria-hidden="true" />模型设置</button>
        {onOpenCognition && <button type="button" className="sidebar-settings" onClick={onOpenCognition}><Brain size={16} strokeWidth={1.8} aria-hidden="true" />认知画像</button>}
        <p className="sidebar-workspace-status" title={currentDetail?.root_path}>
          {currentDetail ? `${currentDetail.name} · ${currentDetail.files} 文件 · ${totalSymbols} 符号` : projects.length ? '选择一个项目' : '本地工作区'}
        </p>
      </div>

      <ImportProjectDialog open={importOpen} onClose={() => setImportOpen(false)} />
      {relocate && <RelocateProjectDialog key={relocate.id} project={relocate} onClose={() => setRelocate(null)} />}
      <ConfirmDialog
        open={deleting !== null}
        title="删除对话？"
        message={<>
          <p>将删除「{deleting?.title}」及其全部回合，且无法恢复。</p>
          {deleteError && <p role="alert" className="mt-2 text-xs text-danger">{deleteError}</p>}
        </>}
        confirmLabel="删除对话"
        cancelLabel="取消"
        danger
        confirmBusy={deleteBusy}
        onCancel={() => { if (!deleteBusy) setDeleting(null) }}
        onConfirm={() => void deleteSelected()}
      />
    </aside>
  )
}
