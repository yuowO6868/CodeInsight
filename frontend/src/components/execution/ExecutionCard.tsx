import { openSource } from '../exploration/actions'
/**
 * 编排执行三态卡（契约 §16.2 / ADR 0035）。
 *
 * planned：计划卡 + 批准/拒绝/转为普通问答；executing：进度时间线 + 中止；
 * review：diff 摘要 + 合入/放弃；merged/rejected/aborted/failed：终态摘要，
 * merged 附变更学习卡（事实带 file:line 跳右栏，概念 chips 链概念卡）。
 *
 * 动作都打后端端点（契约 §16.3），返回新状态后本地更新——不自造状态。
 */
import { useEffect, useState } from 'react'
import { useStore } from 'zustand'
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  CircleX,
  FileDiff,
  FileText,
  GitMerge,
  Lightbulb,
  Loader2,
  Play,
  ShieldCheck,
  Sparkles,
  Square,
} from 'lucide-react'
import { executionAction, getExecution } from '../../api/executions'
import type { ChatMessage } from '../../store/types'
import { chatStore } from '../../store/chatStore'
import { workbenchStore } from '../../store/workbenchStore'
import type { Citation, ExecutionStatus } from '../../api/types'

const STATUS_LABEL: Record<ExecutionStatus, string> = {
  planned: '待批准',
  executing: '执行中',
  review: '待验收',
  merged: '已合入',
  rejected: '已拒绝',
  aborted: '已中止',
  failed: '执行失败',
}

const STATUS_TONE: Record<ExecutionStatus, string> = {
  planned: 'bg-accent-soft text-accent',
  executing: 'bg-accent-soft text-accent',
  review: 'bg-warning/10 text-warning',
  merged: 'bg-success/10 text-success',
  rejected: 'bg-slate-100 text-slate-500',
  aborted: 'bg-slate-100 text-slate-500',
  failed: 'bg-danger-soft text-danger',
}

const STATUS_ICON_TONE: Record<ExecutionStatus, string> = {
  planned: 'bg-accent-soft text-accent',
  executing: 'bg-accent-soft text-accent',
  review: 'bg-warning/10 text-warning',
  merged: 'bg-success/10 text-success',
  rejected: 'bg-slate-100 text-slate-500',
  aborted: 'bg-slate-100 text-slate-500',
  failed: 'bg-danger-soft text-danger',
}

const FILE_STATUS_LABEL: Record<string, string> = {
  added: '新增',
  modified: '修改',
  deleted: '删除',
}

function StatusIcon({ status, spinning }: { status: ExecutionStatus; spinning?: boolean }) {
  if (spinning || status === 'executing') {
    return <Loader2 size={15} strokeWidth={1.9} className="animate-spin" />
  }
  if (status === 'merged') return <GitMerge size={15} strokeWidth={1.8} />
  if (status === 'review') return <FileDiff size={15} strokeWidth={1.8} />
  if (status === 'failed') return <AlertTriangle size={15} strokeWidth={1.8} />
  if (status === 'rejected' || status === 'aborted') return <CircleX size={15} strokeWidth={1.8} />
  return <Sparkles size={15} strokeWidth={1.8} />
}

function useExecutionActions(message: ChatMessage) {
  const meta = message.execution!
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const projectId = useStore(chatStore, state => state.projectId)
  const conversationId = useStore(chatStore, state => state.conversationId)
  const taskId = meta.task_id
  const status = meta.status
  const hasCard = Boolean(meta.change_card)
  useEffect(() => {
    if (projectId === null || !conversationId) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const started = Date.now()
    const poll = async () => {
      try {
        const next = await getExecution(projectId, taskId)
        if (!active) return
        chatStore.getState().updateExecution(projectId, conversationId, message.id, next)
        setPollError('')
        if (['planned', 'executing', 'review'].includes(next.status)
          || (next.status === 'merged' && !next.change_card && !next.error && Date.now() - started < 60_000)) {
          timer = setTimeout(() => void poll(), 2000)
        }
      } catch (cause) {
        if (!active) return
        setPollError(`状态更新失败：${cause instanceof Error ? cause.message : String(cause)}`)
        timer = setTimeout(() => void poll(), 5000)
      }
    }
    void poll()
    return () => { active = false; clearTimeout(timer) }
  }, [projectId, conversationId, message.id, taskId, status, hasCard])
  const run = async (action: 'approve' | 'reject' | 'abort' | 'merge') => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      if (projectId === null) throw new Error('没有当前项目')
      const next = await executionAction(projectId, meta.task_id, action)
      // 本地更新这条消息的执行卡（后端是权威，这里只是投影）。
      chatStore.getState().updateExecution(projectId, conversationId, message.id, next)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  return { meta, busy, error: error || pollError, run }
}

