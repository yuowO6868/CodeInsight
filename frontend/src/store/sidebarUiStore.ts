/** 侧栏展示状态：项目展开/折叠、搜索范围、归档过滤；与项目/会话选择解耦。 */
import { createStore } from 'zustand'
import { hotState } from './hotState'

interface SidebarUiStore {
  expanded: Record<number, boolean>
  query: string
  allProjects: boolean
  archived: boolean
  toggleProject: (projectId: number, fallback: boolean) => void
  expandProject: (projectId: number) => void
  setQuery: (query: string) => void
  setAllProjects: (allProjects: boolean) => void
  setArchived: (archived: boolean) => void
  isExpanded: (projectId: number, currentProjectId: number | null) => boolean
  removeProject: (projectId: number) => void
}

function readSaved() {
  try {
    if (typeof localStorage === 'undefined') return {}
    const raw = JSON.parse(localStorage.getItem('ci.sidebar.v1') || '{}')
    return { expanded: raw.expanded && typeof raw.expanded === 'object' ? raw.expanded : {} }
  } catch { return {} }
}

export const sidebarUiStore = hotState(import.meta.hot, 'sidebarUi', () => {
  const store = createStore<SidebarUiStore>((set, get) => ({
    expanded: readSaved().expanded ?? {},
    query: '', allProjects: true, archived: false,
    toggleProject: (projectId, fallback) => set(state => ({
      expanded: { ...state.expanded, [projectId]: !(state.expanded[projectId] ?? fallback) },
    })),
    expandProject: projectId => set(state => ({ expanded: { ...state.expanded, [projectId]: true } })),
    setQuery: query => set({ query }),
    setAllProjects: allProjects => set({ allProjects }),
    setArchived: archived => set({ archived }),
    isExpanded: (projectId, currentProjectId) => {
      const value = get().expanded[projectId]
      return value === undefined ? projectId === currentProjectId : value
    },
    removeProject: projectId => set(state => {
      const expanded = { ...state.expanded }; delete expanded[projectId]
      return { expanded }
    }),
  }))
  store.subscribe(state => {
    if (typeof localStorage === 'undefined') return
    try { localStorage.setItem('ci.sidebar.v1', JSON.stringify({ expanded: state.expanded })) } catch { /* 展开偏好非关键，失败不阻塞 */ }
  })
  return store
})
