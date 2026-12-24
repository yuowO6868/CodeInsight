/** 项目文件/符号树：中栏文件模块内部导航，受控于调用方状态。 */
import { useEffect, useMemo, useState } from 'react'
import { useStore } from 'zustand'
import {
  ChevronDown, ChevronRight, FileCode2, FileText, Folder, FolderOpen, Loader2, Package,
} from 'lucide-react'
import { api } from '../../api/dataSource'
import { projectStore } from '../../store/projectStore'
import type { FileEntry, SymbolListItem } from '../../api/types'
import {
  buildFileTree, filterTree, isDeemphasizedRole, symbolKindLabel, type TreeNode,
} from '../tree/fileTreeModel'

function RoleBadge({ role }: { role: string }) {
  if (role === 'source') return null
  const cls: Record<string, string> = {
    test: 'bg-success/10 text-success',
    config: 'bg-warning/10 text-warning',
    doc: 'bg-accent-soft text-accent',
    vendored: 'bg-slate-200/70 text-slate-500',
    generated: 'bg-slate-200/70 text-slate-500',
  }
  return <span className={`ml-1.5 rounded px-1 py-px text-[10px] leading-none ${cls[role] ?? 'bg-slate-100 text-slate-400'}`}>{role}</span>
}

function SymbolRow({ path, symbol, onPick }: {
  path: string
  symbol: SymbolListItem
  onPick: (path: string, lineno: number) => void
}) {
  return (
    <button
      type="button"
      onClick={() => onPick(path, symbol.lineno)}
      className="flex w-full items-center gap-1.5 rounded px-2 py-1 text-left text-xs text-slate-600 transition-colors hover:bg-accent-soft/60 hover:text-accent"
      title={symbol.qualname}
    >
      <span className="w-9 shrink-0 text-[10px] font-medium uppercase text-slate-400">{symbolKindLabel(symbol.kind)}</span>
      <span className="truncate font-mono">{symbol.name}</span>
    </button>
  )
}

interface NodeRowProps {
  node: TreeNode
  depth: number
  filter: string
  selectedPath: string | null
  expandedDirs: Record<string, boolean>
  expandedFiles: Record<string, boolean>
  symbolsByPath: Map<string, SymbolListItem[]>
  searching: boolean
  onToggleDir: (path: string) => void
  onToggleFile: (path: string) => void
  onSelectFile: (file: FileEntry, lineno?: number) => void
}

