/** 联网服务配置与网页材料接口：密钥只提交给本机后端，不回显。 */
import { jsonRequest } from './client'
import type {
  OpenWebPageResult,
  WebSaveResult,
  WebSettings,
  WebSettingsRequest,
  WebTestRequest,
  WebTestResult,
} from './types'

export function getWebSettings(): Promise<WebSettings> {
  return jsonRequest<WebSettings>('/settings/web')
}

export function putWebSettings(body: WebSettingsRequest): Promise<WebSettings> {
  return jsonRequest<WebSettings>('/settings/web', {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function testWebSettings(body: WebTestRequest): Promise<WebTestResult> {
  return jsonRequest<WebTestResult>('/settings/web/test', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function openWebPage(body: { url: string; title?: string; snippet?: string }): Promise<OpenWebPageResult> {
  return jsonRequest<OpenWebPageResult>('/web/page', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function saveWebReference(body: { url?: string; page_id?: number | null; title?: string; project_id?: number | null; summary?: string }): Promise<WebSaveResult> {
  return jsonRequest<WebSaveResult>('/web/save', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}
