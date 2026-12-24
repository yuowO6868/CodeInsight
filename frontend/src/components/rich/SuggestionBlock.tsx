/**
 * 回答结束后的下一步建议：只发送预定义的追问文本，不执行模型给出的代码。
 */
import { memo } from 'react'
import { ArrowRight } from 'lucide-react'
import { useStore } from 'zustand'
import type { SuggestionSpec } from './blocks'
import { chatStore } from '../../store/chatStore'
import { projectStore } from '../../store/projectStore'

export const SuggestionBlock = memo(function SuggestionBlock({ spec }: { spec: SuggestionSpec }) {
  const projectId = useStore(projectStore, s => s.currentProjectId)
  const busy = useStore(chatStore, s => s.streaming || s.loading)
  return (
    <nav className="rich-block rich-suggestions" data-rich-block="suggestion" aria-label="下一步建议">
      <p className="rich-suggestions-label">接着可以问</p>
      <div className="rich-suggestions-list">
        {spec.items.map((item, index) => (
          <button
            key={`${index}-${item.label}`}
            type="button"
            disabled={projectId === null || busy}
            onClick={() => {
              if (projectId === null) return
              void chatStore.getState().sendMessage(projectId, item.question, { preserveDraft: true })
            }}
          >
            <span>{item.label}</span>
            <ArrowRight size={14} aria-hidden="true" />
          </button>
        ))}
      </div>
    </nav>
  )
})

export default SuggestionBlock
