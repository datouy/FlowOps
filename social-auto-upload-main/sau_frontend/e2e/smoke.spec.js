import { test, expect } from '@playwright/test'

const accounts = [
  [11, 3, 'dy11.json', '抖音测试号', 1],
  [12, 1, 'xhs12.json', '小红书测试号', 1],
  [13, 2, 'sph13.json', '视频号测试号', 1],
]

const platformCatalog = [
  { type: 3, key: 'douyin', name: '抖音', supportsTimer: true, supportsImageText: true, titleMaxLength: 30, descMaxLength: 1000, tagsMax: 5 },
  { type: 1, key: 'xiaohongshu', name: '小红书', supportsTimer: false, supportsImageText: true, titleMaxLength: 20, descMaxLength: 1000, tagsMax: 10 },
  { type: 2, key: 'tencent', name: '视频号', supportsTimer: true, supportsImageText: true, titleMaxLength: 40, descMaxLength: 1000, tagsMax: 5 },
]

function createState() {
  return {
    verifyRequest: null,
    submittedCodes: [],
    comments: [{
      id: 1, platform: '抖音', account: '抖音测试号', author: '小明',
      content: '多少钱', source_title: '作品1', comment_id: 'c1', source_id: 's1',
    }],
    replies: [],
    savedPosts: [],
    submittedPosts: [],
  }
}

