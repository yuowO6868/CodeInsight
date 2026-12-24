/**
 * 模型设置窗口（参考 ZCode 的 Provider Settings 交互）：
 *
 * - 左侧是供应商列表 + “环境变量默认”入口；右侧只编辑当前选中的供应商，避免一屏堆满表单；
 * - “添加供应商”先展示预设模板（DeepSeek / Claude / OpenAI / 硅基流动 / OpenRouter / Ollama / 自定义），
 *   选中后自动填好协议、Base URL 与常用模型，通常只需要再填 API Key；
 * - 一个供应商下可以创建、编辑、删除多个模型型号；点圆点设为当前使用，每个模型可单独测试；
 * - 支持从供应商拉取可用模型并点击加入；明文 API Key 只提交给本机后端，回显只有 `api_key_set`。
 */
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { CheckCircle2, Circle, Loader2, Plus, RefreshCw, Trash2 } from 'lucide-react'
import Modal from '../common/Modal'
import WebSettingsSection from './WebSettingsSection'
import { api } from '../../api/dataSource'
import { ApiError } from '../../api/client'
import type {
  ModelDiscoverResult,
  ModelProtocol,
  ModelSettings,
  ModelTestResult,
} from '../../api/types'

interface ModelDraft {
  id: string
  name: string
  model: string
}

interface ProviderDraft {
  id: string
  name: string
  protocol: ModelProtocol
  base_url: string
  api_key: string
  api_key_set: boolean
  clear_api_key: boolean
  timeout_s: string
  models: ModelDraft[]
}

interface ActiveDraft {
  providerId: string
  modelId: string
}

interface TestState {
  testing: boolean
  result?: ModelTestResult
}

interface DiscoverState extends ModelDiscoverResult {
  testing?: boolean
}

interface ProviderTemplate {
  key: string
  label: string
  protocol: ModelProtocol
  base_url: string
  defaultName: string
  description: string
  models: string[]
}

const PROTOCOL_DEFAULT_URL: Record<ModelProtocol, string> = {
  openai: 'https://api.deepseek.com/v1',
  anthropic: 'https://api.anthropic.com',
}

const PROTOCOL_LABEL: Record<ModelProtocol, string> = {
  openai: 'OpenAI 兼容',
  anthropic: 'Anthropic 兼容',
}

const PROTOCOL_PLACEHOLDER: Record<ModelProtocol, string> = {
  openai: '例如 https://api.deepseek.com/v1、https://api.openai.com/v1 或 http://127.0.0.1:11434/v1',
  anthropic: '例如 https://api.anthropic.com（也支持带 /v1 的兼容代理地址）',
}

const PROTOCOL_HINT: Record<ModelProtocol, string> = {
  openai: '调用 <Base URL>/chat/completions，通常以 /v1 结尾；模型列表读 <Base URL>/models。',
  anthropic: '调用 <Base URL>/v1/messages（已带 /v1 不会重复拼接）；模型列表读 /v1/models。',
}

const MODEL_PLACEHOLDER: Record<ModelProtocol, string> = {
  openai: '例如 deepseek-flash、deepseek-chat、gpt-4o-mini',
  anthropic: '例如 claude-sonnet-5、claude-opus-4-8',
}

/** 常见供应商预设：只用公开的协议地址与常见型号，用户可继续拉取/增删。 */
const PROVIDER_TEMPLATES: ProviderTemplate[] = [
  {
    key: 'deepseek',
    label: 'DeepSeek',
    protocol: 'openai',
    base_url: 'https://api.deepseek.com/v1',
    defaultName: 'DeepSeek',
    description: 'DeepSeek 官方 API（OpenAI 兼容），按量计费。',
    models: ['deepseek-flash', 'deepseek-v4-pro', 'deepseek-chat'],
  },
  {
    key: 'claude',
    label: 'Claude',
    protocol: 'anthropic',
    base_url: 'https://api.anthropic.com',
    defaultName: 'Claude',
    description: 'Anthropic 官方 Messages API。',
    models: ['claude-sonnet-5', 'claude-opus-4-8', 'claude-haiku-4-5'],
  },
  {
    key: 'openai',
    label: 'OpenAI',
    protocol: 'openai',
    base_url: 'https://api.openai.com/v1',
    defaultName: 'OpenAI',
    description: 'OpenAI 官方 API（可拉取账号可用模型列表）。',
    models: ['gpt-4o-mini'],
  },
  {
    key: 'siliconflow',
    label: '硅基流动',
    protocol: 'openai',
    base_url: 'https://api.siliconflow.cn/v1',
    defaultName: '硅基流动',
    description: 'SiliconFlow 国内模型聚合，OpenAI 兼容。',
    models: ['deepseek-ai/DeepSeek-V3'],
  },
  {
    key: 'openrouter',
    label: 'OpenRouter',
    protocol: 'openai',
    base_url: 'https://openrouter.ai/api/v1',
    defaultName: 'OpenRouter',
    description: 'OpenRouter 多模型路由；添加后点「拉取可用模型」挑选。',
    models: [],
  },
  {
    key: 'ollama',
    label: 'Ollama 本地',
    protocol: 'openai',
    base_url: 'http://127.0.0.1:11434/v1',
    defaultName: 'Ollama 本地',
    description: '本机 Ollama，免 API Key；添加后拉取已下载模型。',
    models: [],
  },
  {
    key: 'custom-openai',
    label: '自定义（OpenAI 兼容）',
    protocol: 'openai',
    base_url: PROTOCOL_DEFAULT_URL.openai,
    defaultName: '',
    description: '任意 OpenAI 兼容端点，包括 vLLM、LM Studio、公司网关。',
    models: [],
  },
  {
    key: 'custom-anthropic',
    label: '自定义（Anthropic 兼容）',
    protocol: 'anthropic',
    base_url: PROTOCOL_DEFAULT_URL.anthropic,
    defaultName: '',
    description: '任意 Anthropic Messages 兼容端点或代理。',
    models: [],
  },
]

const EMPTY_FALLBACK: ModelSettings['env_fallback'] = {
  available: false,
  protocol: 'openai',
  base_url: 'https://api.deepseek.com/v1',
  model: 'deepseek-chat',
}

