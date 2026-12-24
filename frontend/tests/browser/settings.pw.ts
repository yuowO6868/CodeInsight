import { expect, test, type Page } from '@playwright/test'

async function openSettings(page: Page) {
  await page.getByRole('button', { name: '模型设置', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '模型设置' })
  await expect(dialog).toBeVisible()
  return dialog
}

async function addProvider(
  page: Page,
  dialog: ReturnType<typeof page.getByRole>,
  name: string,
  template = '自定义（OpenAI 兼容）',
) {
  await dialog.getByRole('button', { name: '添加供应商' }).click()
  await expect(dialog.getByRole('region', { name: '供应商模板' })).toBeVisible()
  await dialog.getByRole('button', { name: `添加模板：${template}` }).click()
  const card = dialog.getByRole('region', { name: /供应商配置/ })
  await card.getByLabel('供应商名称').fill(name)
  return dialog.getByRole('region', { name: `供应商配置：${name}` })
}

test.beforeEach(async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
})

test.afterEach(async ({ request }) => {
  await request.put('/api/settings/models', { data: { providers: [], active: null } })
})

test('供应商多模型：协议切换、拉取模型、创建/删除/切换、测试连接、保存脱敏与重开恢复', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/api/settings/models/test', async route => {
    const body = JSON.parse(route.request().postData() || '{}')
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, reply: 'OK', model_id: body.model, elapsed_ms: 12 }),
    })
  })
  await page.route('**/api/settings/models/discover', async route => {
    const body = JSON.parse(route.request().postData() || '{}')
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        models: ['deepseek-chat', 'deepseek-flash', 'deepseek-v4-pro'],
        count: 3,
        elapsed_ms: 8,
        protocol: body.protocol,
      }),
    })
  })

  const dialog = await openSettings(page)
  await expect(dialog.getByRole('radio', { name: '使用环境变量默认模型' })).toHaveAttribute(
    'aria-checked',
    'true',
  )
  await expect(dialog.getByText('未检测到 CI_LLM_API_KEY')).toBeVisible()

  // 通过模板添加：选自定义 OpenAI 模板后，协议切换会自动更新默认 Base URL。
  await dialog.getByRole('button', { name: '添加供应商' }).click()
  const templatePanel = dialog.getByRole('region', { name: '供应商模板' })
  await expect(templatePanel).toBeVisible()
  await expect(templatePanel.getByRole('button', { name: '添加模板：DeepSeek' })).toBeVisible()
  await templatePanel.getByRole('button', { name: '添加模板：自定义（OpenAI 兼容）' }).click()
  let card = dialog.getByRole('region', { name: /供应商配置/ })
  await card.getByRole('button', { name: 'Anthropic 兼容' }).click()
  await expect(card.getByLabel('Base URL')).toHaveValue('https://api.anthropic.com')
  await card.getByRole('button', { name: 'OpenAI 兼容' }).click()
  await expect(card.getByLabel('Base URL')).toHaveValue('https://api.deepseek.com/v1')

  await card.getByLabel('供应商名称').fill('DeepSeek 测试')
  card = dialog.getByRole('region', { name: '供应商配置：DeepSeek 测试' })
  await card.getByLabel('API Key').fill('sk-secret-key')

  // 手动创建一个模型，首次配置自动成为当前使用。
  await card.getByLabel('为 DeepSeek 测试 添加模型型号').fill('deepseek-chat')
  await card.getByRole('button', { name: '添加模型' }).click()
  await expect(card.getByRole('radio', { name: '将「DeepSeek 测试 / deepseek-chat」设为当前模型' })).toHaveAttribute(
    'aria-checked',
    'true',
  )
  await expect(card.getByText('当前使用', { exact: true }).first()).toBeVisible()

  // 拉取供应商模型列表：已存在的标记为已添加，其余可单个加入或全部加入。
  await card.getByRole('button', { name: '拉取可用模型' }).click()
  await expect(card.getByText(/供应商返回 3 个模型/)).toBeVisible()
  await expect(card.getByRole('button', { name: 'deepseek-chat 已添加' })).toBeDisabled()
  await card.getByRole('button', { name: '添加模型 deepseek-flash' }).click()
  await expect(card.getByRole('button', { name: 'deepseek-flash 已添加' })).toBeDisabled()
  await card.getByRole('button', { name: '添加全部（1）' }).click()
  await expect(card.getByLabel('模型型号', { exact: true })).toHaveCount(3)

  // 切换当前使用型号，并测试该型号连接。
  const flashRadio = card.getByRole('radio', { name: '将「DeepSeek 测试 / deepseek-flash」设为当前模型' })
  await flashRadio.click()
  await expect(flashRadio).toHaveAttribute('aria-checked', 'true')
  await card.getByRole('button', { name: '测试模型：DeepSeek 测试 / deepseek-flash' }).click()
  await expect(card.getByText(/连接成功 · deepseek-flash · 12ms · 回复：OK/)).toBeVisible()

  // 删除一个模型，保存。
  await card.getByRole('button', { name: '删除模型：deepseek-v4-pro' }).click()
  await expect(card.getByLabel('模型型号', { exact: true })).toHaveCount(2)
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(dialog.getByText('已保存 · 下一次提问起生效')).toBeVisible()
  await expect(card.getByText('已保存密钥')).toBeVisible()
  await expect(card.getByLabel('API Key')).toHaveValue('')

  // 重新加载页面并重新打开：供应商、模型列表、当前型号都恢复，密钥不显示明文。
  await page.reload()
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  let reopened = await openSettings(page)
  const savedCard = reopened.getByRole('region', { name: '供应商配置：DeepSeek 测试' })
  await expect(savedCard).toBeVisible()
  await expect(savedCard.getByLabel('模型型号', { exact: true })).toHaveCount(2)
  await expect(savedCard.getByLabel('API Key')).toHaveValue('')
  await expect(savedCard.getByLabel('API Key')).toHaveAttribute('placeholder', '已保存（留空保持不变）')
  await expect(savedCard.getByText('已保存密钥')).toBeVisible()
  await expect(
    savedCard.getByRole('radio', { name: '将「DeepSeek 测试 / deepseek-flash」设为当前模型' }),
  ).toHaveAttribute('aria-checked', 'true')
  expect(await reopened.textContent()).not.toContain('sk-secret-key')

  // 再添加一个 Anthropic 供应商和模型，并切换当前使用。
  const claudeCard = await addProvider(page, reopened, 'Claude 测试')
  await claudeCard.getByRole('button', { name: 'Anthropic 兼容' }).click()
  await expect(claudeCard.getByLabel('Base URL')).toHaveValue('https://api.anthropic.com')
  await claudeCard.getByLabel('为 Claude 测试 添加模型型号').fill('claude-sonnet-5')
  await claudeCard.getByLabel('为 Claude 测试 添加模型型号').press('Enter')
  const claudeRadio = claudeCard.getByRole('radio', {
    name: '将「Claude 测试 / claude-sonnet-5」设为当前模型',
  })
  await claudeRadio.click()
  await expect(claudeRadio).toHaveAttribute('aria-checked', 'true')
  await reopened.getByRole('button', { name: '保存', exact: true }).click()
  await expect(reopened.getByText('已保存 · 下一次提问起生效')).toBeVisible()

  await page.reload()
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  reopened = await openSettings(page)
  const secondCard = reopened.getByRole('region', { name: '供应商配置：Claude 测试' })
  await expect(
    secondCard.getByRole('radio', { name: '将「Claude 测试 / claude-sonnet-5」设为当前模型' }),
  ).toHaveAttribute('aria-checked', 'true')
  // 当前激活在 Claude：切回 DeepSeek 供应商查看其状态。
  await reopened.getByRole('button', { name: '选择供应商：DeepSeek 测试' }).click()
  const firstCard = reopened.getByRole('region', { name: '供应商配置：DeepSeek 测试' })
  await expect(
    firstCard.getByRole('radio', { name: '将「DeepSeek 测试 / deepseek-flash」设为当前模型' }),
  ).toHaveAttribute('aria-checked', 'false')
  await expect(firstCard.getByText('已保存密钥')).toBeVisible()
  await expect(reopened.getByRole('radio', { name: '使用环境变量默认模型' })).toHaveAttribute(
    'aria-checked',
    'false',
  )

  // 选回环境变量默认也可以保存。
  await reopened.getByRole('radio', { name: '使用环境变量默认模型' }).click()
  await reopened.getByRole('button', { name: '保存', exact: true }).click()
  await expect(reopened.getByText('已保存 · 下一次提问起生效')).toBeVisible()
  await expect(reopened.getByRole('radio', { name: '使用环境变量默认模型' })).toHaveAttribute(
    'aria-checked',
    'true',
  )

  expect(errors).toEqual([])
})

