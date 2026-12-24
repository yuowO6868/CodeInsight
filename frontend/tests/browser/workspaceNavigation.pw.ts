import { expect, test, type Page, type APIRequestContext } from '@playwright/test'

async function conversation(request: APIRequestContext, projectId: number, title: string) {
  const created = await (await request.post(`/api/projects/${projectId}/conversations`)).json()
  await request.patch(`/api/projects/${projectId}/conversations/${created.id}`, { data: { title } })
  return created.id as string
}

const input = (page: Page) => page.locator('.wb-center textarea').first()
const reader = (page: Page) => page.locator('#workspace-materials')

async function waitReady(page: Page, conversationId: string) {
  await expect(input(page)).toBeEnabled()
  await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBe(conversationId)
}

async function treeSnapshot(page: Page) {
  return page.locator('.unified-sidebar').evaluate(root => ({
    projects: [...root.querySelectorAll('.sidebar-project-group')].map(group => ({
      label: group.getAttribute('aria-label'),
      expanded: group.querySelector('.sidebar-project-chevron')?.getAttribute('aria-expanded'),
      rows: [...group.querySelectorAll('[data-conversation-id]')].map(row => ({
        id: row.getAttribute('data-conversation-id'),
        active: row.classList.contains('active'),
      })),
    })),
  }))
}

async function rightSnapshot(page: Page) {
  return page.locator('#workspace-materials').evaluate(root => ({
    tabs: [...root.querySelectorAll('[role="tablist"] [role="tab"]')].map(tab => tab.textContent?.trim()),
    active: root.querySelector('[role="tab"][aria-selected="true"]')?.textContent?.trim(),
  }))
}

async function dragHandle(page: Page, label: string, deltaX: number) {
  const handle = (await page.getByRole('separator', { name: label, exact: true }).boundingBox())!
  const x = handle.x + handle.width / 2
  const y = handle.y + 160
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + deltaX, y, { steps: 6 })
  await page.mouse.up()
}

