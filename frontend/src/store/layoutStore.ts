import { createStore } from 'zustand'
import { persistenceStore } from './persistence'
import { hotState } from './hotState'

export const LEFT_DEFAULT = 296
export const RIGHT_DEFAULT = 420
const LEFT_MIN = 248
const LEFT_MAX = 360
const RIGHT_MIN = 340
const RIGHT_MAX = 720

interface Layout {
  left: boolean; right: boolean; full: boolean; leftWidth: number; rightWidth: number
  viewport: number; resizing: boolean
  toggleLeft: () => void; toggleRight: () => void; showRight: () => void
  toggleFull: () => void; resize: (side: 'left' | 'right', width: number) => void
  dragSidebar: (side: 'left' | 'right', width: number, opening: boolean) => void
  reset: () => void
  setViewport: (viewport: number) => void
}
const initialViewport = typeof innerWidth === 'number' ? innerWidth : 1440
const clampLeft = (width: unknown) => Math.max(LEFT_MIN, Math.min(LEFT_MAX, Number(width) || LEFT_DEFAULT))
const clampRight = (width: unknown) => Math.max(RIGHT_MIN, Math.min(RIGHT_MAX, Number(width) || RIGHT_DEFAULT))
const defaults = () => {
  const width = typeof innerWidth === 'number' ? innerWidth : 1440
  return { left: width >= 1280, right: width >= 1100, full: false, leftWidth: LEFT_DEFAULT, rightWidth: RIGHT_DEFAULT }
}
function saved() {
  try {
    const raw = JSON.parse(localStorage.getItem('ci.layout.v2') || localStorage.getItem('ci.layout.v1') || '{}')
    return {
      ...defaults(), ...raw, full: false,
      leftWidth: clampLeft(raw.leftWidth),
      rightWidth: clampRight(raw.rightWidth),
    }
  } catch { return defaults() }
}
export const layoutStore = hotState(import.meta.hot, 'layout', () => {
  const store = createStore<Layout>((set) => ({
    ...saved(), viewport: initialViewport, resizing: false,
    toggleLeft: () => set((s) => ({ left: !s.left, full: false })),
    toggleRight: () => set((s) => ({ right: !s.right, full: false })),
    showRight: () => set({ right: true }),
    toggleFull: () => set((s) => ({ full: !s.full, right: true })),
    resize: (side, width) => set(side === 'left'
      ? { leftWidth: clampLeft(width) }
      : { rightWidth: clampRight(width) }),
    dragSidebar: (side, width, opening) => set(() => {
      // 关闭时保留上次宽度；重新展开后再进入正常的尺寸调整。
      if (width < (opening ? 48 : 64)) return side === 'left'
        ? { left: false }
        : { right: false, full: false }
      return side === 'left'
        ? { left: true, full: false, leftWidth: clampLeft(width) }
        : { right: true, full: false, rightWidth: clampRight(width) }
    }),
    reset: () => set(defaults()),
    setViewport: (viewport) => set((s) => ({ viewport, ...(viewport < 1280 && s.viewport >= 1280 ? { left: false } : {}) })),
  }))
  store.subscribe((state) => {
    if (typeof localStorage === 'undefined') return
    try {
      const { left, right, leftWidth, rightWidth } = state
      localStorage.setItem('ci.layout.v2', JSON.stringify({ left, right, leftWidth, rightWidth }))
    } catch { persistenceStore.setState({ error: '布局偏好保存失败，刷新后可能恢复默认布局。' }) }
  })
  return store
})
