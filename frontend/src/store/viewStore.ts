/**
 * 中栏视图状态：对话 / 文件 / 关系图 / 变更时间线。
 *
 * `centerTab` 是全局工作区状态，不属于某个会话，也不随项目/会话切换重置；
 * 其余字段是当前项目的关系图/时间线数据，切项目时由 `resetProjectData` 清理。
 */
import { createStore } from 'zustand'
import { hotState } from './hotState'

export type CenterTab = 'chat' | 'files' | 'graph' | 'timeline'

export interface ViewStore {
  timelineExpanded: string | null
  timelineScroll: number
  graphHistory: (string | null)[]
  graphMode: string
  setTimelineExpanded: (value: string | null | ((current: string | null) => string | null)) => void
  centerTab: CenterTab
  /** 关系图中心；null = 打开时的当前符号，仍没有就以概览图打开。 */
  graphFocus: string | null
  /** 每次「打开关系图」自增：已在图上时再点一次也要重新定位。 */
  graphRequest: number

  setCenterTab: (tab: CenterTab) => void
  openGraph: (qualname?: string | null) => void
  openTimeline: () => void
  openFiles: () => void
  setGraphFocus: (qualname: string | null) => void
  resetProjectData: () => void
}

const projectDataReset = {
  graphFocus: null, graphRequest: 0, timelineExpanded: null, timelineScroll: 0,
  graphHistory: [], graphMode: 'reading',
}

export const viewStore = hotState(import.meta.hot, 'views', () => createStore<ViewStore>((set) => ({
  ...projectDataReset,
  centerTab: 'chat',
  setTimelineExpanded: value => set(s => ({ timelineExpanded: typeof value === 'function' ? value(s.timelineExpanded) : value })),
  setCenterTab: (tab) => set({ centerTab: tab }),
  openGraph: (qualname = null) =>
    set((s) => ({ centerTab: 'graph', graphFocus: qualname, graphRequest: s.graphRequest + 1 })),
  openTimeline: () => set({ centerTab: 'timeline' }),
  openFiles: () => set({ centerTab: 'files' }),
  setGraphFocus: (qualname) => set({ graphFocus: qualname }),
  resetProjectData: () => set(projectDataReset),
})))
