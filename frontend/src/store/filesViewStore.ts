/** 中栏文件模块状态：按项目保存，与当前会话和右栏材料完全独立。 */
import { createStore } from 'zustand'
import { hotState } from './hotState'

export interface ProjectFileView {
  selectedPath: string | null
  selectedLine: number | null
  filter: string
  expandedDirs: Record<string, boolean>
  expandedFiles: Record<string, boolean>
}

const EMPTY: ProjectFileView = { selectedPath: null, selectedLine: null, filter: '', expandedDirs: {}, expandedFiles: {} }

interface FilesViewStore {
  byProject: Record<number, ProjectFileView>
  selectFile: (projectId: number, path: string | null, line?: number | null) => void
  setFilter: (projectId: number, filter: string) => void
  toggleDir: (projectId: number, path: string) => void
  toggleFile: (projectId: number, path: string) => void
  clearProject: (projectId: number) => void
}

export const filesViewStore = hotState(import.meta.hot, 'filesView', () => createStore<FilesViewStore>((set) => ({
  byProject: {},
  selectFile: (projectId, path, line = null) => set(state => ({
    byProject: { ...state.byProject, [projectId]: { ...(state.byProject[projectId] ?? EMPTY), selectedPath: path, selectedLine: path ? line ?? 1 : null } },
  })),
  setFilter: (projectId, filter) => set(state => ({
    byProject: { ...state.byProject, [projectId]: { ...(state.byProject[projectId] ?? EMPTY), filter } },
  })),
  toggleDir: (projectId, path) => set(state => {
    const current = state.byProject[projectId] ?? EMPTY
    return { byProject: { ...state.byProject, [projectId]: { ...current, expandedDirs: { ...current.expandedDirs, [path]: !current.expandedDirs[path] } } } }
  }),
  toggleFile: (projectId, path) => set(state => {
    const current = state.byProject[projectId] ?? EMPTY
    return { byProject: { ...state.byProject, [projectId]: { ...current, expandedFiles: { ...current.expandedFiles, [path]: !current.expandedFiles[path] } } } }
  }),
  clearProject: projectId => set(state => {
    const byProject = { ...state.byProject }; delete byProject[projectId]
    return { byProject }
  }),
})))

export const emptyFileView = EMPTY
