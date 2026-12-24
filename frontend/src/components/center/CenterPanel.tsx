/**
 * 中栏：对话 / 关系图 / 变更时间线。
 *
 * 三屏共用一个标签栏，因为它们是「同一次探索」的三种视图：
 * 问出来的符号可以直接丢进关系图（右栏符号卡上的按钮），
 * 时间线里的变更又能点回文件与符号。
 */
import type { CSSProperties } from 'react'
import { useStore } from 'zustand'
import { Files, History, MessageSquare, Share2 } from 'lucide-react'
import type { Citation } from '../../api/types'
import { viewStore, type CenterTab } from '../../store/viewStore'
import ChatWindow from '../chat/ChatWindow'
import FilesModule from '../files/FilesModule'
import GraphView from '../graph/GraphView'
import TimelineView from '../timeline/TimelineView'
import { layoutStore } from '../../store/layoutStore'

const TABS: Array<{ id: CenterTab; label: string; icon: typeof MessageSquare }> = [
  { id: 'chat', label: '对话', icon: MessageSquare },
  { id: 'files', label: '文件', icon: Files },
  { id: 'graph', label: '关系图', icon: Share2 },
  { id: 'timeline', label: '时间线', icon: History },
]

export function CenterNavigation() {
  const centerTab = useStore(viewStore, (s) => s.centerTab)

  return (
    <nav aria-label="工作台视图" className="wb-view-navigation" style={{ '--active-view': TABS.findIndex(tab => tab.id === centerTab) } as CSSProperties}>
      {TABS.map(({ id, label, icon: Icon }) => {
        const active = centerTab === id
        return (
          <button
            key={id}
            type="button"
            onClick={() => {
              viewStore.getState().setCenterTab(id)
              // 模块切换只改变中栏；窄屏单栏模式若右栏正占满，收起右栏以露出中栏。
              if (layoutStore.getState().viewport < 1100 && layoutStore.getState().right) layoutStore.setState({ right: false, full: false })
              else layoutStore.setState({ full: false })
            }}
            aria-current={active ? 'page' : undefined}
            className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs transition-colors ${
              active
                ? 'text-accent'
                : 'text-slate-500 hover:bg-slate-50 hover:text-slate-700'
            }`}
          >
            <Icon size={13} strokeWidth={1.8} />
            {label}
          </button>
        )
      })}
    </nav>
  )
}

export default function CenterPanel({ onOpenCitation }: { onOpenCitation: (c: Citation) => void }) {
  const centerTab = useStore(viewStore, (s) => s.centerTab)
  return (
    <section className="flex h-full min-h-0 min-w-0 flex-1 flex-col bg-bg">
      <div className="relative min-h-0 flex-1">
        <div
          className={centerTab === 'chat' ? 'h-full wb-view-enter' : 'pointer-events-none invisible absolute inset-0'}
          aria-hidden={centerTab !== 'chat'}
        >
          <ChatWindow onOpenCitation={onOpenCitation} />
        </div>
        {centerTab === 'files' && <div className="h-full wb-view-enter" key="files"><FilesModule /></div>}
        {centerTab === 'graph' && <div className="h-full wb-view-enter" key="graph"><GraphView /></div>}
        {centerTab === 'timeline' && <div className="h-full wb-view-enter" key="timeline"><TimelineView /></div>}
      </div>
    </section>
  )
}
