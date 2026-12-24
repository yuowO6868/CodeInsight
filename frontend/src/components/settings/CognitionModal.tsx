/** 用户认知记录：可查看、修改、删除；只辅助讲解方式，不代表学习等级或掌握程度。 */
import { useEffect, useState } from 'react'
import { useStore } from 'zustand'
import { Brain, Check, Loader2, Pencil, Trash2, X } from 'lucide-react'
import Modal from '../common/Modal'
import { addCognition, deleteCognition, listCognition, updateCognition } from '../../api/cognition'
import type { CognitionList, CognitionRecord } from '../../api/types'
import { projectStore } from '../../store/projectStore'

export default function CognitionModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const projectId = useStore(projectStore, s => s.currentProjectId)
  const [data, setData] = useState<CognitionList | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [category, setCategory] = useState('custom')
  const [summary, setSummary] = useState('')
  const [detail, setDetail] = useState('')
  const [busy, setBusy] = useState('')
  const [editing, setEditing] = useState<number | null>(null)
  const [editSummary, setEditSummary] = useState('')
  const [editDetail, setEditDetail] = useState('')

  const load = () => {
    setLoading(true)
    setError('')
    listCognition({ project_id: projectId })
      .then(value => setData(value))
      .catch(e => setError(String(e)))
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    if (!open) return
    const timer = window.setTimeout(load, 0)
    return () => window.clearTimeout(timer)
  }, [open, projectId]) // eslint-disable-line react-hooks/exhaustive-deps

  const add = async () => {
    if (!summary.trim() || busy) return
    setBusy('add')
    setError('')
    try {
      await addCognition({ category, summary: summary.trim(), detail: detail.trim(), project_id: projectId })
      setSummary('')
      setDetail('')
      load()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy('')
    }
  }

  const saveEdit = async (record: CognitionRecord) => {
    if (!editSummary.trim() || busy) return
    setBusy(`edit-${record.id}`)
    setError('')
    try {
      await updateCognition(record.id, { summary: editSummary.trim(), detail: editDetail.trim() })
      setEditing(null)
      load()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy('')
    }
  }

  const remove = async (record: CognitionRecord) => {
    if (busy) return
    setBusy(`delete-${record.id}`)
    setError('')
    try {
      await deleteCognition(record.id)
      load()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy('')
    }
  }

  return (
    <Modal open={open} onClose={onClose} title="认知画像与记录" widthClass="max-w-2xl">
      <div className="space-y-3 text-sm text-slate-700">
        <p className="text-xs leading-5 text-slate-500">
          这里记录探索过的项目/技术、理解障碍、关注方向与讲解偏好，用来在相关提问时调整讲法。
          记录只作背景参考，<span className="font-medium text-slate-700">读过或收藏过资料不代表掌握</span>；没有掌握度评分，所有记录都可以修改或删除。
        </p>
        <div className="grid gap-2 rounded-xl border border-slate-200 p-3 sm:grid-cols-[140px_1fr]">
          <label className="text-xs text-slate-500">
            类型
            <select
              aria-label="认知记录类型"
              value={category}
              onChange={e => setCategory(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-200 bg-transparent px-2 py-1.5 text-xs outline-none focus:border-accent"
            >
              {(data?.categories ?? []).map(item => (
                <option key={item.id} value={item.id}>{item.label}</option>
              ))}
            </select>
          </label>
          <div className="space-y-2">
            <input
              aria-label="认知记录摘要"
              placeholder="例如：希望解释手眼标定时多用示意图"
              value={summary}
              onChange={e => setSummary(e.target.value)}
              className="w-full rounded-lg border border-slate-200 bg-transparent px-2.5 py-1.5 text-xs outline-none focus:border-accent"
            />
            <textarea
              aria-label="认知记录详情"
              rows={2}
              placeholder="补充说明（可选）"
              value={detail}
              onChange={e => setDetail(e.target.value)}
              className="w-full resize-y rounded-lg border border-slate-200 bg-transparent px-2.5 py-1.5 text-xs outline-none focus:border-accent"
            />
            <button type="button" className="wb-primary text-xs" disabled={!summary.trim() || busy === 'add'} onClick={() => void add()}>
              {busy === 'add' ? '保存中…' : '添加记录'}
            </button>
          </div>
        </div>
        {error && <p role="alert" className="text-xs leading-5 text-danger">{error}</p>}
        {loading && !data && (
          <p role="status" className="flex items-center gap-1.5 text-xs text-slate-500">
            <Loader2 size={13} className="animate-spin" /> 读取认知记录…
          </p>
        )}
        {data && (
          <div className="max-h-[45vh] space-y-2 overflow-y-auto pr-1">
            {data.items.length === 0 && <p className="rounded-lg border border-dashed border-slate-200 p-3 text-xs leading-6 text-slate-400">还没有认知记录。对话中探索过的项目或明确提出的讲法偏好会自动汇总到这里。</p>}
            {data.items.map(record => (
              <article key={record.id} className="rounded-xl border border-slate-200 p-2.5">
                {editing === record.id ? (
                  <div className="space-y-2">
                    <input aria-label="修改记录摘要" value={editSummary} onChange={e => setEditSummary(e.target.value)} className="w-full rounded-lg border border-slate-200 bg-transparent px-2 py-1 text-xs outline-none focus:border-accent" />
                    <textarea aria-label="修改记录详情" rows={2} value={editDetail} onChange={e => setEditDetail(e.target.value)} className="w-full resize-y rounded-lg border border-slate-200 bg-transparent px-2 py-1 text-xs outline-none focus:border-accent" />
                    <div className="flex gap-2">
                      <button type="button" className="wb-primary inline-flex items-center gap-1 text-[11px]" disabled={busy === `edit-${record.id}`} onClick={() => void saveEdit(record)}><Check size={12} /> 保存</button>
                      <button type="button" className="wb-button inline-flex items-center gap-1 text-[11px]" onClick={() => setEditing(null)}><X size={12} /> 取消</button>
                    </div>
                  </div>
                ) : (
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-slate-400">
                        <span className="inline-flex items-center gap-1 rounded bg-accent-soft/60 px-1.5 py-0.5 text-accent"><Brain size={10} /> {record.category_label || record.category}</span>
                        {record.project_id !== null && <span>项目 #{record.project_id}</span>}
                        {record.updated_at && <span>更新于 {record.updated_at}</span>}
                      </div>
                      <p className="mt-1 text-xs font-medium text-slate-700">{record.summary}</p>
                      {record.detail && <p className="mt-0.5 whitespace-pre-wrap text-[11px] leading-5 text-slate-500">{record.detail}</p>}
                    </div>
                    <div className="flex shrink-0 gap-1">
                      <button type="button" aria-label={`编辑记录 ${record.summary}`} className="rounded p-1 text-slate-400 hover:bg-accent-soft hover:text-accent" onClick={() => { setEditing(record.id); setEditSummary(record.summary); setEditDetail(record.detail || '') }}><Pencil size={13} /></button>
                      <button type="button" aria-label={`删除记录 ${record.summary}`} className="rounded p-1 text-slate-400 hover:bg-danger-soft hover:text-danger" disabled={busy === `delete-${record.id}`} onClick={() => void remove(record)}><Trash2 size={13} /></button>
                    </div>
                  </div>
                )}
              </article>
            ))}
          </div>
        )}
        <div className="flex justify-end border-t border-slate-200 pt-3">
          <button type="button" className="wb-button text-xs" onClick={onClose}>关闭</button>
        </div>
      </div>
    </Modal>
  )
}
