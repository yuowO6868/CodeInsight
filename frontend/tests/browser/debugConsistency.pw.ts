import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page, request }) => {
  const conversation = await (await request.post('/api/projects/1/conversations')).json()
  await page.addInitScript(cid => { localStorage.setItem('ci.projectId', '1'); localStorage.setItem('ci.activeConversation.1', cid) }, conversation.id)
})

test('新建对话只进入启动界面，不调用创建接口；切换项目也不产生空记录', async ({ page, request }) => {
  const listProject2 = async () => {
    const pageData = await (await request.get('/api/conversations?q=&archived=false&cursor=0&limit=100')).json()
    return pageData.items.filter((item: { project_id: number }) => item.project_id === 2).length
  }
  const before = await listProject2()
  let creates = 0
  page.on('request', req => {
    if (req.method() === 'POST' && /\/api\/projects\/\d+\/conversations$/.test(req.url())) creates++
  })
  await page.goto('/')
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  await page.getByRole('button', { name: '新建对话', exact: true }).click()
  await expect(page.locator('.chat-launch')).toBeVisible()
  await expect(page.getByRole('heading', { name: '今天想探索什么？', exact: true })).toBeVisible()
  expect(creates).toBe(0)
  expect(new URL(page.url()).searchParams.get('conversation')).toBeNull()
  await page.evaluate(async () => { const { projectStore } = await import('/src/store/projectStore.ts' + ''); await projectStore.getState().selectProject(2) })
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  await page.locator('.wb-center textarea').fill('项目二的独立草稿')
  await expect.poll(() => page.evaluate(async () => { const { chatStore } = await import('/src/store/chatStore.ts' + ''); return chatStore.getState().projectId })).toBe(2)
  await expect(page.locator('.wb-center textarea')).toHaveValue('项目二的独立草稿')
  expect(new URL(page.url()).searchParams.get('project')).toBe('2')
  expect(new URL(page.url()).searchParams.get('conversation')).toBeNull()
  expect(creates).toBe(0)
  expect(await listProject2()).toBe(before)
})

test('工作区首次补哈希不新增浏览器历史，一次返回即离开文件', async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  await page.getByRole('navigation', { name: '工作台视图' }).getByRole('button', { name: '文件', exact: true }).click()
  const before = await page.evaluate(() => history.length)
  await page.getByTestId('tree-file').filter({ hasText: 'store.py' }).click()
  await page.getByRole('button', { name: '在右侧打开', exact: true }).click()
  await expect(page.locator('#workspace-materials .monaco-editor')).toBeVisible()
  await expect.poll(() => { const material = new URL(page.url()).searchParams.get('material'); return material ? Boolean(JSON.parse(material).contentSha) : false }).toBe(true)
  expect(await page.evaluate(() => history.length)).toBe(before + 1)
  await page.goBack()
  await expect.poll(() => { const material = new URL(page.url()).searchParams.get('material'); return material ? JSON.parse(material).mode : null }).toBe('evidence')
})