test('左侧项目会话树稳定：展开、切换对话、模块与文件互不影响，引用打开右栏，返回恢复，布局可复位', async ({ page, request }) => {
  const active = await conversation(request, 1, '主线对话')
  const other = await conversation(request, 1, '另一段对话')
  const otherProject = await conversation(request, 2, '另一项目对话')
  await page.addInitScript(({ active, otherProject }) => {
    localStorage.setItem('ci.projectId', '1')
    localStorage.setItem('ci.activeConversation.1', active)
    localStorage.setItem('ci.activeConversation.2', otherProject)
  }, { active, otherProject })
  await page.goto('/')
  await waitReady(page, active)

  const activeGroup = page.locator('.sidebar-project-group.active')
  await expect(activeGroup).toHaveAttribute('aria-label', '项目 example-main')
  await expect(page.getByRole('list', { name: '项目列表', exact: true })).toContainText('example-other')
  const activeRow = page.locator(`[data-conversation-id="${active}"]`)
  await expect(activeRow).toHaveClass(/active/)
  await expect(activeRow).toBeVisible()
  await expect(page.locator(`[data-conversation-id="${other}"]`)).toBeVisible()

  // 2. 展开其他项目：只在本行下方显示会话，不切换项目、不改变中栏。
  await page.getByRole('button', { name: '展开项目 example-other', exact: true }).click()
  await expect(page.locator(`[data-conversation-id="${otherProject}"]`)).toBeVisible()
  await expect(page.getByRole('button', { name: '折叠项目 example-other', exact: true })).toBeVisible()
  await expect(page.locator('.sidebar-project-group.active')).toHaveAttribute('aria-label', '项目 example-main')
  await expect(page.locator('.files-module')).toHaveCount(0)
  await expect(page.getByRole('navigation', { name: '工作台视图' }).getByRole('button', { name: '对话', exact: true })).toHaveAttribute('aria-current', 'page')
  expect(new URL(page.url()).searchParams.get('project')).toBe('1')

  // 3. 点击会话：中栏加载该会话，已有的项目展开状态保持。
  const beforeOpen = await treeSnapshot(page)
  await page.locator(`[data-conversation-id="${other}"]`).getByRole('button').first().click()
  await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBe(other)
  await expect(page.locator(`[data-conversation-id="${other}"]`)).toHaveClass(/active/)
  await expect(page.locator(`[data-conversation-id="${active}"]`)).not.toHaveClass(/active/)
  await expect.poll(async () => {
    const snapshot = await treeSnapshot(page)
    return snapshot.projects.map(project => [project.label, project.expanded, project.rows.length])
  }).toEqual(beforeOpen.projects.map(project => [project.label, project.expanded, project.rows.length]))

  // 4. 切换文件 / 关系图 / 时间线：左侧树和当前会话不变，只切换中栏。
  const stableTree = await treeSnapshot(page)
  const modules = page.getByRole('navigation', { name: '工作台视图' })
  for (const [label, marker] of [
    ['文件', page.locator('.files-module')],
    ['关系图', page.locator('[aria-label="关系图模式"]')],
    ['时间线', page.getByRole('heading', { name: '演进时间线', exact: true })],
  ] as const) {
    await modules.getByRole('button', { name: label, exact: true }).click()
    await expect(marker.first()).toBeVisible()
    await expect(page.locator(`[data-conversation-id="${other}"]`)).toHaveClass(/active/)
    expect(await treeSnapshot(page)).toEqual(stableTree)
  }
  await modules.getByRole('button', { name: '对话', exact: true }).click()
  await expect(input(page)).toBeEnabled()
  expect(new URL(page.url()).searchParams.get('conversation')).toBe(other)

  // 准备当前会话的长回答和源码引用。
  await input(page).fill('SQL 是什么 __fixture_long__')
  await page.getByRole('button', { name: '发送', exact: true }).click()
  await expect(page.locator('.assistant-answer').last()).toContainText('第 23 段', { timeout: 20000 })
  await expect(page.getByRole('button', { name: '停止生成', exact: true })).toHaveCount(0)
  await input(page).fill('SQL 是什么 __fixture_review_code__')
  await page.getByRole('button', { name: '发送', exact: true }).click()
  await expect(page.locator('.assistant-answer').last()).toContainText('按下保存键', { timeout: 20000 })
  await expect(page.getByRole('button', { name: '停止生成', exact: true })).toHaveCount(0)

  // 7. 记录对话草稿，稍后切回时验证恢复。
  const chatScroll = page.locator('[data-chat-scroll]')
  await input(page).fill('切到文件模块也要保留的草稿')

  // 6. 点击回答源码引用：右栏打开并定位文件，中栏仍在原会话。
  const citation = page.locator('.reply-citation').last()
  await expect(citation).toBeVisible()
  await citation.click()
  await expect(reader(page).getByRole('spinbutton', { name: '跳到行号', exact: true })).toBeVisible()
  await expect(reader(page).locator('.monaco-editor')).toBeVisible()
  await expect(reader(page).getByRole('tab', { name: 'store.py', exact: true })).toBeVisible()
  await expect(input(page)).toBeVisible()
  await expect(input(page)).toHaveValue('切到文件模块也要保留的草稿')
  await expect(page.locator(`[data-conversation-id="${other}"]`)).toHaveClass(/active/)
  expect(await treeSnapshot(page)).toEqual(stableTree)
  // 点击引用后浏览器会把对话滚到引用位置，这里重新记录一个中间位置用于验证返回恢复。
  await chatScroll.evaluate(element => { element.scrollTop = 260 })
  await expect.poll(() => chatScroll.evaluate(element => element.scrollTop)).toBe(260)
  const rightBeforeFiles = await rightSnapshot(page)

  // 5. 文件模块打开文件：只更新中栏预览，不改当前会话和右栏页签。
  await modules.getByRole('button', { name: '文件', exact: true }).click()
  const filesModule = page.locator('.files-module')
  await expect(filesModule).toBeVisible()
  await filesModule.getByTestId('tree-file').filter({ hasText: 'README.md' }).click()
  await expect(filesModule.locator('.files-preview-pane')).toContainText('离线示例项目')
  await filesModule.getByRole('button', { name: '源码', exact: true }).click()
  await expect(filesModule.locator('.files-preview-pane')).toContainText('# example-main')
  await filesModule.getByRole('button', { name: '预览', exact: true }).click()
  await expect(filesModule.locator('.files-preview-pane')).toContainText('离线示例项目')
  await expect(page.locator(`[data-conversation-id="${other}"]`)).toHaveClass(/active/)
  expect(new URL(page.url()).searchParams.get('conversation')).toBe(other)
  expect(await rightSnapshot(page)).toEqual(rightBeforeFiles)
  expect(await treeSnapshot(page)).toEqual(stableTree)
  await expect(reader(page).locator('.monaco-editor')).toBeVisible()

  // 7. 返回对话：恢复原会话、草稿和滚动位置。
  await modules.getByRole('button', { name: '对话', exact: true }).click()
  await expect(input(page)).toBeEnabled()
  await expect(input(page)).toHaveValue('切到文件模块也要保留的草稿')
  await expect(page.locator('.assistant-answer').last()).toContainText('按下保存键')
  await expect.poll(() => chatScroll.evaluate(element => element.scrollTop)).toBe(260)
  await expect(page.locator(`[data-conversation-id="${other}"]`)).toHaveClass(/active/)

  // 9. 折叠/展开左右栏及拖动宽度：内容与会话状态不丢。
  const leftPanel = page.locator('#workspace-left')
  const leftWidth = page.locator('.wb-app')
  await dragHandle(page, '调整左栏宽度', 36)
  const widenedLeft = await leftWidth.evaluate(element => Number(getComputedStyle(element).getPropertyValue('--left-width').replace('px', '')))
  expect(widenedLeft).toBeGreaterThan(296)
  await page.getByRole('button', { name: '项目与对话', exact: true }).click()
  await expect(leftPanel).toBeHidden()
  await page.getByRole('button', { name: '项目与对话', exact: true }).click()
  await expect(leftPanel).toBeVisible()
  await expect(page.locator(`[data-conversation-id="${other}"]`)).toHaveClass(/active/)
  expect(await treeSnapshot(page)).toEqual(stableTree)
  await page.getByRole('button', { name: '隐藏材料', exact: true }).click()
  await expect(reader(page)).toBeHidden()
  await page.locator('[data-material-toggle]').click()
  await expect(reader(page)).toBeVisible()
  await expect.poll(() => reader(page).evaluate(element => Math.round(element.getBoundingClientRect().width))).toBe(420)
  await expect.poll(() => reader(page).evaluate(element => element.getAnimations().filter(animation => animation.playState === 'running').length)).toBe(0)
  expect(await rightSnapshot(page)).toEqual(rightBeforeFiles)
  await dragHandle(page, '调整右栏宽度', -44)
  const widenedRight = await page.locator('#workspace-materials').evaluate(element => element.getBoundingClientRect().width)
  expect(widenedRight).toBeGreaterThan(420)

  // 10. 恢复默认布局：宽度回到 296 / 420 且桌面展开，模块、会话与右栏页签保持。
  await modules.getByRole('button', { name: '文件', exact: true }).click()
  await expect(filesModule).toBeVisible()
  await page.getByRole('button', { name: '恢复布局', exact: true }).click()
  await expect.poll(() => page.locator('#workspace-materials').evaluate(element => Math.round(element.getBoundingClientRect().width))).toBe(420)
  expect(await leftWidth.evaluate(element => Math.round(Number(getComputedStyle(element).getPropertyValue('--left-width').replace('px', ''))))).toBe(296)
  await expect(leftPanel).toBeVisible()
  await expect(reader(page)).toBeVisible()
  await expect(filesModule).toBeVisible()
  await expect(page.locator(`[data-conversation-id="${other}"]`)).toHaveClass(/active/)
  expect(await rightSnapshot(page)).toEqual(rightBeforeFiles)
  expect(new URL(page.url()).searchParams.get('conversation')).toBe(other)
})

