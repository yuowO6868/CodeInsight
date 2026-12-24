/** 左侧项目/会话树的数据源：独立于当前打开的会话，切换会话不清空树。 */
import { createStore } from 'zustand'
import { hotState } from './hotState'
import * as conversationsApi from '../api/conversations'
import type { Conversation } from '../api/types'

const PAGE_LIMIT = 60

function groupByProject(items: Conversation[], archived: boolean): Record<number, Conversation[]> {
  const grouped: Record<number, Conversation[]> = {}
  const seen = new Set<string>()
  for (const item of items) {
    if (Boolean(item.archived) !== archived) continue
    const key = `${item.project_id}:${item.id}`
    if (seen.has(key)) continue
    seen.add(key)
    ;(grouped[item.project_id] ??= []).push(item)
  }
  return grouped
}

export interface ConversationTreeStore {
  byProject: Record<number, Conversation[]>
  archivedByProject: Record<number, Conversation[]>
  nextCursor: number | null
  archivedNextCursor: number | null
  loading: boolean
  loadingMore: boolean
  error: string
  loaded: boolean
  archivedLoaded: boolean
  load: (options?: { archived?: boolean; more?: boolean; silent?: boolean }) => Promise<void>
  refresh: (silent?: boolean) => Promise<void>
  search: (query: string, options?: { allProjects?: boolean; archived?: boolean; projectId?: number | null }) => Promise<void>
  searchResults: Conversation[]
  searchLoading: boolean
  searchError: string
  searchKey: string
  clearSearch: () => void
  upsert: (conversation: Conversation) => void
  patchLocal: (projectId: number, conversationId: string, patch: Partial<Conversation>) => void
  removeLocal: (projectId: number, conversationId: string) => void
  removeProject: (projectId: number) => void
}

let listToken = 0
let searchToken = 0