async function installMockApi(page, state) {
  await page.route('**/*', async (route) => {
    const req = route.request()
    const url = new URL(req.url())
    const method = req.method()
    const rawPath = url.pathname
    if (/\.(js|css|mjs|svg|png|jpg|jpeg|gif|ico|woff2?|ttf|map|html)$/.test(rawPath) || rawPath === '/' || rawPath.startsWith('/assets/')) {
      return route.continue()
    }
    const path = rawPath.replace(/^\/api/, '') || '/'
    let payload = { code: 200, msg: 'ok', data: {} }
    if (path === '/v2/session' || path === '/auth/check' || path === '/v2/auth/status') {
      payload.data = { user: 'local-admin', role: 'admin', scope_mode: 'all', permissions: ['content.edit', 'material.write', 'review.decide', 'publish.execute', 'message.operate', 'account.manage', 'team.manage', 'audit.read'], localMode: true }
    } else if (path === '/v2/auth/config') {
      payload.data = { personalAuthEnabled: false, passwordGateEnabled: false }
    } else if (path === '/getAccounts') {
      payload.data = accounts
    } else if (path === '/v2/accounts') {
      payload.data = {
        accounts: accounts.map(r => ({
          id: r[0],
          platform: { type: r[1], label: r[1] === 3 ? '抖音' : r[1] === 1 ? '小红书' : '视频号' },
          cookie: { name: r[2] },
          name: r[3],
          status: r[4],
        })),
      }
    } else if (path === '/getFiles') {
      payload.data = [{ filename: 'a.png', file_path: 'a.png' }, { filename: 'b.jpg', file_path: 'b.jpg' }, { filename: 'v1.mp4', file_path: 'v1.mp4' }]
    } else if (path === '/v2/platforms') {
      payload.data = { items: platformCatalog }
    } else if (path === '/verify/pending') {
      payload.data = state.verifyRequest
    } else if (path === '/verify/submit') {
      const body = req.postDataJSON()
      state.submittedCodes.push(body)
      state.verifyRequest = null
      payload.data = { request_id: body.request_id }
    } else if (path === '/comments') {
      payload.data = { items: state.comments, capabilities: [] }
    } else if (path === '/comments/capabilities') {
      payload.data = []
    } else if (path === '/comments/status') {
      payload.data = { running: false }
    } else {
      const replyMatch = path.match(/^\/comments\/(\d+)\/reply$/)
      if (replyMatch && method === 'POST') {
        state.replies.push(req.postDataJSON())
        payload = { code: 200, msg: '回复已发送', data: { ok: true, verified: true } }
      } else if (path === '/v2/posts' && method === 'POST') {
        state.savedPosts.push(req.postDataJSON())
        payload.data = { id: 900 + state.savedPosts.length }
      } else if (/^\/v2\/posts\/\d+(\/submit)?$/.test(path)) {
        if (path.endsWith('/submit')) {
          state.submittedPosts.push(req.postDataJSON())
          payload.data = { jobs: [{ platform: 'douyin', jobId: 1 }], reviewRequired: false }
        } else {
          payload.data = { id: 1 }
        }
      } else {
        payload.data = { items: [], total: 0 }
      }
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })
}

test('8 个主路由在真实前端渲染且主工作台就绪，无未捕获异常', async ({ page }) => {
  test.setTimeout(60000)
  const pageErrors = []
  page.on('pageerror', err => pageErrors.push(String(err)))
  await installMockApi(page, createState())
  await page.goto('/#/today')
  await expect(page.locator('.main-layout')).toBeVisible({ timeout: 10000 })
  const routes = ['/#/today', '/#/content', '/#/inbox', '/#/console', '/#/insights', '/#/material-hub', '/#/settings', '/#/content?view=compose']
  for (const hash of routes) {
    await page.goto(hash, { waitUntil: 'domcontentloaded' })
    await expect(page.locator('.main-layout')).toBeVisible({ timeout: 8000 })
    await expect(page.locator('.el-dialog:visible').filter({ hasText: '工作台暂时无法连接' })).toHaveCount(0)
  }
  // 模拟真实用户点击左侧菜单：缓存页面不得争抢路由导致卡死
  await page.goto('/#/today', { waitUntil: 'domcontentloaded' })
  await page.locator('.el-menu-item').filter({ hasText: '内容' }).first().click()
  await expect(page).toHaveURL(/#\/content/)
  await page.locator('.el-menu-item').filter({ hasText: '收件箱' }).first().click()
  await expect(page).toHaveURL(/#\/inbox/)
  await page.locator('.el-menu-item').filter({ hasText: '设置' }).last().click()
  await expect(page).toHaveURL(/#\/settings/)
  expect(pageErrors).toEqual([])
})

test('全局短信验证码弹窗在任意页面可输入并提交', async ({ page }) => {
  const state = createState()
  state.verifyRequest = { id: 'req-e2e-1', status: 'pending', platform: '抖音', account_name: '抖音测试号', title: '测试发布', message: '平台要求短信验证' }
  await installMockApi(page, state)
  await page.goto('/#/today')
  const dialog = page.locator('.global-verify-dialog')
  await expect(dialog).toBeVisible({ timeout: 10000 })
  await expect(dialog).toContainText('抖音测试号')
  await dialog.getByLabel('平台短信验证码').fill('482910')
  await dialog.getByTestId('verify-submit').click()
  await expect.poll(() => state.submittedCodes.length).toBe(1)
  expect(state.submittedCodes[0]).toEqual({ request_id: 'req-e2e-1', code: '482910' })
})

test('内容编辑器校验图文混视频组合并传递平台 contentType', async ({ page }) => {
  test.setTimeout(45000)
  const state = createState()
  await installMockApi(page, state)
  await page.goto('/#/content?view=compose')
  await expect(page.getByLabel('标题')).toBeVisible({ timeout: 10000 })
  await page.getByLabel('标题').fill('秋日桂林游')

  await page.locator('.material-select').click()
  await page.locator('.el-select-dropdown__item').filter({ hasText: 'a.png' }).click()
  await page.locator('.el-select-dropdown__item').filter({ hasText: 'v1.mp4' }).click()
  await page.keyboard.press('Escape')

  await page.locator('label.account-option').filter({ hasText: '抖音测试号' }).click()
  await page.locator('label.account-option').filter({ hasText: '小红书测试号' }).click()

  await page.getByRole('button', { name: /加入发布队列|提交审核|安排发布/ }).click()
  await page.waitForTimeout(600)
  expect(state.submittedPosts).toEqual([])

  await page.locator('.el-radio-button').filter({ hasText: '图文' }).locator('.el-radio-button__inner').click()
  await page.getByRole('button', { name: /加入发布队列|提交审核|安排发布/ }).click()
  await page.waitForTimeout(600)
  // 切到图文后仍包含 v1.mp4，同样必须被业务规则拦截
  expect(state.submittedPosts).toEqual([])

  await page.getByRole('button', { name: '移除素材' }).last().click()
  await page.getByRole('button', { name: /加入发布队列|提交审核|安排发布/ }).click()
  await expect.poll(() => state.submittedPosts.length, { timeout: 10000 }).toBe(1)
  const variants = state.submittedPosts[0].variants
  expect(variants.douyin.contentType).toBe('image-text')
  expect(variants.xiaohongshu.contentType).toBe('image-text')
})

test('评论回复流程：弹窗填写回复并通过接口提交', async ({ page }) => {
  const state = createState()
  await installMockApi(page, state)
  await page.goto('/#/inbox?view=comments')
  await page.getByRole('button', { name: '回复', exact: true }).first().click()
  const dialog = page.locator('.el-dialog').filter({ hasText: '回复评论' })
  await expect(dialog).toBeVisible()
  await dialog.getByPlaceholder('输入回复内容，将直接发送到平台评论区').fill('您好，价格是三千元')
  await dialog.getByRole('button', { name: '发送回复' }).click()
  await expect.poll(() => state.replies.length).toBe(1)
  expect(state.replies[0].text).toBe('您好，价格是三千元')
})
