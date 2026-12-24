/**
 * 输入区开发模式开关：默认关闭、本地持久化、随请求写入 QueryRequest。
 * 与联网开关同一套偏好机制（localStorage），缺省行为不改变普通问答。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createStore } from 'zustand'
import { createChatActions } from '../src/store/chatStore'
import { api } from '../src/api/dataSource'
import type { ChatStore } from '../src/store/types'

function memoryStorage(): Storage {
  const data = new Map<string, string>()
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, String(value))
    },
    removeItem: (key: string) => {
      data.delete(key)
    },
    clear: () => data.clear(),
    key: (index: number) => Array.from(data.keys())[index] ?? null,
    get length() {
      return data.size
    },
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function makeStore() {
  return createStore<ChatStore>((set, get) => ({
    messages: [],
    streaming: false,
    conversationId: '',
    _abortController: null,
    ...createChatActions(set, get),
  }))
}

describe('输入区开发模式开关', () => {
  it('缺省关闭，开启/关闭写入本地偏好并反映到状态', () => {
    const storage = memoryStorage()
    vi.stubGlobal('localStorage', storage)
    const store = makeStore()
    expect(store.getState().devMode).toBe(false)
    store.getState().setDevMode(true)
    expect(store.getState().devMode).toBe(true)
    expect(localStorage.getItem('ci.dev.enabled')).toBe('1')
    store.getState().setDevMode(false)
    expect(store.getState().devMode).toBe(false)
    expect(localStorage.getItem('ci.dev.enabled')).toBe('0')
  })

  it('发送时把 dev_mode 写入请求（附带提醒字段），普通问答缺省为 false', async () => {
    const spy = vi.spyOn(api, 'streamQuery').mockImplementation(async () => ({ aborted: true }))
    const store = makeStore()

    await store.getState().sendMessage(1, '普通问题')
    expect(spy.mock.calls[0][0].dev_mode).toBe(false)

    store.getState().setDevMode(true)
    await store.getState().sendMessage(1, '给入口加一个限流函数')
    expect(spy.mock.calls[1][0].dev_mode).toBe(true)
  })

  it('显式传入 devMode 可覆盖本地开关（供“转为普通问答”等调用方使用）', async () => {
    const spy = vi.spyOn(api, 'streamQuery').mockImplementation(async () => ({ aborted: true }))
    const store = makeStore()
    store.getState().setDevMode(true)
    await store.getState().sendMessage(1, '当作普通问题回答', { devMode: false })
    expect(spy.mock.calls[0][0].dev_mode).toBe(false)
  })
})