test('模型设置：表单校验、重复模型、测试/拉取失败提示', async ({ page }) => {
  await page.route('**/api/settings/models/test', async route => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: false, error: '上游返回 401：invalid api key', elapsed_ms: 5 }),
    })
  })
  await page.route('**/api/settings/models/discover', async route => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: false, error: '上游返回 401：invalid key', elapsed_ms: 5 }),
    })
  })
  const dialog = await openSettings(page)
  const card = await addProvider(page, dialog, '测试供应商')

  // 没有模型型号时保存被拦截。
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(dialog.getByRole('alert').filter({ hasText: '测试供应商：至少添加一个模型型号' })).toBeVisible()
  await expect(card.getByRole('alert').filter({ hasText: '请先修正：至少添加一个模型型号' })).toBeVisible()

  // 创建模型、修复校验、测试连接失败。
  await card.getByLabel('为 测试供应商 添加模型型号').fill('deepseek-chat')
  await card.getByRole('button', { name: '添加模型' }).click()
  await card.getByRole('button', { name: '测试模型：测试供应商 / deepseek-chat' }).click()
  await expect(card.getByText(/连接失败：上游返回 401：invalid api key/)).toBeVisible()

  // 重复添加同名模型被拦截。
  await card.getByLabel('为 测试供应商 添加模型型号').fill('deepseek-chat')
  await card.getByRole('button', { name: '添加模型' }).click()
  await expect(card.getByRole('alert').filter({ hasText: '该供应商下已有模型型号：deepseek-chat' })).toBeVisible()

  // Base URL 不合法时测试直接给出本地校验错误。
  await card.getByLabel('Base URL').fill('not-a-url')
  await card.getByRole('button', { name: '测试模型：测试供应商 / deepseek-chat' }).click()
  await expect(card.getByText(/连接失败：Base URL 需以 http/)).toBeVisible()

  // 拉取模型列表失败提示。
  await card.getByRole('button', { name: '拉取可用模型' }).click()
  await expect(card.getByText('拉取模型列表失败：Base URL 需以 http:// 或 https:// 开头')).toBeVisible()
  await card.getByLabel('Base URL').fill('https://api.example.com/v1')
  await card.getByRole('button', { name: '拉取可用模型' }).click()
  await expect(card.getByText(/拉取模型列表失败：上游返回 401：invalid key/)).toBeVisible()
})

test('供应商模板：DeepSeek 预设自动填好地址和模型，保存即可用', async ({ page }) => {
  const dialog = await openSettings(page)
  await dialog.getByRole('button', { name: '添加供应商' }).click()
  await dialog.getByRole('button', { name: '添加模板：DeepSeek' }).click()
  const card = dialog.getByRole('region', { name: '供应商配置：DeepSeek' })
  await expect(card.getByLabel('Base URL')).toHaveValue('https://api.deepseek.com/v1')
  await expect(card.getByLabel('模型型号', { exact: true })).toHaveCount(3)
  await expect(
    card.getByRole('radio', { name: '将「DeepSeek / deepseek-flash」设为当前模型' }),
  ).toHaveAttribute('aria-checked', 'true')
  await card.getByLabel('API Key').fill('sk-deepseek-test')
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(dialog.getByText('已保存 · 下一次提问起生效')).toBeVisible()
  await expect(dialog.getByRole('button', { name: '选择供应商：DeepSeek' })).toBeVisible()
})