function NodeRow({ node, depth, filter, selectedPath, expandedDirs, expandedFiles, symbolsByPath, searching, onToggleDir, onToggleFile, onSelectFile }: NodeRowProps) {
  const filtering = filter.trim().length > 0
  const pad = { paddingLeft: `${8 + depth * 14}px` }
  const isFile = node.kind === 'file'
  const file = isFile ? node.file! : null
  const isOpen = isFile ? Boolean(expandedFiles[node.path] || searching) : false
  const hasSymbols = file ? file.symbol_count > 0 : false
  const loadingSymbols = useStore(projectStore, s => s.loadingPaths.has(node.path))
  useEffect(() => {
    if (!isOpen || !hasSymbols || searching) return
    void projectStore.getState().loadSymbolsForPath(node.path)
  }, [isOpen, hasSymbols, searching, node.path])

  if (node.kind === 'folded') {
    return (
      <div className="flex items-center gap-1.5 rounded px-2 py-1 text-xs text-slate-400" style={pad} title={`${node.path}/ 是第三方或生成代码，默认折叠`}>
        <Package size={13} strokeWidth={1.6} className="shrink-0" />
        <span className="truncate">{node.name}</span>
        <span className="ml-auto shrink-0 text-[10px]">{node.foldedCount} 文件</span>
      </div>
    )
  }

  if (isFile && file) {
    const deem = isDeemphasizedRole(file.role)
    const symbols = symbolsByPath.get(node.path) ?? []
    const count = searching ? symbols.length : file.symbol_count
    return (
      <div>
        <div className="sidebar-tree-row flex items-center" style={pad}>
          {hasSymbols
            ? <button type="button" aria-label={`${isOpen ? '收起' : '展开'} ${node.name} 的函数`} aria-expanded={isOpen} onClick={() => onToggleFile(node.path)} className="shrink-0 rounded p-1 text-slate-400 hover:bg-accent-soft">{isOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}</button>
            : <span className="w-5 shrink-0" />}
          <button
            type="button"
            onClick={() => onSelectFile(file, 1)}
            className="flex min-w-0 flex-1 items-center gap-1 rounded px-1.5 py-1 text-left text-xs transition-colors hover:bg-accent-soft/50"
            title={node.path}
            data-testid="tree-file"
            aria-current={selectedPath === node.path ? 'true' : undefined}
          >
            {file.language === 'python'
              ? <FileCode2 size={13} strokeWidth={1.6} className={`shrink-0 ${deem ? 'text-slate-300' : 'text-accent/70'}`} />
              : <FileText size={13} strokeWidth={1.6} className={`shrink-0 ${deem ? 'text-slate-300' : 'text-slate-400'}`} />}
            <span className={`truncate font-mono ${deem ? 'text-slate-400' : selectedPath === node.path ? 'font-medium text-accent' : 'text-slate-700'}`}>{node.name}</span>
            <RoleBadge role={file.role} />
            {loadingSymbols
              ? <Loader2 size={11} strokeWidth={2} className="ml-auto shrink-0 animate-spin text-slate-300" />
              : (searching ? count > 0 : hasSymbols)
                ? <span className="sidebar-row-count ml-auto shrink-0 text-[10px] text-slate-300">{count}</span>
                : null}
          </button>
        </div>
        {isOpen && (
          <div className="pb-1">
            {symbols.map(s => <SymbolRow key={`${s.qualname}:${s.lineno}`} path={node.path} symbol={s} onPick={(_path, lineno) => onSelectFile(file, lineno)} />)}
          </div>
        )}
      </div>
    )
  }

  const open = filtering || expandedDirs[node.path]
  return (
    <div>
      <button type="button" onClick={() => onToggleDir(node.path)} className="flex w-full items-center gap-1.5 rounded px-2 py-1 text-left text-xs font-medium text-slate-600 transition-colors hover:bg-accent-soft/50" style={pad}>
        {open ? <ChevronDown size={12} strokeWidth={1.8} className="shrink-0 text-slate-400" /> : <ChevronRight size={12} strokeWidth={1.8} className="shrink-0 text-slate-400" />}
        {open ? <FolderOpen size={13} strokeWidth={1.6} className="shrink-0 text-accent/70" /> : <Folder size={13} strokeWidth={1.6} className="shrink-0 text-accent/70" />}
        <span className="truncate">{node.name}</span>
      </button>
      {open && (node.children ?? []).map(child => (
        <NodeRow
          key={child.path} node={child} depth={depth + 1} filter={filter} selectedPath={selectedPath}
          expandedDirs={expandedDirs} expandedFiles={expandedFiles} symbolsByPath={symbolsByPath} searching={searching}
          onToggleDir={onToggleDir} onToggleFile={onToggleFile} onSelectFile={onSelectFile}
        />
      ))}
    </div>
  )
}

interface FileTreeProps {
  projectId: number
  files: FileEntry[]
  filter: string
  selectedPath: string | null
  expandedDirs: Record<string, boolean>
  expandedFiles: Record<string, boolean>
  onToggleDir: (path: string) => void
  onToggleFile: (path: string) => void
  onSelectFile: (file: FileEntry, lineno?: number) => void
}

