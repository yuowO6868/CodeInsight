/** 统一知识库与项目实例使用不同端点；目录浏览不需要项目。 */
import { jsonRequest } from './client'
import type {
  ConceptInstance,
  KnowledgeLibraryData,
  KnowledgeSearch,
  KnowledgeTopic,
  KnowledgeTree,
} from './types'

export const getKnowledgeTree = () => jsonRequest<KnowledgeTree>('/knowledge/tree')
export const getKnowledgeLibrary = (params: { project_id?: number | null; kind?: string; q?: string } = {}) => {
  const qs = new URLSearchParams()
  if (params.project_id !== undefined && params.project_id !== null) qs.set('project_id', String(params.project_id))
  if (params.kind) qs.set('kind', params.kind)
  if (params.q) qs.set('q', params.q)
  const suffix = qs.size ? `?${qs}` : ''
  return jsonRequest<KnowledgeLibraryData>(`/knowledge/library${suffix}`)
}
export const getKnowledgeTopic = (id: string) =>
  jsonRequest<KnowledgeTopic>(`/knowledge/topics/${encodeURIComponent(id)}`)
// limit 是**章节**数：一篇文章的多个章节都会命中，界面按文章合并。
// 取 40 个章节，合并后通常能凑出好几篇文章。
export const searchKnowledge = (q: string, options: { limit?: number; mode?: 'discover' | 'read'; kinds?: string; projectId?: number | null } = {}) => {
  const qs = new URLSearchParams({ q, limit: String(options.limit ?? 40) })
  if (options.mode) qs.set('mode', options.mode)
  if (options.kinds) qs.set('kinds', options.kinds)
  if (options.projectId !== undefined && options.projectId !== null) qs.set('project_id', String(options.projectId))
  return jsonRequest<KnowledgeSearch>(`/knowledge/search?${qs}`)
}
export const saveKnowledgeTopic = (body: {
  title: string
  summary?: string
  body: string
  topic_id?: string | null
  append?: boolean
  project_id?: number | null
  sources?: Array<Record<string, unknown>>
}) => jsonRequest<KnowledgeTopic>('/knowledge/topics', { method: 'POST', body: JSON.stringify(body) })
export const updateKnowledgeItem = (publicId: string, body: { title?: string; summary?: string; body?: string; append?: boolean }) =>
  jsonRequest<KnowledgeTopic>(`/knowledge/items/${encodeURIComponent(publicId)}`, { method: 'PUT', body: JSON.stringify(body) })
export const deleteKnowledgeItem = (publicId: string) =>
  jsonRequest<{ deleted: boolean; topic_id: string }>(`/knowledge/items/${encodeURIComponent(publicId)}`, { method: 'DELETE' })
export const addReference = (body: {
  title: string
  body?: string
  summary?: string
  source_type?: string
  source_url?: string
  project_id?: number | null
  metadata?: Record<string, unknown>
  sources?: Array<Record<string, unknown>>
}) => jsonRequest<KnowledgeTopic>('/knowledge/references', { method: 'POST', body: JSON.stringify(body) })
export const importReferenceFile = (file: File, projectId?: number | null, title?: string) => {
  const form = new FormData()
  form.append('file', file)
  if (projectId !== undefined && projectId !== null) form.append('project_id', String(projectId))
  if (title) form.append('title', title)
  return jsonRequest<KnowledgeTopic>('/knowledge/references/import', { method: 'POST', body: form })
}
export const getTopicInstances = (projectId: number, topicId: string) =>
  jsonRequest<{ items: ConceptInstance[]; status: string; limit: number }>(
    `/projects/${projectId}/knowledge/topics/${encodeURIComponent(topicId)}/instances`,
  )
export const readProjectCode = (projectId: number, path: string, line = 1, indexEpoch?: number, headCommit?: string, sourceKind?: 'workspace' | 'index', contentSha?: string) =>
  jsonRequest<{ path: string; start_line: number; end_line: number; content: string; total_lines: number; head_commit: string | null; content_sha256: string; index_epoch?: number; workspace_changed?: boolean; source_kind?: 'workspace' | 'index' }>(
    `/projects/${projectId}/code?path=${encodeURIComponent(path)}&start_line=${line}${indexEpoch === undefined ? '' : `&index_epoch=${indexEpoch}`}${headCommit ? `&head_commit=${encodeURIComponent(headCommit)}` : ''}${sourceKind ? `&source_kind=${sourceKind}` : ''}${contentSha ? `&content_sha256=${encodeURIComponent(contentSha)}` : ''}`,
  )