test('切换项目更新上下文，但保持当前中栏模块，右栏切到各自项目工作区', async ({ page, request }) => {
  const first = await conversation(request, 1, '项目一对话')
  const second = await conversation(request, 2, '项目二对话')
  await page.addInitScript(({ first, second }) => {
    localStorage.setItem('ci.projectId', '1')
    localStorage.setItem('ci.activeConversation.1', first)
    localStorage.setItem('ci.activeConversation.2', second)
  }, { first, second })
  await page.goto('/')
  await waitReady(page, first)
  await expect(page.locator('.sidebar-workspace-status')).toContainText('example-main')

  // 在项目一的文件模块打开文件并显式送到右栏，同时保留一段对话草稿。
  await page.getByRole('navigation', { name: '工作台视图' }).getByRole('button', { name: '文件', exact: true }).click()
  const filesModule = page.locator('.files-module')
  await expect(filesModule).toBeVisible()
  await filesModule.getByTestId('tree-file').filter({ hasText: 'store.py' }).click()
  await filesModule.getByRole('button', { name: '在右侧打开', exact: true }).click()
  await expect(reader(page).getByRole('tab', { name: 'store.py', exact: true })).toBeVisible()
  await expect(reader(page).locator('.monaco-editor')).toBeVisible()
  await page.getByRole('navigation', { name: '工作台视图' }).getByRole('button', { name: '对话', exact: true }).click()
  await input(page).fill('项目一未发送的草稿')
  await page.getByRole('navigation', { name: '工作台视图' }).getByRole('button', { name: '文件', exact: true }).click()
  await expect(filesModule).toBeVisible()

  // 8. 切到示例二：项目上下文/标题更新，文件模块保持，右栏使用项目二自己的工作区。
  await page.getByRole('button', { name: 'example-other', exact: true }).click()
  await expect.poll(() => new URL(page.url()).searchParams.get('project')).toBe('2')
  await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBe(second)
  await expect(filesModule).toBeVisible()
  await expect(page.locator('.sidebar-project-group.active')).toHaveAttribute('aria-label', '项目 example-other')
  await expect(page.locator(`[data-conversation-id="${second}"]`)).toHaveClass(/active/)
  await expect(page.locator('.sidebar-workspace-status')).toContainText('example-other')
  await expect(reader(page).getByRole('tab', { name: 'store.py', exact: true })).toHaveCount(0)
  const secondTabs = await rightSnapshot(page)
  expect(secondTabs.tabs).not.toContain('store.py')

  // 切回项目一：仍停留在文件模块，右栏恢复项目一的源码页签，草稿也保留。
  await page.getByRole('button', { name: 'example-main', exact: true }).click()
  await expect.poll(() => new URL(page.url()).searchParams.get('project')).toBe('1')
  await expect.poll(() => new URL(page.url()).searchParams.get('conversation')).toBe(first)
  await expect(filesModule).toBeVisible()
  await expect(page.locator('.sidebar-project-group.active')).toHaveAttribute('aria-label', '项目 example-main')
  await expect(page.locator(`[data-conversation-id="${first}"]`)).toHaveClass(/active/)
  await expect(page.locator('.sidebar-workspace-status')).toContainText('example-main')
  await expect(reader(page).getByRole('tab', { name: 'store.py', exact: true })).toBeVisible()
  await expect(reader(page).locator('.monaco-editor')).toBeVisible()
  await page.getByRole('navigation', { name: '工作台视图' }).getByRole('button', { name: '对话', exact: true }).click()
  await expect(input(page)).toBeEnabled()
  await expect(input(page)).toHaveValue('项目一未发送的草稿')
})
