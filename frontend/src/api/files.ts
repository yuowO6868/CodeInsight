/** 受限原始文件（PDF）预览；文本类继续走 /code 版本化读取。 */
import { BASE, toApiError } from './client'

export const fileRawUrl = (projectId: number, path: string) =>
  `${BASE}/projects/${projectId}/file-raw?path=${encodeURIComponent(path)}`

export async function fetchRawFile(projectId: number, path: string, signal?: AbortSignal): Promise<Blob> {
  let res: Response
  try {
    res = await fetch(fileRawUrl(projectId, path), { signal, headers: { Accept: 'application/pdf' } })
  } catch (error) {
    throw await toApiError(null, error instanceof Error ? error.message : String(error))
  }
  if (!res.ok) throw await toApiError(res)
  return res.blob()
}
