/** PDF 原生只读预览：后端受限原始文件端点 → blob URL → 浏览器 PDF 查看器（无额外依赖）。 */
import { useEffect, useState } from 'react'
import { AlertTriangle, FileText, Loader2 } from 'lucide-react'
import { fetchRawFile } from '../../api/files'

export default function PdfPreview({ projectId, path }: { projectId: number; path: string }) {
  const [state, setState] = useState<{ key: string; url?: string; error?: string }>({ key: '' })
  const [retry, setRetry] = useState(0)
  const key = `${projectId}:${path}:${retry}`
  useEffect(() => {
    let alive = true
    const controller = new AbortController()
    let url: string | null = null
    fetchRawFile(projectId, path, controller.signal)
      .then(blob => {
        if (!alive) return
        url = URL.createObjectURL(blob)
        setState({ key, url })
      })
      .catch(error => {
        if (!alive || controller.signal.aborted) return
        setState({ key, error: error instanceof Error ? error.message : String(error) })
      })
    return () => {
      alive = false
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [projectId, path, key])
  const current: { key: string; url?: string; error?: string } = state.key === key ? state : { key }
  if (current.error) {
    return (
      <div role="alert" className="flex flex-col items-center justify-center gap-2 p-8 text-center text-xs leading-6 text-slate-500">
        <AlertTriangle size={20} className="text-warning" aria-hidden="true" />
        <p>PDF 预览失败：{current.error}</p>
        <button type="button" className="wb-button" onClick={() => setRetry(v => v + 1)}>重试</button>
      </div>
    )
  }
  if (!current.url) {
    return (
      <div role="status" className="flex flex-1 items-center justify-center gap-2 p-8 text-xs text-slate-400">
        {current.error ? <FileText size={16} /> : <Loader2 size={15} className="animate-spin" />}加载 PDF…
      </div>
    )
  }
  return <iframe title={`PDF 预览 ${path}`} src={current.url} className="pdf-preview-frame h-full min-h-[60vh] w-full flex-1 rounded-lg border border-slate-200 bg-white" />
}
