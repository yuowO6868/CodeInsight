/** 用户认知记录：查看、修改、删除；记录只辅助讲法，不表示掌握程度。 */
import { jsonRequest } from './client'
import type { CognitionList, CognitionRecord } from './types'

export function listCognition(params: { project_id?: number | null; category?: string } = {}): Promise<CognitionList> {
  const qs = new URLSearchParams()
  if (params.project_id !== undefined && params.project_id !== null) qs.set('project_id', String(params.project_id))
  if (params.category) qs.set('category', params.category)
  const suffix = qs.size ? `?${qs}` : ''
  return jsonRequest<CognitionList>(`/cognition${suffix}`)
}

export function addCognition(body: { category: string; summary: string; detail?: string; project_id?: number | null; key?: string }): Promise<{ record: CognitionRecord }> {
  return jsonRequest<{ record: CognitionRecord }>('/cognition', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function updateCognition(id: number, body: { category?: string; summary?: string; detail?: string; weight?: number }): Promise<{ record: CognitionRecord }> {
  return jsonRequest<{ record: CognitionRecord }>(`/cognition/${id}`, {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function deleteCognition(id: number): Promise<{ deleted: boolean; id: number }> {
  return jsonRequest<{ deleted: boolean; id: number }>(`/cognition/${id}`, { method: 'DELETE' })
}
