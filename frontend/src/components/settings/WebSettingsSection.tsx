/** 联网服务设置：DeepSeek 官方 Search / Fetch 独立密钥或复用官方 DeepSeek 密钥。 */
import { useEffect, useState } from 'react'
import { Globe, Loader2 } from 'lucide-react'
import { getWebSettings, putWebSettings, testWebSettings } from '../../api/web'
import type { WebSettings, WebTestResult } from '../../api/types'

const KEY_SOURCE_LABEL: Record<string, string> = {
  dedicated: '使用独立搜索密钥',
  model: '复用已配置的官方 DeepSeek 密钥',
  env: '使用环境变量 CI_WEB_SEARCH_API_KEY',
  missing: '尚未配置可用密钥',
}

export default function WebSettingsSection({ open }: { open: boolean }) {
  const [settings, setSettings] = useState<WebSettings | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [reuse, setReuse] = useState(true)
  const [apiKey, setApiKey] = useState('')
  const [clearKey, setClearKey] = useState(false)
  const [baseUrl, setBaseUrl] = useState('https://api.deepseek.com/v1')
  const [timeout, setTimeoutValue] = useState('60')
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<WebTestResult | null>(null)

  const apply = (value: WebSettings) => {
    setSettings(value)
    setEnabled(value.enabled)
    setReuse(value.reuse_deepseek_key)
    setBaseUrl(value.base_url)
    setTimeoutValue(String(value.timeout_s))
    setApiKey('')
    setClearKey(false)
  }

  useEffect(() => {
    if (!open) return
    let alive = true
    void (async () => {
      await Promise.resolve()
      if (!alive) return
      setLoading(true)
      setError('')
      setTestResult(null)
      setNotice('')
      try {
        const value = await getWebSettings()
        if (alive) apply(value)
      } catch (e) {
        if (alive) setError(String(e))
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [open])

  const save = async () => {
    setSaving(true)
    setError('')
    setNotice('')
    setTestResult(null)
    try {
      const value = await putWebSettings({
        enabled,
        reuse_deepseek_key: reuse,
        base_url: baseUrl,
        timeout_s: Number(timeout) || 60,
        ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
        ...(clearKey ? { clear_api_key: true } : {}),
      })
      apply(value)
      setNotice('联网服务设置已保存')
    } catch (e) {
      setError(String(e))
    } finally {
      setSaving(false)
    }
  }

  const test = async () => {
    setTesting(true)
    setTestResult(null)
    setError('')
    try {
      const result = await testWebSettings({
        base_url: baseUrl,
        timeout_s: Number(timeout) || 60,
        reuse_deepseek_key: reuse,
        ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
      })
      setTestResult(result)
    } catch (e) {
      setError(String(e))
    } finally {
      setTesting(false)
    }
  }

  return (
    <section aria-label="联网服务设置" className="space-y-3 rounded-xl border border-slate-200 p-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-700">
            <Globe size={15} className="text-sky-600" aria-hidden="true" /> 联网服务（DeepSeek Search / Fetch）
          </h3>
          <p className="mt-1 text-[11px] leading-5 text-slate-500">
            独立于主对话模型：换用其他模型时仍可搜索和读取网页。普通问答不会自动联网；关闭后不注册联网工具。
            密钥只保存在本机 <span className="font-mono">.ci/web.json</span>，不会回显。
          </p>
        </div>
        <label className="flex shrink-0 items-center gap-1.5 text-xs text-slate-600">
          <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} aria-label="启用联网服务" />
          启用
        </label>
      </div>
      {loading && (
        <p role="status" className="flex items-center gap-1.5 text-xs text-slate-500">
          <Loader2 size={13} className="animate-spin" /> 读取联网配置…
        </p>
      )}
      {settings && !loading && (
        <>
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            <span className={`rounded px-1.5 py-0.5 ${settings.available ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'}`}>
              {settings.available ? '已可用' : '不可用'} · {KEY_SOURCE_LABEL[settings.key_source] ?? settings.key_source}
            </span>
            {settings.api_key_set && <span className="text-slate-500">已保存搜索密钥</span>}
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="flex items-center gap-2 text-xs text-slate-600 sm:col-span-2">
              <input
                type="checkbox"
                checked={reuse}
                onChange={e => setReuse(e.target.checked)}
                aria-label="复用已配置的官方 DeepSeek 密钥"
              />
              复用已配置的官方 DeepSeek 模型密钥（仅当供应商地址是 api.deepseek.com 时）
            </label>
            <label className="text-xs text-slate-600 sm:col-span-2">
              独立 DeepSeek 搜索 API Key（留空沿用已保存值）
              <input
                type="password"
                aria-label="联网服务 API Key"
                autoComplete="off"
                placeholder={settings.api_key_set ? '已保存（留空保持不变）' : 'sk-…'}
                value={apiKey}
                onChange={e => { setApiKey(e.target.value); setClearKey(false) }}
                disabled={clearKey}
                className="mt-1 w-full rounded-lg border border-slate-200 bg-transparent px-2.5 py-1.5 text-xs outline-none focus:border-accent"
              />
            </label>
            {settings.api_key_set && (
              <label className="flex items-center gap-1.5 text-[11px] text-slate-500 sm:col-span-2">
                <input type="checkbox" checked={clearKey} onChange={e => { setClearKey(e.target.checked); if (e.target.checked) setApiKey('') }} aria-label="清除已保存的搜索密钥" />
                保存后清除已保存的搜索密钥
              </label>
            )}
            <label className="text-xs text-slate-600">
              Base URL
              <input
                aria-label="联网服务 Base URL"
                value={baseUrl}
                onChange={e => setBaseUrl(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-200 bg-transparent px-2.5 py-1.5 text-xs outline-none focus:border-accent"
              />
            </label>
            <label className="text-xs text-slate-600">
              超时（秒）
              <input
                aria-label="联网服务超时秒数"
                type="number"
                min={1}
                max={300}
                value={timeout}
                onChange={e => setTimeoutValue(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-200 bg-transparent px-2.5 py-1.5 text-xs outline-none focus:border-accent"
              />
            </label>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className="wb-primary inline-flex items-center gap-1.5 text-xs" disabled={saving} onClick={() => void save()}>
              {saving && <Loader2 size={12} className="animate-spin" />} {saving ? '保存中…' : '保存联网设置'}
            </button>
            <button type="button" className="wb-button inline-flex items-center gap-1.5 text-xs" disabled={testing} onClick={() => void test()}>
              {testing && <Loader2 size={12} className="animate-spin" />} {testing ? '测试中…' : '测试联网搜索'}
            </button>
            {notice && <span role="status" className="text-[11px] text-emerald-600">{notice}</span>}
          </div>
          {testResult && (
            <p role="status" className={`text-[11px] leading-5 ${testResult.ok ? 'text-emerald-600' : 'text-danger'}`}>
              {testResult.ok
                ? `联网搜索可用（返回 ${testResult.results ?? 0} 条，${testResult.elapsed_ms} ms）`
                : `联网测试失败：${testResult.error || testResult.code || '未知错误'}`}
            </p>
          )}
        </>
      )}
      {error && <p role="alert" className="text-[11px] leading-5 text-danger">{error}</p>}
    </section>
  )
}
