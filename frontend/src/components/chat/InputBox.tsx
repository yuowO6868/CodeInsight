/**
 * 输入框：Enter 发送、Shift+Enter 换行；流式进行中变为"停止"。
 * 左下角两个模式开关——"开发"（本轮强制作为开发任务出执行计划）与"联网"；
 * 右下角是发送/停止按钮。多行输入默认给足高度，长需求不用在手写框里挤。
 */
import { useLayoutEffect, useRef } from 'react'
import { useStore } from 'zustand'
import { BookOpen, Code2, Globe, Pin, RotateCcw, Send, Square, X } from 'lucide-react'
import { chatStore } from '../../store/chatStore'
import { projectStore } from '../../store/projectStore'
import { workbenchStore } from '../../store/workbenchStore'

export default function InputBox() {
  const streaming = useStore(chatStore, (s) => s.streaming)
  const composing = useStore(chatStore, (s) => s.composing)
  const composeProjectId = useStore(chatStore, (s) => s.composeProjectId)
  const currentProjectId = useStore(projectStore, (s) => s.currentProjectId)
  const projectId = composing ? composeProjectId : (currentProjectId ?? composeProjectId ?? null)
  const reading = useStore(workbenchStore, (s) => s.reading)
  const mode = useStore(workbenchStore, (s) => s.readingMode)
  const value = useStore(chatStore, (s) => s.draft)
  const loading = useStore(chatStore, (s) => s.loading)
  const webEnabled = useStore(chatStore, (s) => s.webEnabled)
  const devMode = useStore(chatStore, (s) => s.devMode)
  const readingTitle = reading ? reading.kind === 'knowledge'
    ? `${reading.title ?? reading.topic_id}${reading.section_title ? ` · ${reading.section_title}` : ''}`
    : `${reading.path}:${reading.lineno}${reading.end_lineno ? `–${reading.end_lineno}` : ''}` : ''
  const setValue = chatStore.getState().setDraft
  const taRef = useRef<HTMLTextAreaElement>(null)
  useLayoutEffect(() => {
    const el = taRef.current
    if (el) { el.style.height = 'auto'; el.style.height = `${Math.min(220, Math.max(84, el.scrollHeight))}px` }
  }, [value])

  const submit = () => {
    const question = value.trim()
    if (!question || streaming || projectId === null) return
    setValue('')
    void chatStore.getState().sendMessage(projectId, question)
    taRef.current?.focus()
  }

  return (
    <div className="chat-composer">
      {(reading || mode !== 'follow') && <div className="reading-context" role="group" aria-label="提问关联">
        {reading ? <>
          <details className="reading-target"><summary title={readingTitle} aria-label={reading.preview ? '查看选区' : '查看关联材料'}>
            {reading.kind === 'knowledge' ? <BookOpen size={14} aria-hidden="true" /> : <Code2 size={14} aria-hidden="true" />}
            <span>{reading.kind === 'knowledge' ? reading.section_title ?? reading.title ?? reading.topic_id : `${reading.path.split('/').at(-1)}:${reading.lineno}${reading.end_lineno ? `–${reading.end_lineno}` : ''}`}</span>
          </summary><div className="reading-target-preview"><p>{readingTitle}</p>{reading.preview && <pre>{reading.preview}</pre>}</div></details>
          <button type="button" aria-label="固定提问目标" aria-pressed={mode === 'fixed'} title={mode === 'fixed' ? '已固定；点击恢复跟随阅读' : '固定提问目标'} className="wb-icon-button" onClick={() => mode === 'fixed' ? workbenchStore.getState().followReading() : workbenchStore.getState().fixReading()}><Pin size={14} /></button>
          <button type="button" aria-label="取消关联" title="取消关联" className="wb-icon-button" onClick={() => workbenchStore.getState().setReading(null)}><X size={15} /></button>
        </> : <button type="button" className="wb-button" title="重新关联当前阅读的材料" onClick={() => workbenchStore.getState().followReading()}><RotateCcw size={14} />跟随阅读</button>}
      </div>}
      <div className="flex flex-col gap-2 rounded-3xl border border-[var(--chat-input-border)] bg-[var(--chat-input-background)] px-4 pb-2.5 pt-3 shadow-[var(--chat-input-shadow)]">
        <textarea
          ref={taRef}
          rows={3}
          className="max-h-[220px] min-h-[84px] w-full flex-1 resize-none bg-transparent text-[15px] leading-7 text-slate-800 outline-none placeholder:text-slate-400"
          placeholder={
            projectId === null
              ? composing ? '选择或创建项目后开始对话…' : '先在左栏选择一个项目…'
              : reading?.selection ? '这段内容，你想了解什么？' : reading ? '针对当前材料继续问…' : '问代码，或探索一个概念…'
          }
          value={value}
          disabled={loading || projectId === null}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              submit()
            }
          }}
        />
        <div className="flex items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2" role="group" aria-label="提问模式">
            <button
              type="button"
              aria-pressed={devMode}
              aria-label={devMode ? '开发模式已开启' : '开发模式已关闭'}
              title={devMode ? '开发模式：本轮强制生成待批准的执行任务（点击关闭）' : '开启后本轮强制作为开发任务提交执行计划'}
              onClick={() => chatStore.getState().setDevMode(!devMode)}
              className={`flex h-8 shrink-0 items-center gap-1.5 rounded-xl border px-2.5 text-xs font-medium transition-colors ${devMode ? 'border-accent/40 bg-accent-soft/70 text-accent' : 'border-slate-200 bg-white/60 text-slate-500 hover:text-slate-700'}`}
            >
              <Code2 size={14} strokeWidth={1.8} aria-hidden="true" />
              <span>开发</span>
            </button>
            <button
              type="button"
              aria-pressed={webEnabled}
              aria-label={webEnabled ? '联网搜索已开启' : '联网搜索已关闭'}
              title={webEnabled ? '允许按需联网（点击关闭）' : '本次不联网（点击开启）'}
              onClick={() => chatStore.getState().setWebEnabled(!webEnabled)}
              className={`flex h-8 shrink-0 items-center gap-1.5 rounded-xl border px-2.5 text-xs font-medium transition-colors ${webEnabled ? 'border-accent/40 bg-accent-soft/70 text-accent' : 'border-slate-200 bg-white/60 text-slate-500 hover:text-slate-700'}`}
            >
              <Globe size={14} strokeWidth={1.8} aria-hidden="true" />
              <span>联网</span>
            </button>
          </div>
          {streaming ? (
            <button
              type="button"
              onClick={() => chatStore.getState().stopStreaming()}
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-danger/40 text-danger transition-colors hover:bg-danger-soft"
              title="停止生成"
              aria-label="停止生成"
            >
              <Square size={14} strokeWidth={2} />
            </button>
          ) : (
            <button
              type="button"
              onClick={submit}
              disabled={!value.trim() || projectId === null || loading}
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-accent text-accent-foreground transition-colors hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-40"
              title="发送（Enter）"
              aria-label="发送"
            >
              <Send size={15} strokeWidth={1.8} />
            </button>
          )}
        </div>
      </div>
    </div>
  )
}