export const conversationTreeStore = hotState(import.meta.hot, 'conversationTree', () => createStore<ConversationTreeStore>((set, get) => {
  return {
    byProject: {}, archivedByProject: {}, nextCursor: null, archivedNextCursor: null,
    loading: false, loadingMore: false, error: '', loaded: false, archivedLoaded: false,
    searchResults: [], searchLoading: false, searchError: '', searchKey: '',

    load: async ({ archived = false, more = false, silent = false } = {}) => {
      if (more && !silent) set({ loadingMore: true })
      else if (!silent) set({ loading: true, error: '' })
      const token = more ? listToken : ++listToken
      const state = get()
      const cursor = more ? (archived ? state.archivedNextCursor : state.nextCursor) ?? 0 : 0
      const existing = archived
        ? Object.values(state.archivedByProject).reduce((sum, list) => sum + list.length, 0)
        : Object.values(state.byProject).reduce((sum, list) => sum + list.length, 0)
      const params = new URLSearchParams({
        q: '', archived: String(archived), cursor: String(cursor),
        limit: String(more ? PAGE_LIMIT : Math.min(100, Math.max(PAGE_LIMIT, existing))),
      })
      try {
        const page = await conversationsApi.listConversations(params)
        if (token !== listToken && !more) return
        if (more && token !== listToken) return
        set(current => {
          const map = archived ? current.archivedByProject : current.byProject
          const incoming = groupByProject(page.items, archived)
          let merged: Record<number, Conversation[]>
          if (more) {
            merged = { ...map }
            for (const [pid, items] of Object.entries(incoming)) {
              const key = Number(pid)
              merged[key] = [...(map[key] ?? []), ...items]
            }
          } else {
            merged = incoming
          }
          return archived
            ? { archivedByProject: merged, archivedNextCursor: page.next_cursor, archivedLoaded: true, loadingMore: false, loading: false, error: '' }
            : { byProject: merged, nextCursor: page.next_cursor, loaded: true, loadingMore: false, loading: false, error: '' }
        })
      } catch (cause) {
        if (more || token === listToken) set({ loading: false, loadingMore: false, error: cause instanceof Error ? cause.message : String(cause) })
      }
    },

    refresh: async (silent = false) => {
      if (get().loading) return
      await get().load({ archived: false, silent })
      if (get().archivedLoaded) await get().load({ archived: true, silent })
    },

    search: async (query, { allProjects = true, archived = false, projectId = null } = {}) => {
      const text = query.trim()
      const key = `${text}:${allProjects}:${archived}:${projectId ?? ''}`
      if (text !== get().searchKey) set({ searchKey: text, searchResults: [], searchError: '' })
      if (!text) {
        searchToken++
        set({ searchResults: [], searchLoading: false, searchError: '', searchKey: '' })
        return
      }
      const token = ++searchToken
      set({ searchLoading: true, searchError: '' })
      const params = new URLSearchParams({ q: text, archived: String(archived), cursor: '0', limit: '60' })
      if (!allProjects && projectId !== null) params.set('project_id', String(projectId))
      try {
        const page = await conversationsApi.listConversations(params)
        if (token !== searchToken) return
        set({ searchResults: page.items, searchLoading: false, searchError: '', searchKey: key })
      } catch (cause) {
        if (token !== searchToken) return
        set({ searchLoading: false, searchError: cause instanceof Error ? cause.message : String(cause) })
      }
    },

    clearSearch: () => { searchToken++; set({ searchResults: [], searchLoading: false, searchError: '', searchKey: '' }) },

    upsert: conversation => set(state => {
      const list = state.byProject[conversation.project_id] ?? []
      const next = conversation.archived
        ? list.filter(item => item.id !== conversation.id)
        : [conversation, ...list.filter(item => item.id !== conversation.id)]
      return {
        byProject: { ...state.byProject, [conversation.project_id]: next },
        loaded: true,
      }
    }),

    patchLocal: (pid, cid, patch) => set(state => {
      const update = (items: Conversation[]) => items
        .map(item => item.project_id === pid && item.id === cid ? { ...item, ...patch } : item)
      const active = state.byProject[pid] ?? []
      const archived = state.archivedByProject[pid] ?? []
      const found = active.find(item => item.id === cid) ?? archived.find(item => item.id === cid)
      const result: Partial<ConversationTreeStore> = {}
      if (patch.archived !== undefined && found) {
        const updated = { ...found, ...patch }
        if (updated.archived) {
          result.byProject = { ...state.byProject, [pid]: update(active).filter(item => !item.archived) }
          result.archivedByProject = { ...state.archivedByProject, [pid]: [updated, ...archived.filter(item => item.id !== cid)] }
        } else {
          result.byProject = { ...state.byProject, [pid]: [updated, ...update(active).filter(item => item.id !== cid)] }
          result.archivedByProject = { ...state.archivedByProject, [pid]: archived.filter(item => item.id !== cid) }
        }
      } else {
        if (state.byProject[pid]) result.byProject = { ...state.byProject, [pid]: update(active) }
        if (state.archivedByProject[pid]) result.archivedByProject = { ...state.archivedByProject, [pid]: update(archived) }
      }
      return {
        ...result,
        searchResults: patch.archived !== undefined
          ? state.searchResults.filter(item => !(item.project_id === pid && item.id === cid))
          : update(state.searchResults),
      }
    }),

    removeLocal: (pid, cid) => set(state => ({
      byProject: { ...state.byProject, [pid]: (state.byProject[pid] ?? []).filter(item => item.id !== cid) },
      archivedByProject: { ...state.archivedByProject, [pid]: (state.archivedByProject[pid] ?? []).filter(item => item.id !== cid) },
      searchResults: state.searchResults.filter(item => !(item.project_id === pid && item.id === cid)),
    })),

    removeProject: pid => set(state => {
      const byProject = { ...state.byProject }; delete byProject[pid]
      const archivedByProject = { ...state.archivedByProject }; delete archivedByProject[pid]
      return { byProject, archivedByProject, searchResults: state.searchResults.filter(item => item.project_id !== pid) }
    }),
  }
}))