export default function FileTree({ projectId, files, filter, selectedPath, expandedDirs, expandedFiles, onToggleDir, onToggleFile, onSelectFile }: FileTreeProps) {
  const symbolsByPath = useStore(projectStore, s => s.symbolsByPath)
  const loading = useStore(projectStore, s => s.loading)
  const error = useStore(projectStore, s => s.error)
  const detail = useStore(projectStore, s => s.currentDetail)
  const [retry, setRetry] = useState(0)
  const [hits, setHits] = useState<{ projectId: number; query: string; byPath: Map<string, SymbolListItem[]>; error?: string }>({
    projectId: -1, query: '', byPath: new Map(),
  })
  const q = filter.trim()
  useEffect(() => {
    if (q.length < 2) return
    let alive = true
    const timer = window.setTimeout(() => {
      api.listProjectSymbols(projectId, { q, limit: 200 })
        .then(res => {
          if (!alive) return
          const byPath = new Map<string, SymbolListItem[]>()
          for (const s of res.items) {
            const list = byPath.get(s.path) ?? []
            list.push(s)
            byPath.set(s.path, list)
          }
          setHits({ projectId, query: q, byPath })
        })
        .catch(err => alive && setHits({ projectId, query: q, byPath: new Map(), error: String(err) }))
    }, 220)
    return () => { alive = false; window.clearTimeout(timer) }
  }, [q, projectId, retry])

  const currentHits = hits.projectId === projectId && hits.query === q
  const hitPaths = useMemo(() => new Set(currentHits ? hits.byPath.keys() : []), [hits.byPath, currentHits])
  const tree = useMemo(() => filterTree(buildFileTree(files), filter, hitPaths), [files, filter, hitPaths])
  const displaySymbols = useMemo(() => {
    if (!currentHits) return symbolsByPath
    const merged = new Map(symbolsByPath)
    for (const [path, list] of hits.byPath) merged.set(path, list)
    return merged
  }, [currentHits, symbolsByPath, hits.byPath])
  const searching = q.length > 0

  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-1.5 py-2">
      {files.some(f => f.workspace_scan_truncated) && <p role="status" className="p-2 text-xs text-slate-500">目录展示已截断；可在对话中指定目录继续查找。</p>}
      {files.some(f => f.workspace_unavailable) && <p role="status" className="p-2 text-xs text-slate-500">当前目录不可用，以下为已索引文件。</p>}
      {q.length >= 2 && !currentHits && <p role="status" className="p-2 text-xs text-slate-400">正在查找文件和函数…</p>}
      {currentHits && hits.error && <p role="alert" className="p-2 text-xs text-danger">函数搜索失败：{hits.error} <button onClick={() => setRetry(v => v + 1)}>重试</button></p>}
      {loading && <p className="px-2 py-4 text-xs text-slate-400">加载索引中…</p>}
      {error && <p className="px-2 py-4 text-xs text-danger" role="alert">{error}</p>}
      {detail?.status === 'indexing' && !searching && tree.length === 0 && (
        <div className="px-3 py-3" aria-label="正在准备项目文件" aria-busy="true">
          <p className="mb-4 text-xs text-slate-500">正在准备项目文件，完成后自动显示。</p>
          <div className="space-y-3" aria-hidden="true">{[70, 92, 58, 82, 65, 88].map((width, index) => <div key={index} className="h-2.5 rounded bg-slate-200/70 motion-safe:animate-pulse" style={{ width: `${width}%`, marginLeft: index % 3 === 0 ? 0 : 12 }} />)}</div>
        </div>
      )}
      {!loading && !error && detail?.status !== 'indexing' && tree.length === 0 && <p className="px-2 py-4 text-xs text-slate-400">{searching ? '没有匹配的文件。' : '这个项目还没有文件。'}</p>}
      {tree.map(node => (
        <NodeRow
          key={node.path} node={node} depth={0} filter={filter} selectedPath={selectedPath}
          expandedDirs={expandedDirs} expandedFiles={expandedFiles} symbolsByPath={displaySymbols} searching={searching}
          onToggleDir={onToggleDir} onToggleFile={onToggleFile} onSelectFile={onSelectFile}
        />
      ))}
    </div>
  )
}