function ActionButton({ onClick, disabled, tone, icon, label }: {
  onClick: () => void
  disabled?: boolean
  tone: 'primary' | 'danger' | 'neutral'
  icon: React.ReactNode
  label: string
}) {
  const cls =
    tone === 'primary'
      ? 'bg-accent text-accent-foreground shadow-sm hover:bg-accent-hover'
      : tone === 'danger'
        ? 'border border-danger/30 bg-white text-danger hover:bg-danger-soft'
        : 'border border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${cls}`}
    >
      {icon}
      {label}
    </button>
  )
}

function ProgressList({ progress }: { progress: import('../../api/types').ExecutionProgress[] }) {
  if (progress.length === 0) {
    return (
      <p className="flex items-center gap-2 text-[11px] text-slate-500">
        <span className="inline-flex gap-1" aria-hidden="true">
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent-bright" />
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent-bright [animation-delay:150ms]" />
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent-bright [animation-delay:300ms]" />
        </span>
        正在启动执行 agent…
      </p>
    )
  }
  return (
    <ul className="max-h-44 space-y-1.5 overflow-y-auto pr-1" aria-label="执行进度">
      {progress.slice(-30).map((p, i) => (
        <li key={i} className="flex items-start gap-2 text-[11px] leading-5 text-slate-600">
          <span
            className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${
              p.kind === 'error' ? 'bg-danger' : p.kind === 'tool' ? 'bg-accent-bright' : 'bg-slate-300'
            }`}
            aria-hidden="true"
          />
          {p.kind === 'tool' ? (
            <span className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5">
              <span className="rounded-md bg-white px-1.5 py-px font-mono text-[10px] text-accent shadow-xs ring-1 ring-accent/10">
                {p.tool}
              </span>
              {p.file && <span className="truncate font-mono text-[10.5px] text-slate-500">{p.file}</span>}
              {p.detail && <span className="truncate text-slate-400">{p.detail}</span>}
            </span>
          ) : (
            <span className="min-w-0 break-words">{p.detail || p.kind}</span>
          )}
        </li>
      ))}
    </ul>
  )
}

function ChangeCard({ card }: { card: NonNullable<import('../../api/types').ExecutionMetadata['change_card']> }) {
  const onOpenCitation = (c: Citation) => {
    openSource(c)
  }
  return (
    <section
      className="mt-3 overflow-hidden rounded-xl border border-accent/15 bg-gradient-to-br from-accent-soft/45 via-white to-white"
      aria-label="变更学习卡"
    >
      <div className="flex items-center gap-2 px-3 pb-2 pt-3">
        <span className="grid h-6 w-6 shrink-0 place-items-center rounded-lg bg-accent/10 text-accent">
          <Lightbulb size={13} strokeWidth={1.9} />
        </span>
        <p className="text-[11.5px] font-semibold text-slate-700">这次改动学到了什么</p>
      </div>
      <ul className="space-y-1.5 px-3 pb-2">
        {card.facts.slice(0, 6).map((f, i) => (
          <li key={i} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs leading-relaxed">
            <button
              type="button"
              onClick={() => onOpenCitation(f.citation)}
              className="shrink-0 rounded-md bg-white/80 px-1.5 py-px font-mono text-[10px] text-accent ring-1 ring-accent/10 hover:bg-white"
            >
              {f.citation.path}:{f.citation.lineno}
            </button>
            <span className="min-w-0 text-slate-700">{f.text}</span>
          </li>
        ))}
      </ul>
      {card.impacted.symbols.length > 0 && (
        <p className="mx-3 mb-2 rounded-lg bg-white/70 px-2 py-1.5 text-[11px] leading-5 text-slate-500">
          影响 {card.impacted.symbols.length} 个下游符号
          {card.impacted.modules.length > 0 && ` · ${card.impacted.modules.slice(0, 3).join('、')}`}
        </p>
      )}
      {card.concept_ids.length > 0 && (
        <div className="flex flex-wrap gap-1.5 px-3 pb-3">
          {card.concept_ids.slice(0, 5).map((c) => (
            <button
              key={c}
              type="button"
              onClick={() => workbenchStore.getState().openConcept(c)}
              className="rounded-md bg-warning/10 px-1.5 py-0.5 text-[10px] font-medium text-warning hover:bg-warning/20"
              title="打开概念卡"
            >
              #{c}
            </button>
          ))}
        </div>
      )}
    </section>
  )
}

export default function ExecutionCard({ message }: { message: ChatMessage }) {
  const { meta, busy, error, run } = useExecutionActions(message)
  const status = meta.status

  return (
    <section
      className="mt-3 overflow-hidden rounded-2xl border border-accent/15 bg-white shadow-[var(--shadow-1)]"
      aria-label={`执行任务 ${meta.task_id}`}
      data-testid="execution-card"
      data-status={status}
    >
      <header className="flex items-center gap-2.5 border-b border-slate-200/70 bg-gradient-to-r from-accent-soft/50 via-white to-white px-4 py-3">
        <span className={`grid h-8 w-8 shrink-0 place-items-center rounded-xl ${STATUS_ICON_TONE[status]}`}>
          <StatusIcon status={status} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[13px] font-semibold text-slate-800">开发任务执行</h3>
            <span className={`rounded-md px-1.5 py-0.5 text-[10px] font-semibold ${STATUS_TONE[status]}`}>
              {STATUS_LABEL[status]}
            </span>
            {status === 'executing' && <Loader2 size={12} className="animate-spin text-accent" aria-hidden="true" />}
          </div>
          <p className="mt-0.5 truncate font-mono text-[10px] text-slate-400">{meta.task_id}</p>
        </div>
      </header>

      <div className="px-4 py-3.5">
        {status === 'planned' && (
          <div className="mb-3 flex items-start gap-2 rounded-xl border border-accent/15 bg-accent-soft/35 px-3 py-2 text-[11.5px] leading-5 text-slate-600">
            <ShieldCheck size={14} strokeWidth={1.8} className="mt-0.5 shrink-0 text-accent" />
            <span>
              计划已生成，<strong className="font-medium text-accent">批准后才会执行</strong>；改动发生在隔离分支，不会影响当前工作区。
            </span>
          </div>
        )}

        {/* 计划（planned / review 及之后都可见，验收时对照计划） */}
        <div className="rounded-xl bg-slate-50/80 px-3 py-2.5">
          <p className="text-[10px] font-semibold tracking-wide text-slate-400">任务目标</p>
          <p className="mt-1 text-[13px] font-medium leading-6 text-slate-800">{meta.plan.intent}</p>
          {meta.plan.approach && (
            <p className="mt-2 border-t border-slate-200/70 pt-2 text-xs leading-6 text-slate-600">
              <span className="mr-1 text-slate-400">思路</span>
              {meta.plan.approach}
            </p>
          )}
        </div>

        {meta.plan.files.length > 0 && (
          <div className="mt-2.5">
            <p className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold tracking-wide text-slate-400">
              <FileText size={11} strokeWidth={1.9} aria-hidden="true" />
              涉及文件
            </p>
            <div className="flex flex-wrap gap-1.5">
              {meta.plan.files.map((file) => (
                <span
                  key={file}
                  className="inline-flex max-w-full items-center rounded-md border border-slate-200 bg-white px-2 py-1 font-mono text-[10.5px] text-slate-600 shadow-xs"
                  title={file}
                >
                  <span className="truncate">{file}</span>
                </span>
              ))}
            </div>
          </div>
        )}

        {meta.plan.risks.length > 0 && (
          <div className="mt-2.5 flex items-start gap-2 rounded-xl bg-warning/10 px-2.5 py-2 text-[11px] leading-5">
            <AlertTriangle size={13} strokeWidth={1.8} className="mt-0.5 shrink-0 text-warning" aria-hidden="true" />
            <p className="min-w-0 text-slate-600">
              <span className="font-medium text-warning">需要留意</span>
              <span className="mx-1.5 text-warning/50">·</span>
              {meta.plan.risks.join('；')}
            </p>
          </div>
        )}

        {/* 执行进度 */}
        {status === 'executing' && (
          <div className="mt-3 rounded-xl border border-accent/15 bg-accent-soft/20 p-3">
            <p className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold text-accent">
              <Loader2 size={12} className="animate-spin" aria-hidden="true" />
              执行中
            </p>
            <ProgressList progress={meta.progress} />
          </div>
        )}

        {/* 验收：diff 摘要 */}
        {(status === 'review' || status === 'merged') && meta.diff_summary && (
          <div className="mt-3 rounded-xl border border-slate-200/80 bg-white px-3 py-2.5">
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="mr-auto flex items-center gap-1.5 font-semibold text-slate-600">
                <FileDiff size={13} strokeWidth={1.7} className="text-slate-400" aria-hidden="true" />
                变更摘要
              </span>
              <span className="rounded-md bg-slate-100 px-1.5 py-0.5 text-slate-600">
                {meta.diff_summary.files_changed} 个文件
              </span>
              <span className="rounded-md bg-success/10 px-1.5 py-0.5 font-medium text-success">
                +{meta.diff_summary.insertions}
              </span>
              <span className="rounded-md bg-danger-soft px-1.5 py-0.5 font-medium text-danger">
                −{meta.diff_summary.deletions}
              </span>
            </div>
            <details className="mt-2 min-w-0">
              <summary className="cursor-pointer text-[11px] text-slate-400 hover:text-accent">查看文件明细</summary>
              <ul className="mt-1.5 max-h-36 space-y-1 overflow-y-auto">
                {meta.diff_summary.files.map((f) => (
                  <li key={f.path} className="flex items-center gap-2 font-mono text-[10.5px]">
                    <span className="w-9 shrink-0 rounded bg-slate-100 px-1 py-px text-center font-sans text-[9.5px] text-slate-500">
                      {FILE_STATUS_LABEL[f.status] ?? f.status}
                    </span>
                    <span className="min-w-0 truncate text-slate-600">{f.path}</span>
                    <span className="ml-auto shrink-0">
                      <span className="text-success">+{f.add}</span>{' '}
                      <span className="text-danger">−{f.del}</span>
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          </div>
        )}

        {meta.summary && (status === 'merged' || status === 'review') && (
          <p className="mt-2.5 rounded-xl bg-slate-50 px-3 py-2.5 text-xs leading-6 text-slate-600">
            {meta.summary}
          </p>
        )}

        {/* 自动合入降级说明（停在 review 的原因） */}
        {status === 'review' && meta.auto_merge_note && (
          <p className="mt-2.5 flex items-start gap-2 rounded-xl bg-warning/10 px-3 py-2 text-[11.5px] leading-5 text-slate-600">
            <AlertTriangle size={13} strokeWidth={1.8} className="mt-0.5 shrink-0 text-warning" aria-hidden="true" />
            <span className="min-w-0 break-words">未自动合入：{meta.auto_merge_note}</span>
          </p>
        )}

        {/* 终态错误 */}
        {(status === 'failed' || status === 'aborted' || status === 'merged') && meta.error && (
          <p
            className="mt-2.5 flex items-start gap-2 rounded-xl border border-danger/20 bg-danger-soft/50 px-3 py-2 text-[11.5px] leading-5 text-danger"
            role="alert"
          >
            <AlertTriangle size={13} strokeWidth={1.8} className="mt-0.5 shrink-0" aria-hidden="true" />
            <span className="min-w-0 break-words">{meta.error}</span>
          </p>
        )}

        {/* 变更学习卡（merged 后） */}
        {status === 'merged' && meta.change_card && <ChangeCard card={meta.change_card} />}
      </div>

      {/* 动作区 */}
      <div className="border-t border-slate-200/70 bg-slate-50/70 px-4 py-3">
        {error && (
          <p className="mb-2 flex items-start gap-1.5 text-[11px] text-danger" role="alert">
            <AlertTriangle size={12} strokeWidth={1.8} className="mt-0.5 shrink-0" aria-hidden="true" />
            {error}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          {status === 'planned' && (
            <>
              <ActionButton
                tone="primary"
                icon={<Play size={12} strokeWidth={1.9} />}
                label="批准执行"
                disabled={busy}
                onClick={() => void run('approve')}
              />
              <ActionButton
                tone="neutral"
                icon={<CircleX size={12} strokeWidth={1.8} />}
                label="拒绝"
                disabled={busy}
                onClick={() => void run('reject')}
              />
            </>
          )}
          {status === 'executing' && (
            <ActionButton
              tone="danger"
              icon={<Square size={11} strokeWidth={2} />}
              label="中止"
              disabled={busy}
              onClick={() => void run('abort')}
            />
          )}
          {status === 'review' && (
            <>
              <ActionButton
                tone="primary"
                icon={<GitMerge size={12} strokeWidth={1.9} />}
                label="验收并合入"
                disabled={busy}
                onClick={() => void run('merge')}
              />
              <ActionButton
                tone="danger"
                icon={<CircleX size={12} strokeWidth={1.8} />}
                label="放弃（删除隔离分支）"
                disabled={busy}
                onClick={() => void run('abort')}
              />
            </>
          )}
          {status === 'merged' && (
            <span className="flex items-center gap-1.5 text-[11.5px] font-medium text-success">
              <CheckCircle2 size={13} strokeWidth={1.9} aria-hidden="true" />
              {meta.change_card ? '已合入当前分支，索引已更新' : meta.error ? '已合入，学习资料更新失败' : '已合入，正在更新索引与学习卡'}
            </span>
          )}
          {status === 'rejected' && (
            <span className="flex items-center gap-1.5 text-[11.5px] text-slate-500">
              <Check size={13} strokeWidth={1.9} aria-hidden="true" />
              已拒绝，未改动任何代码
            </span>
          )}
          {status === 'aborted' && (
            <span className="flex items-center gap-1.5 text-[11.5px] text-slate-500">
              <Check size={13} strokeWidth={1.9} aria-hidden="true" />
              已中止，隔离分支已清理
            </span>
          )}
        </div>
      </div>
    </section>
  )
}
