/** 新建对话启动界面的项目选择器：搜索、切换项目、创建项目或暂不在项目中工作。 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useStore } from 'zustand'
import { Check, ChevronDown, Folder, FolderPlus, Search, UserMinus } from 'lucide-react'
import { chatStore } from '../../store/chatStore'
import { projectStore } from '../../store/projectStore'
import { chooseComposeProject } from '../../store/workspaceActions'
import ImportProjectDialog from '../tree/ImportProjectDialog'

export default function ProjectSelector() {
  const projects = useStore(projectStore, s => s.projects)
  const selectedId = useStore(chatStore, s => s.composeProjectId)
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [importOpen, setImportOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const selected = selectedId === null ? null : projects.find(project => project.id === selectedId) ?? null
  const label = selected?.name ?? (projects.length ? '不在项目中工作' : '选择项目')
  const filtered = useMemo(() => {
    const text = query.trim().toLowerCase()
    return text ? projects.filter(project => project.name.toLowerCase().includes(text) || project.root_path.toLowerCase().includes(text)) : projects
  }, [projects, query])

  const toggle = () => {
    if (open) setQuery('')
    setOpen(value => !value)
  }

  const pick = (projectId: number | null) => {
    setOpen(false)
    setQuery('')
    void chooseComposeProject(projectId)
  }

  const createProject = () => {
    setOpen(false)
    setQuery('')
    setImportOpen(true)
  }

  return (
    <div className="project-selector" ref={rootRef}>
      <button
        type="button"
        className="project-selector-trigger"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`选择对话项目：${label}`}
        onClick={toggle}
      >
        {selected ? <Folder size={14} strokeWidth={1.8} aria-hidden="true" /> : <UserMinus size={14} strokeWidth={1.8} aria-hidden="true" />}
        <span className="truncate">{label}</span>
        <ChevronDown size={13} aria-hidden="true" className={open ? 'rotate-180 transition-transform' : 'transition-transform'} />
      </button>
      {open && (
        <div className="project-selector-popover">
          <div className="project-selector-search">
            <Search size={13} strokeWidth={1.8} aria-hidden="true" />
            <input
              autoFocus
              aria-label="搜索项目"
              placeholder="搜索项目…"
              value={query}
              onChange={event => setQuery(event.target.value)}
            />
          </div>
          <div role="listbox" aria-label="项目列表" className="project-selector-list">
            {filtered.length ? filtered.map(project => {
              const active = project.id === selectedId
              const chosen = project.id === selectedId
              return (
                <button
                  key={project.id}
                  type="button"
                  role="option"
                  aria-selected={chosen}
                  className={`project-selector-option${active ? ' active' : ''}`}
                  onClick={() => pick(project.id)}
                >
                  <Folder size={14} strokeWidth={1.7} aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate text-left">{project.name}</span>
                  {chosen && <Check size={14} aria-hidden="true" />}
                </button>
              )
            }) : <p className="project-selector-empty">没有匹配的项目。</p>}
          </div>
          <div className="project-selector-footer">
            <button type="button" onClick={createProject}>
              <FolderPlus size={14} strokeWidth={1.8} aria-hidden="true" />创建项目
            </button>
            <button type="button" className={selectedId === null ? 'active' : undefined} onClick={() => pick(null)}>
              <UserMinus size={14} strokeWidth={1.8} aria-hidden="true" />不在项目中工作
            </button>
          </div>
        </div>
      )}
      <ImportProjectDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={projectId => { void chooseComposeProject(projectId) }}
      />
    </div>
  )
}