function newId(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 7)}`
}

function newProvider(protocol: ModelProtocol = 'openai'): ProviderDraft {
  return {
    id: newId('p'),
    name: '',
    protocol,
    base_url: PROTOCOL_DEFAULT_URL[protocol],
    api_key: '',
    api_key_set: false,
    clear_api_key: false,
    timeout_s: '120',
    models: [],
  }
}

function providerFromTemplate(template: ProviderTemplate): ProviderDraft {
  const provider = newProvider(template.protocol)
  provider.name = template.defaultName
  provider.base_url = template.base_url
  provider.models = template.models.map((model) => ({
    id: newId('m'),
    name: model,
    model,
  }))
  return provider
}

function testKey(providerId: string, modelId: string): string {
  return `${providerId}:${modelId}`
}

function providersFrom(settings: ModelSettings): ProviderDraft[] {
  return settings.providers.map((provider) => ({
    id: provider.id,
    name: provider.name,
    protocol: provider.protocol === 'anthropic' ? 'anthropic' : 'openai',
    base_url: provider.base_url,
    api_key: '',
    api_key_set: provider.api_key_set,
    clear_api_key: false,
    timeout_s: String(provider.timeout_s || 120),
    models: provider.models.map((item) => ({ id: item.id, name: item.name, model: item.model })),
  }))
}

function activeFrom(settings: ModelSettings): ActiveDraft | null {
  const active = settings.active
  if (!active) return null
  const provider = settings.providers.find((item) => item.id === active.provider_id)
  if (!provider || !provider.models.some((item) => item.id === active.model_id)) return null
  return { providerId: active.provider_id, modelId: active.model_id }
}

function replyFrom(settings: ModelSettings): ActiveDraft | null {
  const active = settings.reply
  if (!active) return null
  const provider = settings.providers.find((item) => item.id === active.provider_id)
  if (!provider || !provider.models.some((item) => item.id === active.model_id)) return null
  return { providerId: active.provider_id, modelId: active.model_id }
}

function displayProviderName(provider: ProviderDraft): string {
  return (
    provider.name.trim() ||
    provider.models[0]?.model.trim() ||
    provider.base_url.replace(/^https?:\/\//i, '').split('/')[0] ||
    '未命名供应商'
  )
}

function validateEndpoint(provider: ProviderDraft): string | null {
  if (!/^https?:\/\//i.test(provider.base_url.trim())) return 'Base URL 需以 http:// 或 https:// 开头'
  const timeout = Number(provider.timeout_s)
  if (provider.timeout_s.trim() && (!Number.isFinite(timeout) || timeout <= 0)) {
    return '超时时间需为大于 0 的秒数'
  }
  return null
}

function validateModel(model: ModelDraft, siblings: ModelDraft[]): string | null {
  const value = model.model.trim()
  if (!value) return '填写模型型号'
  if (siblings.filter((item) => item.model.trim() === value).length > 1) {
    return `模型型号重复：${value}`
  }
  return null
}

function validateProvider(provider: ProviderDraft): string | null {
  const models = provider.models
  if (models.length === 0) return '至少添加一个模型型号'
  for (const model of models) {
    const error = validateModel(model, models)
    if (error) return error
  }
  return validateEndpoint(provider)
}

function errorText(error: unknown): string {
  if (error instanceof ApiError) return `${error.title}：${error.detail || error.hint}`
  return error instanceof Error ? error.message : String(error)
}

function Field({
  id,
  label,
  hint,
  children,
}: {
  id?: string
  label: ReactNode
  hint?: ReactNode
  children: ReactNode
}) {
  return (
    <div className="min-w-0">
      <label htmlFor={id} className="mb-1 flex items-center justify-between gap-2 text-[11px] font-medium text-slate-500">
        {label}
      </label>
      {children}
      {hint && <p className="mt-1 text-[11px] leading-snug text-slate-400">{hint}</p>}
    </div>
  )
}

const inputClass =
  'h-9 w-full rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-700 outline-none transition-colors placeholder:text-slate-300 focus:border-accent-bright'

interface SettingsModalProps {
  open: boolean
  onClose: () => void
}

export default function SettingsModal({ open, onClose }: SettingsModalProps) {
  const prefix = useId()
  const [wasOpen, setWasOpen] = useState(false)
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading')
  const [loadError, setLoadError] = useState('')
  const [reloadToken, setReloadToken] = useState(0)
  const [providers, setProviders] = useState<ProviderDraft[]>([])
  const [active, setActive] = useState<ActiveDraft | null>(null)
  const [reply, setReply] = useState<ActiveDraft | null>(null)
  const [selectedProviderId, setSelectedProviderId] = useState<string | null>(null)
  const [addingProvider, setAddingProvider] = useState(false)
  const [envFallback, setEnvFallback] = useState<ModelSettings['env_fallback']>(EMPTY_FALLBACK)
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [savedNotice, setSavedNotice] = useState(false)
  const [attempted, setAttempted] = useState(false)
  const [tests, setTests] = useState<Record<string, TestState>>({})
  const [discovers, setDiscovers] = useState<Record<string, DiscoverState>>({})
  const [newModelInputs, setNewModelInputs] = useState<Record<string, string>>({})
  const [modelInputErrors, setModelInputErrors] = useState<Record<string, string>>({})
  // 每次表单变更递增，用来丢弃过期的“测试 / 拉取模型列表”结果。
  const editTokenRef = useRef(0)

  // 打开时重置为加载态（render 期同步派生状态，避免 effect 里同步 setState）。
  if (open !== wasOpen) {
    setWasOpen(open)
    if (open) {
      editTokenRef.current += 1
      setStatus('loading')
      setLoadError('')
      setProviders([])
      setActive(null)
      setReply(null)
      setSelectedProviderId(null)
      setAddingProvider(false)
      setEnvFallback(EMPTY_FALLBACK)
      setDirty(false)
      setSaving(false)
      setSaveError('')
      setSavedNotice(false)
      setAttempted(false)
      setTests({})
      setDiscovers({})
      setNewModelInputs({})
      setModelInputErrors({})
    }
  }

  useEffect(() => {
    if (!open) return
    let alive = true
    const load = async () => {
      try {
        const data = await api.getModelSettings()
        if (!alive) return
        editTokenRef.current += 1
        const nextProviders = providersFrom(data)
        const nextActive = activeFrom(data)
        setProviders(nextProviders)
        setActive(nextActive)
        setReply(replyFrom(data))
        setSelectedProviderId(nextActive?.providerId ?? nextProviders[0]?.id ?? null)
        setEnvFallback(data.env_fallback || EMPTY_FALLBACK)
        setStatus('ready')
        setDirty(false)
      } catch (error) {
        if (!alive) return
        setLoadError(errorText(error))
        setStatus('error')
      }
    }
    void load()
    return () => {
      alive = false
    }
  }, [open, reloadToken])

  const markDirty = () => {
    editTokenRef.current += 1
    setDirty(true)
    setSavedNotice(false)
    setSaveError('')
  }

  const clearProviderTests = (providerId: string) => {
    setTests((current) => {
      const next: Record<string, TestState> = {}
      let changed = false
      for (const [key, value] of Object.entries(current)) {
        if (key.startsWith(`${providerId}:`)) changed = true
        else next[key] = value
      }
      return changed ? next : current
    })
  }

  const updateProvider = (
    providerId: string,
    patch: Partial<ProviderDraft>,
    options: { clearTests?: boolean; clearDiscovery?: boolean } = {},
  ) => {
    setProviders((items) => items.map((item) => (item.id === providerId ? { ...item, ...patch } : item)))
    if (options.clearTests !== false) clearProviderTests(providerId)
    if (options.clearDiscovery) {
      setDiscovers((current) => {
        if (!(providerId in current)) return current
        const next = { ...current }
        delete next[providerId]
        return next
      })
    }
    markDirty()
  }

  const addFromTemplate = (template: ProviderTemplate) => {
    const provider = providerFromTemplate(template)
    const totalBefore = providers.reduce((count, item) => count + item.models.length, 0)
    setProviders((items) => [...items, provider])
    setSelectedProviderId(provider.id)
    setAddingProvider(false)
    if (active === null && totalBefore === 0 && provider.models.length > 0) {
      setActive({ providerId: provider.id, modelId: provider.models[0].id })
    }
    markDirty()
  }

  const removeProvider = (providerId: string) => {
    const currentIndex = providers.findIndex((item) => item.id === providerId)
    const next = providers.filter((item) => item.id !== providerId)
    setProviders(next)
    if (selectedProviderId === providerId) {
      const nextSelected = next[Math.min(Math.max(currentIndex, 0), next.length - 1)]
      setSelectedProviderId(nextSelected?.id ?? null)
    }
    if (active?.providerId === providerId) {
      const fallbackProvider = next.find((item) => item.models.length > 0)
      const fallbackModel = fallbackProvider?.models[0]
      setActive(
        fallbackProvider && fallbackModel
          ? { providerId: fallbackProvider.id, modelId: fallbackModel.id }
          : null,
      )
    }
    clearProviderTests(providerId)
    setDiscovers((current) => {
      const copy = { ...current }
      delete copy[providerId]
      return copy
    })
    setNewModelInputs((current) => {
      const copy = { ...current }
      delete copy[providerId]
      return copy
    })
    setModelInputErrors((current) => {
      const copy = { ...current }
      delete copy[providerId]
      return copy
    })
    setAttempted(false)
    markDirty()
  }

  const selectActive = (selection: ActiveDraft | null) => {
    if (selection === null && active === null) return
    if (
      selection &&
      active &&
      selection.providerId === active.providerId &&
      selection.modelId === active.modelId
    ) {
      return
    }
    setActive(selection)
    markDirty()
  }

  const assignProtocol = (provider: ProviderDraft, protocol: ModelProtocol) => {
    if (provider.protocol === protocol) return
    const previousDefault = PROTOCOL_DEFAULT_URL[provider.protocol]
    const baseUrl =
      !provider.base_url.trim() || provider.base_url.trim() === previousDefault
        ? PROTOCOL_DEFAULT_URL[protocol]
        : provider.base_url
    updateProvider(provider.id, { protocol, base_url: baseUrl }, { clearDiscovery: true })
  }

  const toggleClearKey = (provider: ProviderDraft) => {
    updateProvider(
      provider.id,
      { clear_api_key: !provider.clear_api_key, api_key: '' },
      { clearDiscovery: true },
    )
  }

  const addModelByName = (providerId: string, rawName: string): string | null => {
    const name = rawName.trim()
    if (!name) return '请输入模型型号'
    const provider = providers.find((item) => item.id === providerId)
    if (!provider) return null
    if (provider.models.some((item) => item.model.trim() === name)) {
      return `该供应商下已有模型型号：${name}`
    }
    const model: ModelDraft = { id: newId('m'), name, model: name }
    const totalBefore = providers.reduce((count, item) => count + item.models.length, 0)
    setProviders((items) =>
      items.map((item) => (item.id === providerId ? { ...item, models: [...item.models, model] } : item)),
    )
    if (active === null && totalBefore === 0) setActive({ providerId, modelId: model.id })
    markDirty()
    return null
  }

  const addModelFromInput = (providerId: string, rawName: string) => {
    const error = addModelByName(providerId, rawName)
    if (error) {
      setModelInputErrors((current) => ({ ...current, [providerId]: error }))
      return
    }
    setNewModelInputs((current) => ({ ...current, [providerId]: '' }))
    setModelInputErrors((current) => {
      if (!(providerId in current)) return current
      const next = { ...current }
      delete next[providerId]
      return next
    })
  }

  const addDiscoveredModels = (providerId: string, names: string[]) => {
    const provider = providers.find((item) => item.id === providerId)
    if (!provider) return
    const existing = new Set(provider.models.map((item) => item.model.trim()))
    const fresh = [...new Set(names.map((name) => name.trim()))].filter(
      (name) => name && !existing.has(name),
    )
    if (fresh.length === 0) return
    const added: ModelDraft[] = fresh.map((name) => ({ id: newId('m'), name, model: name }))
    const totalBefore = providers.reduce((count, item) => count + item.models.length, 0)
    setProviders((items) =>
      items.map((item) =>
        item.id === providerId ? { ...item, models: [...item.models, ...added] } : item,
      ),
    )
    if (active === null && totalBefore === 0) {
      setActive({ providerId, modelId: added[0].id })
    }
    markDirty()
  }

  const updateModelName = (providerId: string, modelId: string, value: string) => {
    setProviders((items) =>
      items.map((provider) =>
        provider.id === providerId
          ? {
              ...provider,
              models: provider.models.map((item) =>
                item.id === modelId ? { ...item, name: value, model: value } : item,
              ),
            }
          : provider,
      ),
    )
    setTests((current) => {
      const key = testKey(providerId, modelId)
      if (!(key in current)) return current
      const next = { ...current }
      delete next[key]
      return next
    })
    markDirty()
  }

  const removeModel = (providerId: string, modelId: string) => {
    const provider = providers.find((item) => item.id === providerId)
    if (!provider) return
    const index = provider.models.findIndex((item) => item.id === modelId)
    const remaining = provider.models.filter((item) => item.id !== modelId)
    const nextProviders = providers.map((item) =>
      item.id === providerId ? { ...item, models: remaining } : item,
    )
    setProviders(nextProviders)
    if (active?.providerId === providerId && active.modelId === modelId) {
      const nextInProvider = remaining[Math.min(Math.max(index, 0), remaining.length - 1)]
      if (nextInProvider) {
        setActive({ providerId, modelId: nextInProvider.id })
      } else {
        const fallbackProvider = nextProviders.find((item) => item.models.length > 0)
        const fallbackModel = fallbackProvider?.models[0]
        setActive(
          fallbackProvider && fallbackModel
            ? { providerId: fallbackProvider.id, modelId: fallbackModel.id }
            : null,
        )
      }
    }
    setTests((current) => {
      const key = testKey(providerId, modelId)
      if (!(key in current)) return current
      const next = { ...current }
      delete next[key]
      return next
    })
    setAttempted(false)
    markDirty()
  }

  const testModel = async (provider: ProviderDraft, model: ModelDraft) => {
    const key = testKey(provider.id, model.id)
    const endpointError = validateEndpoint(provider)
    const modelError = validateModel(model, provider.models)
    const validation = endpointError || modelError
    if (validation) {
      setTests((current) => ({
        ...current,
        [key]: { testing: false, result: { ok: false, error: validation, elapsed_ms: 0 } },
      }))
      return
    }
    const token = editTokenRef.current
    const timeout = Number(provider.timeout_s)
    setTests((current) => ({ ...current, [key]: { testing: true } }))
    try {
      const result = await api.testModelSettings({
        id: provider.id,
        protocol: provider.protocol,
        base_url: provider.base_url.trim(),
        model: model.model.trim(),
        ...(provider.api_key.trim() ? { api_key: provider.api_key.trim() } : {}),
        timeout_s: Number.isFinite(timeout) && timeout > 0 ? timeout : 120,
      })
      if (editTokenRef.current !== token) return
      setTests((current) => ({ ...current, [key]: { testing: false, result } }))
    } catch (error) {
      if (editTokenRef.current !== token) return
      setTests((current) => ({
        ...current,
        [key]: {
          testing: false,
          result: { ok: false, error: errorText(error), elapsed_ms: 0 },
        },
      }))
    }
  }

  const discoverModels = async (provider: ProviderDraft) => {
    const endpointError = validateEndpoint(provider)
    if (endpointError) {
      setDiscovers((current) => ({
        ...current,
        [provider.id]: { ok: false, error: endpointError, elapsed_ms: 0 },
      }))
      return
    }
    const token = editTokenRef.current
    const timeout = Number(provider.timeout_s)
    setDiscovers((current) => ({
      ...current,
      [provider.id]: { ok: false, models: [], elapsed_ms: 0, testing: true },
    }))
    try {
      const result = await api.discoverModelSettings({
        id: provider.id,
        protocol: provider.protocol,
        base_url: provider.base_url.trim(),
        ...(provider.api_key.trim() ? { api_key: provider.api_key.trim() } : {}),
        timeout_s: Number.isFinite(timeout) && timeout > 0 ? timeout : 120,
      })
      if (editTokenRef.current !== token) return
      setDiscovers((current) => ({ ...current, [provider.id]: { ...result, testing: false } }))
    } catch (error) {
      if (editTokenRef.current !== token) return
      setDiscovers((current) => ({
        ...current,
        [provider.id]: { ok: false, error: errorText(error), elapsed_ms: 0, testing: false },
      }))
    }
  }

  const save = async () => {
    setAttempted(true)
    setSaveError('')
    setSavedNotice(false)
    const firstInvalid = providers
      .map((provider) => ({ provider, error: validateProvider(provider) }))
      .find((item) => item.error)
    if (firstInvalid && firstInvalid.error) {
      setSaveError(`${displayProviderName(firstInvalid.provider)}：${firstInvalid.error}`)
      setSelectedProviderId(firstInvalid.provider.id)
      setAddingProvider(false)
      return
    }
    const activeValid =
      active &&
      providers.some(
        (provider) =>
          provider.id === active.providerId &&
          provider.models.some((model) => model.id === active.modelId),
      )
        ? active
        : null
    const replyValid =
      reply &&
      providers.some(
        (provider) =>
          provider.id === reply.providerId &&
          provider.models.some((model) => model.id === reply.modelId),
      )
        ? reply
        : null
    setSaving(true)
    try {
      const data = await api.putModelSettings({
        providers: providers.map((provider) => {
          const timeout = Number(provider.timeout_s)
          return {
            id: provider.id,
            name: provider.name.trim(),
            protocol: provider.protocol,
            base_url: provider.base_url.trim(),
            ...(provider.api_key.trim() ? { api_key: provider.api_key.trim() } : {}),
            ...(provider.clear_api_key ? { clear_api_key: true } : {}),
            timeout_s: Number.isFinite(timeout) && timeout > 0 ? timeout : 120,
            models: provider.models.map((model) => ({
              id: model.id,
              name: model.model.trim(),
              model: model.model.trim(),
            })),
          }
        }),
        active: activeValid
          ? { provider_id: activeValid.providerId, model_id: activeValid.modelId }
          : null,
        reply: replyValid
          ? { provider_id: replyValid.providerId, model_id: replyValid.modelId }
          : null,
      })
      editTokenRef.current += 1
      const nextProviders = providersFrom(data)
      const nextActive = activeFrom(data)
      setProviders(nextProviders)
      setActive(nextActive)
      setReply(replyFrom(data))
      setSelectedProviderId(nextActive?.providerId ?? nextProviders[0]?.id ?? null)
      setEnvFallback(data.env_fallback || EMPTY_FALLBACK)
      setDirty(false)
      setAttempted(false)
      setTests({})
      setDiscovers({})
      setNewModelInputs({})
      setModelInputErrors({})
      setSavedNotice(true)
    } catch (error) {
      setSaveError(errorText(error))
    } finally {
      setSaving(false)
    }
  }

  const selectedProvider =
    providers.find((provider) => provider.id === selectedProviderId) ?? null
  const hasAnyActiveModel = Boolean(active)
  const selectedName = selectedProvider ? displayProviderName(selectedProvider) : ''

  // 关闭前的兜底：加完模型容易直接点关闭/Esc，未保存的修改会悄悄丢失。
  const requestClose = () => {
    if (saving) return
    if (
      dirty &&
      typeof window !== 'undefined' &&
      !window.confirm('模型设置还有未保存的修改，确定放弃并关闭吗？')
    ) {
      return
    }
    onClose()
  }

  return (
    <Modal
      open={open}
      onClose={requestClose}
      title="模型设置"
      widthClass="max-w-4xl"
      closeOnBackdrop={!dirty && !saving}
    >
      <div className="max-h-[80vh] space-y-3 overflow-y-auto pr-1 text-sm text-slate-700">
        <p className="text-xs leading-relaxed text-slate-500">
          先选左侧供应商，在右侧贴入 API Key 并点「保存」即可开始提问。支持任意{' '}
          <span className="font-medium text-slate-700">OpenAI 兼容</span>与{' '}
          <span className="font-medium text-slate-700">Anthropic 兼容</span>端点；一个供应商下可管理多个模型型号，
          点模型左侧圆点设为当前使用。API Key 只保存在本机，不会回显。
        </p>

        {status === 'ready' && (
          <label className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
            <span className="font-medium text-slate-700">主对话模型</span>
            <select
              aria-label="主对话模型"
              className="wb-input min-w-48 py-1 text-xs"
              value={reply ? `${reply.providerId}:${reply.modelId}` : ''}
              onChange={(event) => {
                const value = event.target.value
                setReply(value ? { providerId: value.split(':')[0], modelId: value.split(':').slice(1).join(':') } : null)
                markDirty()
              }}
            >
              <option value="">跟随项目认知模型</option>
              {providers.flatMap((provider) =>
                provider.models.map((model) => (
                  <option key={`${provider.id}:${model.id}`} value={`${provider.id}:${model.id}`}>
                    {displayProviderName(provider)} · {model.model}
                  </option>
                )),
              )}
            </select>
            <span className="text-[10px] text-slate-400">项目认知负责工具查阅（温度 0）；主对话负责自然回答（温度 0.6，可独立选择模型）。</span>
          </label>
        )}

        {status === 'loading' && (
          <div className="flex items-center gap-2 rounded-xl border border-slate-200 bg-slate-50 px-3 py-6 text-xs text-slate-500" role="status">
            <Loader2 size={14} className="animate-spin" /> 正在读取模型配置…
          </div>
        )}

        {status === 'error' && (
          <div className="rounded-xl border border-red-200 bg-red-50 px-3 py-3 text-xs text-danger" role="alert">
            <p className="break-words">读取模型配置失败：{loadError}</p>
            <button
              type="button"
              className="wb-button mt-2"
              onClick={() => {
                setStatus('loading')
                setLoadError('')
                setReloadToken((value) => value + 1)
              }}
            >
              重试
            </button>
          </div>
        )}

        {status === 'ready' && (
          <div className="flex min-h-[360px] flex-col gap-3 sm:flex-row">
            {/* 左侧：当前使用 + 供应商列表 */}
            <aside className="flex w-full shrink-0 flex-col gap-1.5 sm:w-52" aria-label="供应商列表">
              <div className="px-1 text-[11px] font-medium text-slate-400">当前使用</div>
              <div role="radiogroup" aria-label="当前使用的模型配置">
                <button
                  type="button"
                  role="radio"
                  aria-checked={active === null}
                  aria-label="使用环境变量默认模型"
                  onClick={() => selectActive(null)}
                  className={`flex w-full items-start gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors ${
                    active === null
                      ? 'border-accent-bright/60 bg-sky-50/60 ring-1 ring-accent-bright/20'
                      : 'border-slate-200 bg-white hover:bg-slate-50'
                  }`}
                >
                  {active === null ? (
                    <CheckCircle2 size={16} className="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
                  ) : (
                    <Circle size={16} className="mt-0.5 shrink-0 text-slate-300" aria-hidden="true" />
                  )}
                  <span className="min-w-0 flex-1">
                    <span className="block text-xs font-medium text-slate-700">环境变量默认</span>
                    <span className="mt-0.5 block truncate text-[10px] text-slate-400">
                      {envFallback.available ? envFallback.model : '未检测到 CI_LLM_API_KEY'}
                    </span>
                  </span>
                </button>
              </div>

              <div className="mt-2 flex items-center justify-between px-1">
                <span className="text-[11px] font-medium text-slate-400">我的供应商</span>
                <span className="font-mono text-[10px] text-slate-400">{providers.length}</span>
              </div>
              <div className="space-y-1.5">
                {providers.map((provider) => {
                  const name = displayProviderName(provider)
                  const selected = provider.id === selectedProviderId
                  const hasActiveModel =
                    active?.providerId === provider.id &&
                    provider.models.some((item) => item.id === active.modelId)
                  return (
                    <button
                      key={provider.id}
                      type="button"
                      aria-label={`选择供应商：${name}`}
                      onClick={() => {
                        setSelectedProviderId(provider.id)
                        setAddingProvider(false)
                      }}
                      className={`flex w-full items-center gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors ${
                        selected
                          ? 'border-accent-bright/60 bg-sky-50/60 ring-1 ring-accent-bright/20'
                          : 'border-slate-200 bg-white hover:bg-slate-50'
                      }`}
                    >
                      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-slate-100 text-xs font-semibold text-slate-500">
                        {name.slice(0, 1).toUpperCase()}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-xs font-medium text-slate-700">{name}</span>
                        <span className="mt-0.5 block truncate text-[10px] text-slate-400">
                          {PROTOCOL_LABEL[provider.protocol]} · {provider.models.length} 个模型
                        </span>
                      </span>
                      {hasActiveModel && (
                        <span
                          className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent"
                          title="当前使用"
                          aria-hidden="true"
                        />
                      )}
                    </button>
                  )
                })}
              </div>

              <button
                type="button"
                onClick={() => {
                  setAddingProvider(true)
                  setAttempted(false)
                }}
                className="wb-button mt-1 flex w-full items-center justify-center gap-1.5 py-2 text-xs"
              >
                <Plus size={14} aria-hidden="true" /> 添加供应商
              </button>

              <div className="mt-2 rounded-lg bg-slate-50 px-2.5 py-2 text-[10px] leading-relaxed text-slate-400">
                {hasAnyActiveModel ? '保存后下一次提问生效。' : '当前未选择本地模型，将回退环境变量默认。'}
              </div>
            </aside>

            {/* 右侧：模板选择或当前供应商详情 */}
            <div className="min-w-0 flex-1">
              {addingProvider ? (
                <div role="region" aria-label="供应商模板" className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div>
                      <h4 className="text-sm font-semibold text-slate-800">添加供应商</h4>
                      <p className="mt-0.5 text-[11px] text-slate-400">
                        选一个预设会填好协议、地址和常用模型，通常只需要再贴 API Key。
                      </p>
                    </div>
                    <button
                      type="button"
                      className="wb-button shrink-0"
                      onClick={() => setAddingProvider(false)}
                    >
                      取消
                    </button>
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {PROVIDER_TEMPLATES.map((template) => (
                      <button
                        key={template.key}
                        type="button"
                        aria-label={`添加模板：${template.label}`}
                        onClick={() => addFromTemplate(template)}
                        className="rounded-xl border border-slate-200 bg-white p-3 text-left transition-colors hover:border-accent-bright hover:bg-sky-50/40"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-sm font-medium text-slate-700">{template.label}</span>
                          <span className="shrink-0 rounded bg-slate-100 px-1.5 py-px text-[10px] text-slate-500">
                            {PROTOCOL_LABEL[template.protocol]}
                          </span>
                        </div>
                        <div className="mt-1 truncate font-mono text-[10px] text-slate-400">
                          {template.base_url || '手动填写端点地址'}
                        </div>
                        <p className="mt-1 text-[11px] leading-snug text-slate-500">{template.description}</p>
                        {template.models.length > 0 && (
                          <p className="mt-1 truncate text-[10px] text-slate-400">
                            预置 {template.models.length} 个模型：{template.models.slice(0, 2).join('、')}
                            {template.models.length > 2 ? '…' : ''}
                          </p>
                        )}
                      </button>
                    ))}
                  </div>
                </div>
              ) : !selectedProvider ? (
                <div className="flex h-full min-h-[260px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-300 px-6 py-8 text-center">
                  <p className="text-sm font-medium text-slate-600">还没有配置供应商</p>
                  <p className="mt-1 text-xs leading-relaxed text-slate-400">
                    点左侧「添加供应商」选择 DeepSeek、Claude、OpenAI、Ollama 等预设，
                    或自定义任意兼容端点。也可以直接使用左侧的环境变量默认模型。
                  </p>
                </div>
              ) : (
                (() => {
                  const provider = selectedProvider
                  const providerError = attempted ? validateProvider(provider) : null
                  const providerPrefix = `${prefix}-${provider.id}`
                  const discover = discovers[provider.id]
                  const existingModels = new Set(provider.models.map((item) => item.model.trim()))
                  const discoveredModels = discover?.models || []
                  const missingDiscovered = discoveredModels.filter((name) => !existingModels.has(name))
                  const hasActiveModel =
                    active?.providerId === provider.id &&
                    provider.models.some((item) => item.id === active.modelId)
                  const newModelError = modelInputErrors[provider.id]
                  return (
                    <section
                      aria-label={`供应商配置：${selectedName}`}
                      className="flex h-full flex-col rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm"
                    >
                      <div className="mb-3 flex items-center gap-2">
                        <input
                          aria-label="供应商名称"
                          value={provider.name}
                          onChange={(event) =>
                            updateProvider(
                              provider.id,
                              { name: event.target.value },
                              { clearTests: false },
                            )
                          }
                          placeholder="供应商名称（如 DeepSeek / 本地 Ollama）"
                          className="h-9 min-w-0 flex-1 rounded-md border border-transparent bg-transparent px-1 text-base font-semibold text-slate-800 outline-none transition-colors placeholder:text-slate-300 hover:border-slate-200 focus:border-accent-bright focus:bg-white"
                        />
                        {hasActiveModel && (
                          <span className="shrink-0 rounded bg-accent-soft px-1.5 py-0.5 text-[10px] font-medium text-accent">
                            当前使用
                          </span>
                        )}
                        <button
                          type="button"
                          aria-label={`删除供应商：${selectedName}`}
                          title="删除供应商（保存后生效）"
                          onClick={() => removeProvider(provider.id)}
                          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-slate-400 transition-colors hover:bg-red-50 hover:text-danger"
                        >
                          <Trash2 size={15} strokeWidth={1.6} aria-hidden="true" />
                        </button>
                      </div>

                      <div className="max-h-[54vh] min-h-0 flex-1 space-y-3 overflow-y-auto pr-1 scrollbar-clean">
                        <div className="space-y-2.5">
                          <div>
                            <span className="mb-1 block text-[11px] font-medium text-slate-500">接口协议</span>
                            <div
                              role="group"
                              aria-label={`${selectedName} 的接口协议`}
                              className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5"
                            >
                              {(['openai', 'anthropic'] as const).map((protocol) => (
                                <button
                                  key={protocol}
                                  type="button"
                                  aria-pressed={provider.protocol === protocol}
                                  onClick={() => assignProtocol(provider, protocol)}
                                  className={`h-8 rounded-md px-3 text-xs font-medium transition-colors ${
                                    provider.protocol === protocol
                                      ? 'bg-white text-accent shadow-sm'
                                      : 'text-slate-500 hover:text-slate-700'
                                  }`}
                                >
                                  {PROTOCOL_LABEL[protocol]}
                                </button>
                              ))}
                            </div>
                            <p className="mt-1 text-[11px] leading-snug text-slate-400">
                              {PROTOCOL_HINT[provider.protocol]}
                            </p>
                          </div>

                          <Field id={`${providerPrefix}-base-url`} label={<span>Base URL</span>}>
                            <input
                              id={`${providerPrefix}-base-url`}
                              value={provider.base_url}
                              onChange={(event) =>
                                updateProvider(
                                  provider.id,
                                  { base_url: event.target.value },
                                  { clearDiscovery: true },
                                )
                              }
                              placeholder={PROTOCOL_PLACEHOLDER[provider.protocol]}
                              spellCheck={false}
                              autoComplete="off"
                              className={inputClass}
                            />
                          </Field>

                          <Field
                            id={`${providerPrefix}-api-key`}
                            label={
                              <span className="flex w-full items-center justify-between gap-2">
                                <span>API Key</span>
                                {provider.api_key_set && (
                                  <span className="rounded bg-emerald-50 px-1.5 py-px text-[10px] font-medium text-emerald-600">
                                    已保存密钥
                                  </span>
                                )}
                              </span>
                            }
                          >
                            <div className="flex gap-2">
                              <input
                                id={`${providerPrefix}-api-key`}
                                type="password"
                                value={provider.api_key}
                                onChange={(event) =>
                                  updateProvider(
                                    provider.id,
                                    { api_key: event.target.value, clear_api_key: false },
                                    { clearDiscovery: true },
                                  )
                                }
                                placeholder={
                                  provider.api_key_set
                                    ? '已保存（留空保持不变）'
                                    : '粘贴 API Key（本地免鉴权端点可留空）'
                                }
                                autoComplete="off"
                                spellCheck={false}
                                className={inputClass}
                              />
                              {provider.api_key_set && (
                                <button
                                  type="button"
                                  onClick={() => toggleClearKey(provider)}
                                  className="wb-button h-9 shrink-0"
                                >
                                  {provider.clear_api_key ? '撤销清除' : '清除'}
                                </button>
                              )}
                            </div>
                            {provider.clear_api_key && (
                              <p className="mt-1 text-[11px] text-warning">保存后将清除已存储的 Key</p>
                            )}
                          </Field>

                          <details className="text-[11px] text-slate-500">
                            <summary className="cursor-pointer select-none py-1 hover:text-slate-700">
                              高级设置（超时时间）
                            </summary>
                            <div className="mt-1 max-w-[180px]">
                              <Field id={`${providerPrefix}-timeout`} label={<span>超时（秒）</span>}>
                                <input
                                  id={`${providerPrefix}-timeout`}
                                  value={provider.timeout_s}
                                  onChange={(event) =>
                                    updateProvider(provider.id, { timeout_s: event.target.value })
                                  }
                                  inputMode="numeric"
                                  placeholder="120"
                                  className={inputClass}
                                />
                              </Field>
                            </div>
                          </details>
                        </div>

                        <div className="border-t border-slate-100 pt-3">
                          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                            <div>
                              <h4 className="flex items-center gap-2 text-xs font-semibold text-slate-700">
                                模型列表
                                <span className="rounded bg-slate-100 px-1.5 py-px font-mono text-[10px] font-normal text-slate-500">
                                  {provider.models.length}
                                </span>
                              </h4>
                              <p className="mt-0.5 text-[10px] text-slate-400">
                                点圆点设为当前使用；每个模型都可以单独测试。
                              </p>
                            </div>
                            <button
                              type="button"
                              disabled={Boolean(discover?.testing) || saving}
                              onClick={() => void discoverModels(provider)}
                              className="wb-button inline-flex h-8 items-center gap-1.5"
                            >
                              {discover?.testing ? (
                                <Loader2 size={13} className="animate-spin" aria-hidden="true" />
                              ) : (
                                <RefreshCw size={13} aria-hidden="true" />
                              )}
                              {discover?.testing ? '拉取中…' : '拉取可用模型'}
                            </button>
                          </div>

                          {discover && !discover.testing && (
                            <div className="mb-2">
                              {discover.ok ? (
                                discoveredModels.length > 0 ? (
                                  <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-2">
                                    <div className="mb-1.5 flex items-center justify-between gap-2 text-[11px] text-slate-500">
                                      <span>
                                        供应商返回 {discover.count ?? discoveredModels.length} 个模型，点击加入列表
                                      </span>
                                      {missingDiscovered.length > 0 && (
                                        <button
                                          type="button"
                                          className="shrink-0 font-medium text-accent hover:underline"
                                          onClick={() => addDiscoveredModels(provider.id, missingDiscovered)}
                                        >
                                          添加全部（{missingDiscovered.length}）
                                        </button>
                                      )}
                                    </div>
                                    <div className="flex max-h-28 flex-wrap gap-1.5 overflow-y-auto scrollbar-clean">
                                      {discoveredModels.map((name) => {
                                        const added = existingModels.has(name)
                                        return (
                                          <button
                                            key={name}
                                            type="button"
                                            disabled={added}
                                            aria-label={added ? `${name} 已添加` : `添加模型 ${name}`}
                                            onClick={() => addDiscoveredModels(provider.id, [name])}
                                            className={`rounded-md border px-2 py-1 font-mono text-[11px] transition-colors ${
                                              added
                                                ? 'cursor-default border-transparent bg-slate-100 text-slate-400'
                                                : 'border-slate-200 bg-white text-slate-600 hover:border-accent-bright hover:text-accent'
                                            }`}
                                          >
                                            {added ? `✓ ${name}` : `+ ${name}`}
                                          </button>
                                        )
                                      })}
                                    </div>
                                  </div>
                                ) : (
                                  <p className="text-[11px] text-slate-400">
                                    供应商没有返回模型列表，请在下方手动添加模型型号。
                                  </p>
                                )
                              ) : (
                                <p role="alert" className="break-words rounded-lg bg-red-50 px-2.5 py-2 text-[11px] text-danger">
                                  拉取模型列表失败：{discover.error}
                                </p>
                              )}
                            </div>
                          )}

                          {provider.models.length === 0 ? (
                            <p className="rounded-lg border border-dashed border-slate-200 px-3 py-3 text-[11px] text-slate-400">
                              还没有模型型号：在下方输入模型名添加，或先点「拉取可用模型」。
                            </p>
                          ) : (
                            <div
                              role="radiogroup"
                              aria-label={`${selectedName} 的模型列表`}
                              className="space-y-1.5"
                            >
                              {provider.models.map((model) => {
                                const key = testKey(provider.id, model.id)
                                const isActive =
                                  active?.providerId === provider.id && active?.modelId === model.id
                                const test = tests[key]
                                const modelError = attempted ? validateModel(model, provider.models) : null
                                const modelLabel = model.model.trim() || '未命名模型'
                                return (
                                  <div
                                    key={model.id}
                                    className={`rounded-lg border px-2 py-1.5 transition-colors ${
                                      isActive ? 'border-accent-bright/60 bg-sky-50/40' : 'border-slate-200 bg-white'
                                    }`}
                                  >
                                    <div className="flex items-center gap-2">
                                      <button
                                        type="button"
                                        role="radio"
                                        aria-checked={isActive}
                                        aria-label={`将「${selectedName} / ${modelLabel}」设为当前模型`}
                                        onClick={() => selectActive({ providerId: provider.id, modelId: model.id })}
                                        className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-colors hover:bg-slate-100"
                                      >
                                        {isActive ? (
                                          <CheckCircle2 size={17} className="text-accent" aria-hidden="true" />
                                        ) : (
                                          <Circle size={17} className="text-slate-300" aria-hidden="true" />
                                        )}
                                      </button>
                                      <input
                                        aria-label="模型型号"
                                        value={model.model}
                                        onChange={(event) =>
                                          updateModelName(provider.id, model.id, event.target.value)
                                        }
                                        placeholder={MODEL_PLACEHOLDER[provider.protocol]}
                                        spellCheck={false}
                                        autoComplete="off"
                                        className="h-8 min-w-0 flex-1 rounded-md border border-transparent bg-transparent px-2 font-mono text-xs text-slate-700 outline-none transition-colors placeholder:font-sans placeholder:text-slate-300 hover:border-slate-200 focus:border-accent-bright focus:bg-white"
                                      />
                                      {isActive && (
                                        <span className="shrink-0 rounded bg-accent-soft px-1.5 py-0.5 text-[10px] font-medium text-accent">
                                          当前使用
                                        </span>
                                      )}
                                      <button
                                        type="button"
                                        disabled={Boolean(test?.testing) || saving}
                                        aria-label={`测试模型：${selectedName} / ${modelLabel}`}
                                        onClick={() => void testModel(provider, model)}
                                        className="wb-button h-8 shrink-0"
                                      >
                                        {test?.testing ? (
                                          <Loader2 size={13} className="animate-spin" aria-hidden="true" />
                                        ) : (
                                          '测试'
                                        )}
                                      </button>
                                      <button
                                        type="button"
                                        aria-label={`删除模型：${modelLabel}`}
                                        title="删除模型（保存后生效）"
                                        onClick={() => removeModel(provider.id, model.id)}
                                        className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-slate-400 transition-colors hover:bg-red-50 hover:text-danger"
                                      >
                                        <Trash2 size={14} strokeWidth={1.6} aria-hidden="true" />
                                      </button>
                                    </div>
                                    {test?.result && (
                                      <p
                                        role="status"
                                        title={test.result.ok ? test.result.reply : test.result.error}
                                        className={`ml-10 mt-1 break-words text-[11px] leading-snug ${
                                          test.result.ok ? 'text-emerald-600' : 'text-danger'
                                        }`}
                                      >
                                        {test.result.ok
                                          ? `连接成功 · ${test.result.model_id || modelLabel} · ${test.result.elapsed_ms}ms${
                                              test.result.reply ? ` · 回复：${test.result.reply}` : ''
                                            }`
                                          : `连接失败：${test.result.error}`}
                                      </p>
                                    )}
                                    {modelError && (
                                      <p className="ml-10 mt-1 text-[11px] text-danger" role="alert">
                                        请先修正：{modelError}
                                      </p>
                                    )}
                                  </div>
                                )
                              })}
                            </div>
                          )}

                          <form
                            className="mt-2 flex gap-2"
                            onSubmit={(event) => {
                              event.preventDefault()
                              addModelFromInput(provider.id, newModelInputs[provider.id] || '')
                            }}
                          >
                            <input
                              aria-label={`为 ${selectedName} 添加模型型号`}
                              value={newModelInputs[provider.id] || ''}
                              onChange={(event) => {
                                const value = event.target.value
                                setNewModelInputs((current) => ({ ...current, [provider.id]: value }))
                                if (modelInputErrors[provider.id]) {
                                  setModelInputErrors((current) => {
                                    const next = { ...current }
                                    delete next[provider.id]
                                    return next
                                  })
                                }
                              }}
                              placeholder="输入模型型号后回车或点「添加模型」"
                              spellCheck={false}
                              autoComplete="off"
                              className={inputClass}
                            />
                            <button type="submit" className="wb-button inline-flex h-9 shrink-0 items-center gap-1.5">
                              <Plus size={14} aria-hidden="true" /> 添加模型
                            </button>
                          </form>
                          {newModelError && (
                            <p role="alert" className="mt-1 text-[11px] text-danger">
                              {newModelError}
                            </p>
                          )}
                        </div>

                        {providerError && (
                          <p className="text-[11px] text-danger" role="alert">
                            请先修正：{providerError}
                          </p>
                        )}
                      </div>
                    </section>
                  )
                })()
              )}
            </div>
          </div>
        )}

        <WebSettingsSection open={open} />

        <div className="sticky bottom-0 z-10 -mx-1 flex items-center justify-between gap-3 border-t border-slate-200 bg-white/95 px-1 pb-1 pt-3 backdrop-blur">
          <div className="min-w-0 flex-1 text-[11px] leading-snug">
            {saveError ? (
              <span role="alert" className="break-words text-danger">
                {saveError}
              </span>
            ) : savedNotice ? (
              <span role="status" className="text-emerald-600">
                已保存 · 下一次提问起生效
              </span>
            ) : dirty ? (
              <span className="text-warning">有未保存的修改，点「保存」后才会生效</span>
            ) : (
              <span className="text-slate-400">配置保存在本机 .ci/models.json，API Key 不会回显</span>
            )}
          </div>
          <div className="flex shrink-0 gap-2">
            <button type="button" className="wb-button" onClick={requestClose} disabled={saving}>
              关闭
            </button>
            <button
              type="button"
              className="wb-primary inline-flex items-center gap-1.5"
              disabled={saving || !dirty || status !== 'ready'}
              onClick={() => void save()}
            >
              {saving && <Loader2 size={13} className="animate-spin" aria-hidden="true" />}
              {saving ? '保存中…' : '保存'}
            </button>
          </div>
        </div>
      </div>
    </Modal>
  )
}
