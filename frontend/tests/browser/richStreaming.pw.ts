import { expect, test } from '@playwright/test'
import { resolve } from 'node:path'

test.beforeEach(async ({ page, request }) => {
  const conversation = await (await request.post('/api/projects/1/conversations')).json()
  await page.addInitScript(cid => localStorage.setItem('ci.activeConversation.1', cid), conversation.id)
  await page.goto('/')
  await expect(page.locator('.wb-center textarea')).toBeEnabled()
  await expect(page.getByRole('navigation', { name: '项目探索入口' })).toBeVisible()
})

test('流式富内容：闭合即渲染、交互状态保持、历史恢复', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const textarea = page.locator('.wb-center textarea')
  await textarea.fill('__fixture_rich_stream__ 解释 DFS 递归执行过程')
  await textarea.press('Enter')

  await expect(page.locator('.katex')).toBeVisible({ timeout: 10000 })
  // 未闭合的图表围栏先显示占位，此时回答仍在生成。
  await expect(page.locator('.rich-pending')).toBeVisible({ timeout: 10000 })
  await expect(page.locator('.rich-chart')).toBeVisible({ timeout: 10000 })
  await expect(page.getByRole('button', { name: '停止生成', exact: true })).toBeVisible()
  await page.screenshot({ path: resolve('..', '.ci/browser/rich-streaming-chart.png'), animations: 'disabled' })

  await expect(page.locator('.rich-svg')).toBeVisible({ timeout: 10000 })
  const interactive = page.locator('.rich-interactive')
  await expect(interactive).toBeVisible({ timeout: 10000 })
  await expect(interactive).toContainText('第 1 / 2 步')

  // 流还没结束时先操作交互组件，后面继续到达的 delta 不得重建或重置它。
  await interactive.getByRole('button', { name: /访问 B/ }).click()
  await expect(interactive).toContainText('第 2 / 2 步')

  await expect(page.locator('.assistant-answer').last().getByText('流式正文继续到达。', { exact: true })).toBeVisible({ timeout: 15000 })
  await expect(page.getByRole('button', { name: '停止生成', exact: true })).toHaveCount(0, { timeout: 15000 })
  await expect(interactive).toContainText('第 2 / 2 步')
  await expect(interactive.getByRole('button', { name: /访问 B/ })).toHaveClass(/active/)
  const suggestions = page.locator('.rich-suggestions')
  await expect(suggestions).toBeVisible()
  await expect(suggestions.getByRole('button', { name: /比较 BFS 的遍历顺序/ })).toBeEnabled()
  await page.screenshot({ path: resolve('..', '.ci/browser/rich-streaming-done.png'), animations: 'disabled' })

  // 历史消息刷新后完整恢复，图表/SVG/交互块/建议不依赖流式内存状态。
  await page.reload()
  await expect(page.locator('.katex')).toBeVisible()
  await expect(page.locator('.rich-chart')).toBeVisible()
  await expect(page.locator('.rich-svg')).toBeVisible()
  await expect(page.locator('.rich-interactive')).toBeVisible()
  await expect(page.locator('.rich-interactive')).toContainText('第 1 / 2 步')
  await expect(page.locator('.rich-suggestions')).toBeVisible()
  await expect(page.locator('.rich-chart')).toContainText('访问次数')
  expect(errors).toEqual([])
})
