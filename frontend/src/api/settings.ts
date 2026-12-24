/** 模型设置接口：任意 OpenAI / Anthropic 协议档案的读取、保存与连通性测试。 */
import { jsonRequest } from './client'
import type {
  ModelDiscoverRequest,
  ModelDiscoverResult,
  ModelSettings,
  ModelSettingsRequest,
  ModelTestRequest,
  ModelTestResult,
} from './types'

export function getModelSettings(): Promise<ModelSettings> {
  return jsonRequest<ModelSettings>('/settings/models')
}

export function putModelSettings(body: ModelSettingsRequest): Promise<ModelSettings> {
  return jsonRequest<ModelSettings>('/settings/models', {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function testModelSettings(body: ModelTestRequest): Promise<ModelTestResult> {
  return jsonRequest<ModelTestResult>('/settings/models/test', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function discoverModelSettings(body: ModelDiscoverRequest): Promise<ModelDiscoverResult> {
  return jsonRequest<ModelDiscoverResult>('/settings/models/discover', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}
