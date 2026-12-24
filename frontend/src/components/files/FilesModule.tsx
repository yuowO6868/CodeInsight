/** 中栏文件工作区：内部文件树 + 预览；不改会话、不自动占用右栏。 */
import { useMemo } from 'react'
import { useStore } from 'zustand'
import { ChevronLeft, FileText, Search } from 'lucide-react'
import { projectStore } from '../../store/projectStore'
import { filesViewStore, emptyFileView } from '../../store/filesViewStore'
import { workbenchStore } from '../../store/workbenchStore'
import FileTree from './FileTree'
import FileContent from './FileContent'
import type { FileEntry } from '../../api/types'

export default function FilesModule() {
  const projectId = useStore(projectStore, s => s.currentProjectId)
  const files = useStore(projectStore, s => s.files)
  const detail = useStore(projectStore, s => s.currentDetail)
  const view = useStore(filesViewStore, s => (projectId === null ? emptyFileView : s.byProject[projectId] ?? emptyFileView))

  const selected = useMemo(() => files.find(file => file.path === view.selectedPath) ?? null, [files, view.selectedPath])

  if (projectId === null) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 p-8 text-center text-sm text-slate-400">
        <FileText size={22} aria-hidden="true" />
        <p>先选择一个项目，再浏览文件。</p>
      </div>
    )
  }

  const selectFile = (file: FileEntry, lineno = 1) => {
    filesViewStore.getState().selectFile(projectId, file.path, lineno)
  }
  const openInRight = () => {
    if (!selected) return
    const line = view.selectedLine ?? 1
    workbenchStore.getState().selectFile(
      selected.path, line,
      selected.workspace_unavailable ? detail?.head_commit ?? null : null,
      undefined,
      selected.workspace_unavailable ? 'index' : 'workspace',
    )
  }

  return (
    <div className="files-module" data-selected={view.selectedPath ? 'true' : 'false'}>
      <section className="files-tree-pane" aria-label="项目文件">
        <header className="files-tree-header">
          <p className="text-[11px] font-semibold tracking-wide text-slate-400">项目文件</p>
          <div className="sidebar-search-field">
            <Search size={13} strokeWidth={1.8} className="shrink-0 text-slate-400" aria-hidden="true" />
            <input
              aria-label="搜索文件或符号"
              placeholder="搜索文件或符号…"
              value={view.filter}
              onChange={event => filesViewStore.getState().setFilter(projectId, event.target.value)}
            />
          </div>
        </header>
        <FileTree
          projectId={projectId}
          files={files}
          filter={view.filter}
          selectedPath={view.selectedPath}
          expandedDirs={view.expandedDirs}
          expandedFiles={view.expandedFiles}
          onToggleDir={path => filesViewStore.getState().toggleDir(projectId, path)}
          onToggleFile={path => filesViewStore.getState().toggleFile(projectId, path)}
          onSelectFile={selectFile}
        />
      </section>
      <section className="files-preview-pane" aria-label="文件预览">
        {selected ? (
          <>
            <button type="button" className="files-narrow-back wb-button" onClick={() => filesViewStore.getState().selectFile(projectId, null)}>
              <ChevronLeft size={13} aria-hidden="true" />文件列表
            </button>
            <FileContent
              key={`${selected.path}:${view.selectedLine ?? 1}`}
              projectId={projectId}
              path={selected.path}
              line={view.selectedLine ?? 1}
              version={selected.workspace_unavailable ? detail?.head_commit ?? null : null}
              sourceKind={selected.workspace_unavailable ? 'index' : 'workspace'}
              onOpenRight={openInRight}
            />
          </>
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-2 p-8 text-center text-xs leading-6 text-slate-400">
            <FileText size={22} aria-hidden="true" />
            <p>从左侧文件树选择一个文件开始阅读。</p>
            <p className="text-[11px]">打开文件只更新这块预览，不会改动当前对话或右侧材料页签。</p>
          </div>
        )}
      </section>
    </div>
  )
}
