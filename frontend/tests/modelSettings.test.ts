/** 模型设置：API 客户端与 mock 数据源的契约（供应商多模型、密钥不回显、留空沿用、显式清除）。 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as settingsApi from '../src/api/settings'
import { mockApi } from '../src/api/mock'

afterEach(() => vi.restoreAllMocks())

const emptySettings = {
  providers: [],
  active: null,
  active_source: 'none',
  env_fallback: { available: false, protocol: 'openai', base_url: '', model: '' },
}

describe('settings API client', () => {
  it('按约定路径与 HTTP 方法调用模型设置端点', async () => {
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async () =>
        new Response(JSON.stringify(emptySettings), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    await settingsApi.getModelSettings()
    expect(fetchMock).toHaveBeenLastCalledWith('/api/settings/models', expect.objectContaining({ headers: {} }))

    await settingsApi.putModelSettings({
      providers: [
        {
          id: 'p1',
          name: 'Claude',
          protocol: 'anthropic',
          base_url: 'https://api.anthropic.com',
          api_key: 'sk-x',
          models: [
            { id: 'm1', model: 'claude-sonnet-5' },
            { id: 'm2', model: 'claude-opus-4-8' },
          ],
        },
      ],
      active: { provider_id: 'p1', model_id: 'm2' },
    })
    const putInit = fetchMock.mock.calls.at(-1)?.[1] as RequestInit
    expect(fetchMock.mock.calls.at(-1)?.[0]).toBe('/api/settings/models')
    expect(putInit.method).toBe('PUT')
    expect(JSON.parse(String(putInit.body))).toMatchObject({
      active: { provider_id: 'p1', model_id: 'm2' },
      providers: [{ id: 'p1', models: [{ model: 'claude-sonnet-5' }, { model: 'claude-opus-4-8' }] }],
    })

    await settingsApi.testModelSettings({ protocol: 'openai', base_url: 'http://127.0.0.1:11434/v1', model: 'qwen' })
    const testInit = fetchMock.mock.calls.at(-1)?.[1] as RequestInit
    expect(fetchMock.mock.calls.at(-1)?.[0]).toBe('/api/settings/models/test')
    expect(testInit.method).toBe('POST')

    fetchMock.mockImplementation(async () =>
      new Response(JSON.stringify({ ok: true, models: ['a'], count: 1, elapsed_ms: 3 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    const discovered = await settingsApi.discoverModelSettings({
      id: 'p1',
      protocol: 'openai',
      base_url: 'https://api.example.com/v1',
    })
    expect(fetchMock.mock.calls.at(-1)?.[0]).toBe('/api/settings/models/discover')
    expect(discovered.models).toEqual(['a'])
  })
})

describe('mockApi 模型设置', () => {
  it('支持一个供应商下多个模型型号、脱敏、留空沿用与显式清除', async () => {
    await mockApi.putModelSettings({ providers: [], active: null })
    const saved = await mockApi.putModelSettings({
      providers: [
        {
          id: 'p1',
          name: 'DeepSeek',
          protocol: 'openai',
          base_url: 'https://api.deepseek.com/v1',
          api_key: 'sk-secret',
          models: [
            { id: 'm1', model: 'deepseek-chat' },
            { id: 'm2', model: 'deepseek-reasoner' },
          ],
        },
      ],
      active: { provider_id: 'p1', model_id: 'm2' },
    })
    expect(saved.active).toEqual({ provider_id: 'p1', model_id: 'm2' })
    expect(saved.providers[0].models.map((model) => model.model)).toEqual([
      'deepseek-chat',
      'deepseek-reasoner',
    ])
    expect(saved.providers[0].api_key_set).toBe(true)
    expect(JSON.stringify(saved)).not.toContain('sk-secret')

    const kept = await mockApi.putModelSettings({
      providers: [
        {
          id: 'p1',
          name: 'DeepSeek 改名',
          protocol: 'openai',
          base_url: 'https://api.deepseek.com/v1',
          models: [{ id: 'm1', model: 'deepseek-chat' }],
        },
      ],
      active: { provider_id: 'p1', model_id: 'm1' },
    })
    expect(kept.providers[0]).toMatchObject({ name: 'DeepSeek 改名', api_key_set: true })
    expect(kept.providers[0].models).toHaveLength(1)

    const invalidActive = await mockApi.putModelSettings({
      providers: [
        {
          id: 'p1',
          name: 'DeepSeek 改名',
          protocol: 'openai',
          base_url: 'https://api.deepseek.com/v1',
          clear_api_key: true,
          models: [{ id: 'm1', model: 'deepseek-chat' }],
        },
      ],
      active: { provider_id: 'p1', model_id: 'missing' },
    })
    expect(invalidActive.active).toBeNull()
    expect(invalidActive.providers[0].api_key_set).toBe(false)

    const probe = await mockApi.testModelSettings()
    expect(probe.ok).toBe(false)
    expect(probe.error).toContain('演示快照')
    const discover = await mockApi.discoverModelSettings()
    expect(discover.ok).toBe(false)
    expect(discover.error).toContain('演示快照')
    await mockApi.putModelSettings({ providers: [], active: null })
  })
})
