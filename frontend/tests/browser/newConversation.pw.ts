import { expect, test, type Page, type APIRequestContext } from '@playwright/test'
import { resolve } from 'node:path'

async function seedConversation(request: APIRequestContext, projectId: number, title: string) {
  const created = await (await request.post(`/api/projects/${projectId}/conversations`)).json()
  await request.patch(`/api/projects/${projectId}/conversations/${created.id}`, { data: { title } })
  return created.id as string
}

async function countConversations(request: APIRequestContext, projectId: number) {
  let cursor = 0
  let total = 0
  while (true) {
    const data = await (await request.get(`/api/conversations?project_id=${projectId}&q=&archived=false&cursor=${cursor}&limit=100`)).json()
    total += data.items.length
    if (data.next_cursor === null) return total
    cursor = data.next_cursor
  }
}

async function ready(page: Page, request: APIRequestContext, projectId = 1) {
  const existing = await seedConversation(request, projectId, `已有会话-${Date.now()}`)
  await page.addInitScript(({ projectId, existing }) => {
    localStorage.setItem('ci.projectId', String(projectId))
    localStorage.setItem(`ci.activeConversation.${projectId}`, existing)
  }, { projectId, existing })
  await page.goto('/')
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBe(existing)
  return existing
}

test('新建对话进入空白启动界面：选项目、搜索、暂不选、创建项目都不创建会话', async ({ page, request }) => {
  const folder = 'D:\\演示\\新建项目'
  await ready(page, request, 1)
  let conversationCreates = 0
  page.on('request', req => {
    if (req.method() === 'POST' && /\/api\/projects\/\d+\/conversations$/.test(req.url())) conversationCreates++
  })
  const project2Before = await countConversations(request, 2)
  let projectCreates = 0
  await page.route('**/api/local/select-folder', route => route.fulfill({ json: { root_path: folder } }))
  await page.route('**/api/projects/99/files', route => route.fulfill({ json: [] }))
  await page.route('**/api/projects/99', route => route.fulfill({ json: {
    id: 99, name: '新建演示项目', root_path: folder, head_commit: 'abc', head_branch: 'main', indexed_at: '',
    index_epoch: 1, files: 0, symbols: 0, chunks: 0, edges: 0, concepts: 0, concept_instances: 0,
    status: 'ready', index_error: null, source_available: true,
  } }))
  await page.route('**/api/projects', async route => {
    if (route.request().method() !== 'POST') { await route.continue(); return }
    projectCreates++
    await route.fulfill({ status: 202, json: { id: 99, name: '新建演示项目', root_path: folder, status: 'indexing', head_commit: null, head_branch: null } })
  })

  // 1. 点击新建：进入启动界面，不创建数据库记录。
  await page.getByRole('button', { name: '新建对话', exact: true }).click()
  await expect(page.locator('.chat-launch')).toBeVisible()
  await expect(page.getByRole('heading', { name: '今天想探索什么？', exact: true })).toBeVisible()
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  const trigger = page.getByRole('button', { name: /^选择对话项目：/ })
  await expect(trigger).toHaveAttribute('aria-label', '选择对话项目：example-main')
  expect(new URL(page.url()).searchParams.get('conversation')).toBeNull()
  expect(conversationCreates).toBe(0)
  await page.locator('.wb-center textarea').fill('先写一半的草稿')

  // 2. 选择项目：弹层可搜索，切换项目只更新上下文，不创建会话，草稿保留。
  await trigger.click()
  await expect(page.getByRole('listbox', { name: '项目列表', exact: true })).toBeVisible()
  await page.getByRole('textbox', { name: '搜索项目', exact: true }).fill('other')
  await expect(page.getByRole('option', { name: 'example-other', exact: true })).toBeVisible()
  await expect(page.getByRole('option', { name: 'example-main', exact: true })).toHaveCount(0)
  await page.getByRole('textbox', { name: '搜索项目', exact: true }).fill('')
  await expect(page.getByRole('option', { name: 'example-main', exact: true })).toBeVisible()
  await page.getByRole('option', { name: 'example-other', exact: true }).click()
  await expect(page.getByRole('listbox', { name: '项目列表', exact: true })).toHaveCount(0)
  await expect(trigger).toHaveAttribute('aria-label', '选择对话项目：example-other')
  await expect(page.locator('.sidebar-project-group.active')).toHaveAttribute('aria-label', '项目 example-other')
  await expect(page.locator('.chat-launch')).toBeVisible()
  await expect(page.locator('.wb-center textarea')).toHaveValue('先写一半的草稿')
  await expect.poll(() => new URL(page.url()).searchParams.get('project')).toBe('2')
  expect(new URL(page.url()).searchParams.get('conversation')).toBeNull()
  expect(conversationCreates).toBe(0)
  expect(await countConversations(request, 2)).toBe(project2Before)

  // 3. 不在项目中工作：保留启动界面，不创建会话，发送框禁用并说明原因。
  await trigger.click()
  await page.getByRole('button', { name: '不在项目中工作', exact: true }).click()
  await expect(trigger).toHaveAttribute('aria-label', '选择对话项目：不在项目中工作')
  await expect(page.locator('.wb-center textarea')).toBeDisabled()
  await expect(page.locator('.chat-launch').getByRole('status')).toContainText('当前不在项目中工作')
  expect(conversationCreates).toBe(0)
  await trigger.click()
  await page.getByRole('option', { name: 'example-main', exact: true }).click()
  await expect(trigger).toHaveAttribute('aria-label', '选择对话项目：example-main')
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  await expect(page.locator('.wb-center textarea')).toHaveValue('先写一半的草稿')

  // 4. 从选择器创建项目：成功后自动选中并回到启动界面，不创建会话，草稿保留。
  await trigger.click()
  await page.getByRole('button', { name: '创建项目', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '导入项目并建索引' })
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '选择文件夹', exact: true }).click()
  await expect(dialog.getByText(folder, { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: '导入并建索引', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(trigger).toHaveAttribute('aria-label', '选择对话项目：新建演示项目')
  await expect(page.locator('.chat-launch')).toBeVisible()
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  await expect(page.locator('.wb-center textarea')).toHaveValue('先写一半的草稿')
  await expect(page.getByRole('list', { name: '项目列表', exact: true })).toContainText('新建演示项目')
  await expect.poll(() => new URL(page.url()).searchParams.get('project')).toBe('99')
  expect(new URL(page.url()).searchParams.get('conversation')).toBeNull()
  expect(conversationCreates).toBe(0)
  expect(projectCreates).toBe(1)

  // 模块切换不影响启动界面、选择的项目和草稿，也不产生会话。
  const modules = page.getByRole('navigation', { name: '工作台视图' })
  await modules.getByRole('button', { name: '文件', exact: true }).click()
  await expect(page.locator('.files-module')).toBeVisible()
  await modules.getByRole('button', { name: '对话', exact: true }).click()
  await expect(page.locator('.chat-launch')).toBeVisible()
  await expect(trigger).toHaveAttribute('aria-label', '选择对话项目：新建演示项目')
  await expect(page.locator('.wb-center textarea')).toHaveValue('先写一半的草稿')
  expect(conversationCreates).toBe(0)
})

test('首次发送才创建会话；点击和连续切换已有会话绝不触发创建接口', async ({ page, request }) => {
  const existing = await ready(page, request, 1)
  const before = await countConversations(request, 1)
  let conversationCreates = 0
  page.on('request', req => {
    if (req.method() === 'POST' && /\/api\/projects\/\d+\/conversations$/.test(req.url())) conversationCreates++
  })

  await page.getByRole('button', { name: '新建对话', exact: true }).click()
  await expect(page.locator('.chat-launch')).toBeVisible()
  expect(new URL(page.url()).searchParams.get('conversation')).toBeNull()
  expect(await countConversations(request, 1)).toBe(before)

  // 发送第一条消息：此时才创建唯一一条正式会话。
  await page.locator('.wb-center textarea').fill('SQL 是什么')
  await page.getByRole('button', { name: '发送', exact: true }).click()
  const answer = page.locator('.assistant-answer').last()
  await expect(answer).toContainText('查询和管理', { timeout: 20000 })
  await expect(page.getByRole('button', { name: '停止生成', exact: true })).toHaveCount(0)
  await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBeTruthy()
  const created = new URL(page.url()).searchParams.get('conversation')!
  expect(created).not.toBe(existing)
  await expect(page.locator(`[data-conversation-id="${created}"]`)).toBeVisible()
  await expect(page.locator(`[data-conversation-id="${created}"]`)).toHaveClass(/active/)
  expect(await countConversations(request, 1)).toBe(before + 1)
  expect(conversationCreates).toBe(0)

  // 点击已有会话：只加载历史，不触发创建接口，也不增加记录。
  const totalWithNew = await countConversations(request, 1)
  await page.locator(`[data-conversation-id="${existing}"]`).getByRole('button').first().click()
  await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBe(existing)
  expect(await countConversations(request, 1)).toBe(totalWithNew)
  expect(conversationCreates).toBe(0)

  // 连续来回切换会话：不产生新记录，不出现重复行。
  for (let index = 0; index < 4; index++) {
    const target = index % 2 === 0 ? created : existing
    await page.locator(`[data-conversation-id="${target}"]`).getByRole('button').first().click()
    await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBe(target)
    expect(await page.locator(`[data-conversation-id="${target}"]`).count()).toBe(1)
  }
  expect(await countConversations(request, 1)).toBe(totalWithNew)
  expect(conversationCreates).toBe(0)
})

test('首次发送网络失败后重试复用同一会话与请求 ID，只创建一个会话', async ({ page, request }) => {
  await ready(page, request, 1)
  const before = await countConversations(request, 1)
  let conversationCreates = 0
  page.on('request', req => {
    if (req.method() === 'POST' && /\/api\/projects\/\d+\/conversations$/.test(req.url())) conversationCreates++
  })
  const bodies: Array<{ conversation_id?: string; request_id?: string; question: string; project_id: number }> = []
  await page.route('**/api/query/stream', async route => {
    bodies.push(route.request().postDataJSON())
    if (bodies.length === 1) { await route.abort('failed'); return }
    await route.continue()
  })

  await page.getByRole('button', { name: '新建对话', exact: true }).click()
  const question = 'SQL 是什么 __fixture_retry_new__'
  await page.locator('.wb-center textarea').fill(question)
  await page.getByRole('button', { name: '发送', exact: true }).click()
  await expect.poll(() => bodies.length).toBe(1)
  await expect(page.locator('.wb-center textarea')).toHaveValue(question)
  // 未确认前：不写入地址栏、数据库里也还没有新会话。
  expect(new URL(page.url()).searchParams.get('conversation')).toBeNull()
  expect(await countConversations(request, 1)).toBe(before)
  expect(conversationCreates).toBe(0)

  // 用户重试：复用同一个 conversation_id 与 request_id，服务端只落一条会话。
  await page.getByRole('button', { name: '发送', exact: true }).click()
  await expect.poll(() => bodies.length).toBe(2)
  await expect(page.locator('.assistant-answer').last()).toContainText('查询和管理', { timeout: 20000 })
  await expect(page.getByRole('button', { name: '停止生成', exact: true })).toHaveCount(0)
  expect(bodies[1].conversation_id).toBe(bodies[0].conversation_id)
  expect(bodies[1].request_id).toBe(bodies[0].request_id)
  expect(bodies[0].conversation_id).toBeTruthy()
  await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBe(bodies[0].conversation_id)
  expect(await countConversations(request, 1)).toBe(before + 1)
  expect(conversationCreates).toBe(0)
  await expect(page.locator(`[data-conversation-id="${bodies[0].conversation_id}"]`)).toHaveCount(1)
})

test('文件树只存在于中间文件模块内部，左侧始终是项目与会话树', async ({ page, request }) => {
  const existing = await ready(page, request, 1)
  const sidebar = page.locator('.unified-sidebar')
  await expect(sidebar.getByRole('list', { name: '项目列表', exact: true })).toBeVisible()
  await expect(sidebar.getByTestId('tree-file')).toHaveCount(0)
  await expect(page.locator('.files-tree-pane')).toHaveCount(0)

  const modules = page.getByRole('navigation', { name: '工作台视图' })
  await modules.getByRole('button', { name: '文件', exact: true }).click()
  await expect(page.locator('.files-module .files-tree-pane')).toBeVisible()
  await expect(page.locator('.files-tree-pane')).toHaveCount(1)
  await expect(sidebar.getByTestId('tree-file')).toHaveCount(0)
  await expect(sidebar.getByRole('list', { name: '项目列表', exact: true })).toBeVisible()
  await expect(page.locator(`[data-conversation-id="${existing}"]`)).toHaveClass(/active/)
  await expect(new URL(page.url()).searchParams.get('conversation')).toBe(existing)
  await page.screenshot({ path: resolve('..', '.ci/browser/files-module-only-center.png'), animations: 'disabled' })

  await modules.getByRole('button', { name: '对话', exact: true }).click()
  await expect(page.locator('.files-tree-pane')).toHaveCount(0)
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  await expect(page.locator(`[data-conversation-id="${existing}"]`)).toHaveClass(/active/)
})
