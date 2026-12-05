<template>
  <section class="official-panel">
    <header class="official-heading">
      <div>
        <span class="eyebrow">官方开放平台</span>
        <h2>抖音官方 API</h2>
        <p>官方 CLI 运行在项目后端，由服务器保存应用密钥和授权 token；网页端不会拿到 client_secret 或 access_token。</p>
      </div>
      <el-tag :type="status.available ? 'success' : 'info'" effect="plain">
        {{ status.available ? `CLI ${status.cliVersion || ''}` : 'CLI 未连接' }}
      </el-tag>
    </header>

    <div class="status-grid">
      <div class="status-item">
        <span>应用配置</span>
        <strong>{{ status.clientKeyPreview || '未配置' }}</strong>
        <small>{{ status.hasClientSecret ? 'client_secret 已保存在服务端' : '尚未保存 client_secret' }}</small>
      </div>
      <div class="status-item">
        <span>用户授权</span>
        <strong>{{ status.authorized ? '已授权' : '未授权' }}</strong>
        <small>{{ status.openId ? `open_id ${shortId(status.openId)}` : '完成 OAuth 后可用于官方接口' }}</small>
      </div>
      <div class="status-item">
        <span>OpenAPI 连通</span>
        <strong>{{ status.connected ? '可访问' : '待检查' }}</strong>
        <small>{{ status.error || (status.connected ? '官方用户信息读取正常' : '授权后可发起真实连通检查') }}</small>
      </div>
    </div>

    <el-alert
      v-if="!status.available"
      type="info"
      :closable="false"
      show-icon
      title="抖音官方 CLI 服务尚未启动"
      :description="status.message || '请使用项目 Docker 编排启动 douyin-cli 服务，或在环境中配置 DOUYIN_CLI_BASE_URL。'"
    />

    <el-alert v-if="error" type="error" :closable="false" :title="error" show-icon />

    <div class="two-column">
      <el-card shadow="never" class="work-card">
        <template #header>
          <div class="card-heading">
            <div>
              <strong>1. 配置开放平台应用</strong>
              <span>信息来自抖音开放平台的网站应用。</span>
            </div>
            <el-button link :loading="loading.status" @click="loadStatus(true)">检查连通</el-button>
          </div>
        </template>
        <el-form label-position="top" class="official-form">
          <el-form-item label="Client Key">
            <el-input v-model="configureForm.clientKey" :placeholder="status.clientKeyPreview || '填写开放平台 client_key'" autocomplete="off" />
          </el-form-item>
          <el-form-item label="Client Secret">
            <el-input
              v-model="configureForm.clientSecret"
              type="password"
              show-password
              autocomplete="new-password"
              :placeholder="status.hasClientSecret ? '已保存，留空保持不变' : '首次配置必填'"
            />
          </el-form-item>
          <el-form-item label="回调地址">
            <el-input v-model="configureForm.redirectUri" placeholder="https://你的域名/oauth/callback" />
          </el-form-item>
          <el-form-item label="授权范围">
            <el-select v-model="configureForm.scopes" multiple allow-create filterable default-first-option placeholder="选择或输入 scope">
              <el-option label="user_info" value="user_info" />
              <el-option label="item.comment" value="item.comment" />
              <el-option label="enterprise.im" value="enterprise.im" />
            </el-select>
          </el-form-item>
          <el-button type="primary" :loading="loading.configure" @click="saveConfiguration">保存并生成授权链接</el-button>
        </el-form>

        <div v-if="authUrl" class="auth-link">
          <div class="card-heading">
            <div>
              <strong>2. 完成抖音 OAuth 授权</strong>
              <span>在浏览器打开链接，授权后把回调里的 code 填到下面。</span>
            </div>
            <div class="inline-actions">
              <el-button size="small" @click="copyAuthUrl">复制链接</el-button>
              <el-button size="small" type="primary" tag="a" :href="authUrl" target="_blank" rel="noopener">打开授权页</el-button>
            </div>
          </div>
          <el-input :model-value="authUrl" readonly type="textarea" :rows="2" />
          <div class="code-row">
            <el-input v-model="authCode" placeholder="粘贴回调中的 code" @keyup.enter="completeAuthorization" />
            <el-button type="primary" :loading="loading.exchange" :disabled="!authCode.trim()" @click="completeAuthorization">完成授权</el-button>
          </div>
        </div>
      </el-card>

      <el-card shadow="never" class="work-card">
        <template #header>
          <div class="card-heading">
            <div>
              <strong>授权维护</strong>
              <span>刷新 token、检查授权身份，或清除本项目的官方授权。</span>
            </div>
          </div>
        </template>
        <div class="scope-list">
          <el-tag v-for="scope in status.scopes" :key="scope" effect="plain">{{ scope }}</el-tag>
          <span v-if="!status.scopes?.length" class="muted">尚未配置 scope</span>
        </div>
        <dl class="maintenance-list">
          <div><dt>open_id</dt><dd>{{ status.openId || '未授权' }}</dd></div>
          <div><dt>回调地址</dt><dd>{{ status.redirectUri || '未配置' }}</dd></div>
          <div><dt>token 有效期</dt><dd>{{ status.expiresIn ? `${status.expiresIn} 秒` : '以官方返回为准' }}</dd></div>
        </dl>
        <div class="action-row">
          <el-button :disabled="!status.authorized" :loading="loading.refresh" @click="refreshAuthorization">刷新 token</el-button>
          <el-button type="danger" plain :disabled="!status.authorized" :loading="loading.logout" @click="logoutAuthorization">清除授权</el-button>
        </div>
        <div v-if="probeUserinfo" class="result-card">
          <strong>官方用户信息</strong>
          <pre>{{ pretty(probeUserinfo) }}</pre>
        </div>
      </el-card>
    </div>

    <el-card shadow="never" class="work-card capability-card">
      <template #header>
        <div class="card-heading">
          <div>
            <strong>官方 API 操作</strong>
            <span>这些调用直接使用官方 OpenAPI；发布仍走现有创作者后台流程。</span>
          </div>
        </div>
      </template>
      <el-tabs v-model="activeOperation">
        <el-tab-pane label="用户信息" name="userinfo">
          <p class="muted">读取当前 OAuth 用户资料。</p>
          <el-button type="primary" :disabled="!status.authorized" :loading="loading.userinfo" @click="loadUserinfo">读取官方用户信息</el-button>
        </el-tab-pane>

        <el-tab-pane label="评论" name="comments">
          <div class="operation-grid">
            <el-form label-position="top">
              <el-form-item label="作品 item_id"><el-input v-model="commentForm.itemId" /></el-form-item>
              <div class="two-fields">
                <el-form-item label="cursor"><el-input-number v-model="commentForm.cursor" :min="0" controls-position="right" /></el-form-item>
                <el-form-item label="数量"><el-input-number v-model="commentForm.count" :min="1" :max="50" controls-position="right" /></el-form-item>
              </div>
              <el-button :disabled="!status.authorized || !commentForm.itemId.trim()" :loading="loading.comments" @click="listComments">读取评论</el-button>
            </el-form>
            <el-form label-position="top">
              <el-form-item label="作品 item_id"><el-input v-model="replyForm.itemId" /></el-form-item>
              <el-form-item label="评论 ID（可选）"><el-input v-model="replyForm.commentId" /></el-form-item>
              <el-form-item label="回复内容"><el-input v-model="replyForm.content" type="textarea" :rows="3" maxlength="2000" /></el-form-item>
              <el-button type="primary" plain :disabled="!status.authorized || !canReply" :loading="loading.reply" @click="replyComment">发送官方回复</el-button>
            </el-form>
          </div>
        </el-tab-pane>

        <el-tab-pane label="企业私信" name="im">
          <el-form label-position="top" class="narrow-form">
            <div class="two-fields">
              <el-form-item label="接收方 to_user_id"><el-input v-model="messageForm.toUserId" /></el-form-item>
              <el-form-item label="消息类型">
                <el-select v-model="messageForm.messageType">
                  <el-option label="文本" value="text" />
                  <el-option label="图片" value="image" />
                  <el-option label="视频" value="video" />
                  <el-option label="卡片" value="card" />
                </el-select>
              </el-form-item>
            </div>
            <el-form-item v-if="messageForm.messageType === 'text'" label="文本内容"><el-input v-model="messageForm.text" type="textarea" :rows="3" maxlength="2000" /></el-form-item>
            <el-form-item v-if="messageForm.messageType === 'image'" label="图片 media_id"><el-input v-model="messageForm.mediaId" /></el-form-item>
            <el-form-item v-if="messageForm.messageType === 'video'" label="视频 item_id"><el-input v-model="messageForm.itemId" /></el-form-item>
            <el-form-item v-if="messageForm.messageType === 'card'" label="卡片 card_id"><el-input v-model="messageForm.cardId" /></el-form-item>
            <el-form-item label="调用方消息 ID（可选）"><el-input v-model="messageForm.clientMessageId" /></el-form-item>
            <el-button type="primary" plain :disabled="!status.authorized || !canSendMessage" :loading="loading.message" @click="sendMessage">发送官方私信</el-button>
          </el-form>
        </el-tab-pane>

        <el-tab-pane label="通用请求" name="request">
          <p class="muted">只允许请求 open.douyin.com 的站内路径；鉴权头由服务端自动附加。</p>
          <el-form label-position="top" class="request-form">
            <div class="request-line">
              <el-select v-model="requestForm.method" class="method-select">
                <el-option v-for="method in methods" :key="method" :label="method" :value="method" />
              </el-select>
              <el-input v-model="requestForm.path" placeholder="/oauth/userinfo/" />
            </div>
            <div class="two-fields">
              <el-form-item label="查询参数 JSON"><el-input v-model="requestForm.params" type="textarea" :rows="4" placeholder='{"open_id":"..."}' /></el-form-item>
              <el-form-item label="请求体 JSON"><el-input v-model="requestForm.json" type="textarea" :rows="4" placeholder='{"key":"value"}' /></el-form-item>
            </div>
            <el-button type="primary" :disabled="!status.authorized || !requestForm.path.trim()" :loading="loading.request" @click="sendGenericRequest">调用官方 API</el-button>
          </el-form>
        </el-tab-pane>
      </el-tabs>

      <div v-if="operationResult !== null" class="result-card">
        <div class="card-heading">
          <strong>最近一次结果</strong>
          <el-button link @click="operationResult = null">清空</el-button>
        </div>
        <pre>{{ pretty(operationResult) }}</pre>
      </div>
    </el-card>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { douyinOfficialApi } from '@/api/douyinOfficial'

const status = reactive({
  available: false,
  cliVersion: '',
  authorized: false,
  connected: false,
  openId: '',
  scopes: [],
  clientKeyPreview: '',
  hasClientSecret: false,
  redirectUri: '',
  expiresIn: 0,
  error: '',
  message: ''
})
const loading = reactive({
  status: false,
  configure: false,
  exchange: false,
  refresh: false,
  logout: false,
  userinfo: false,
  comments: false,
  reply: false,
  message: false,
  request: false
})
const error = ref('')
const authUrl = ref('')
const authCode = ref('')
const probeUserinfo = ref(null)
const operationResult = ref(null)
const activeOperation = ref('userinfo')
const methods = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']

const configureForm = reactive({
  clientKey: '',
  clientSecret: '',
  redirectUri: '',
  scopes: ['user_info']
})
const commentForm = reactive({ itemId: '', cursor: 0, count: 20 })
const replyForm = reactive({ itemId: '', commentId: '', content: '' })
const messageForm = reactive({
  toUserId: '',
  messageType: 'text',
  text: '',
  mediaId: '',
  itemId: '',
  cardId: '',
  clientMessageId: ''
})
const requestForm = reactive({ method: 'GET', path: '/oauth/userinfo/', params: '', json: '' })

const canReply = computed(() => Boolean(replyForm.itemId.trim() && replyForm.content.trim()))
const canSendMessage = computed(() => {
  if (!messageForm.toUserId.trim()) return false
  if (messageForm.messageType === 'text') return Boolean(messageForm.text.trim())
  if (messageForm.messageType === 'image') return Boolean(messageForm.mediaId.trim())
  if (messageForm.messageType === 'video') return Boolean(messageForm.itemId.trim())
  return Boolean(messageForm.cardId.trim())
})

function pretty(value) {
  return JSON.stringify(value, null, 2)
}

function shortId(value) {
  const text = String(value || '')
  return text.length > 14 ? `${text.slice(0, 6)}…${text.slice(-4)}` : text
}

function applyStatus(data = {}) {
  Object.assign(status, {
    available: false,
    authorized: false,
    connected: false,
    openId: '',
    scopes: [],
    clientKeyPreview: '',
    hasClientSecret: false,
    redirectUri: '',
    expiresIn: 0,
    error: '',
    message: '',
    ...data
  })
  if (data.redirectUri && !configureForm.redirectUri) configureForm.redirectUri = data.redirectUri
  if (data.scopes?.length) configureForm.scopes = [...data.scopes]
}

async function runAction(key, action, successMessage = '') {
  error.value = ''
  loading[key] = true
  try {
    const response = await action()
    if (successMessage) ElMessage.success(successMessage)
    return response?.data
  } catch (exc) {
    error.value = exc?.response?.data?.msg || exc?.message || '操作失败'
    return null
  } finally {
    loading[key] = false
  }
}

async function loadStatus(withProbe = false) {
  const data = await runAction('status', () => douyinOfficialApi.getStatus(withProbe))
  if (!data) return
  applyStatus(data)
  if (withProbe) {
    probeUserinfo.value = data.userinfo || null
    if (data.available) ElMessage.success(data.connected ? '官方 OpenAPI 可访问' : '已读取授权状态')
  }
}

async function saveConfiguration() {
  const data = await runAction('configure', () => douyinOfficialApi.configure({
    clientKey: configureForm.clientKey.trim() || undefined,
    clientSecret: configureForm.clientSecret.trim() || undefined,
    redirectUri: configureForm.redirectUri.trim(),
    scopes: configureForm.scopes
  }), '配置已保存')
  if (!data) return
  applyStatus(data)
  authUrl.value = data.authorizationUrl || ''
  configureForm.clientSecret = ''
}

async function completeAuthorization() {
  if (!authCode.value.trim()) return
  const data = await runAction('exchange', () => douyinOfficialApi.exchangeCode(authCode.value.trim()), '抖音官方授权已完成')
  if (!data) return
  applyStatus(data)
  authCode.value = ''
  await loadStatus(true)
}

async function refreshAuthorization() {
  const data = await runAction('refresh', () => douyinOfficialApi.refresh(), '官方 token 已刷新')
  if (data) applyStatus(data)
}

async function logoutAuthorization() {
  try {
    await ElMessageBox.confirm('清除后将无法调用官方 OpenAPI，需要重新 OAuth 授权。', '清除抖音官方授权', { type: 'warning' })
  } catch {
    return
  }
  const data = await runAction('logout', () => douyinOfficialApi.logout(), '官方授权已清除')
  if (data) {
    applyStatus(data)
    probeUserinfo.value = null
    operationResult.value = null
  }
}

async function loadUserinfo() {
  const data = await runAction('userinfo', () => douyinOfficialApi.getUserinfo())
  if (data !== null) {
    probeUserinfo.value = data
    operationResult.value = data
  }
}

async function listComments() {
  const data = await runAction('comments', () => douyinOfficialApi.listComments({
    itemId: commentForm.itemId.trim(),
    cursor: commentForm.cursor,
    count: commentForm.count
  }))
  if (data !== null) operationResult.value = data
}

async function replyComment() {
  const data = await runAction('reply', () => douyinOfficialApi.replyComment({
    itemId: replyForm.itemId.trim(),
    commentId: replyForm.commentId.trim() || undefined,
    content: replyForm.content.trim()
  }), '官方评论回复已提交')
  if (data !== null) operationResult.value = data
}

async function sendMessage() {
  const payload = {
    toUserId: messageForm.toUserId.trim(),
    messageType: messageForm.messageType,
    text: messageForm.text.trim() || undefined,
    mediaId: messageForm.mediaId.trim() || undefined,
    itemId: messageForm.itemId.trim() || undefined,
    cardId: messageForm.cardId.trim() || undefined,
    clientMessageId: messageForm.clientMessageId.trim() || undefined
  }
  const data = await runAction('message', () => douyinOfficialApi.sendMessage(payload), '官方私信已提交')
  if (data !== null) operationResult.value = data
}

function parseJsonInput(value, label) {
  const text = String(value || '').trim()
  if (!text) return undefined
  try {
    return JSON.parse(text)
  } catch {
    throw new Error(`${label}不是合法 JSON`)
  }
}

async function sendGenericRequest() {
  let params
  let json
  try {
    params = parseJsonInput(requestForm.params, '查询参数')
    json = parseJsonInput(requestForm.json, '请求体')
  } catch (exc) {
    error.value = exc.message
    return
  }
  const data = await runAction('request', () => douyinOfficialApi.request({
    method: requestForm.method,
    path: requestForm.path.trim(),
    params,
    json
  }))
  if (data !== null) operationResult.value = data
}

async function copyAuthUrl() {
  try {
    await navigator.clipboard.writeText(authUrl.value)
    ElMessage.success('授权链接已复制')
  } catch {
    ElMessage.warning('浏览器不允许自动复制，请手动选择链接')
  }
}

onMounted(() => loadStatus(false))
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;
.official-panel { display: grid; gap: 16px; max-width: 1180px; }
.official-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 24px; padding: 24px; border: 1px solid $border-lighter; border-radius: 14px; background: $paper; }
.official-heading h2 { margin-top: 4px; color: $text-primary; font-size: 22px; font-weight: 500; }
.official-heading p { max-width: 760px; margin-top: 8px; color: $text-secondary; font-size: 13px; line-height: 1.7; }
.eyebrow { color: $primary-color; font-size: 11px; letter-spacing: .08em; }
.status-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.status-item { display: grid; gap: 5px; padding: 16px 18px; border: 1px solid $border-lighter; border-radius: 12px; background: $bg-color-raised; }
.status-item span, .status-item small { color: $text-secondary; font-size: 12px; }
.status-item strong { color: $text-primary; font-size: 15px; font-weight: 500; }
.two-column { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(320px, .85fr); gap: 16px; align-items: start; }
.work-card { border-color: $border-lighter; background: $paper; }
.capability-card { margin-bottom: 24px; }
.card-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.card-heading > div:first-child { display: grid; gap: 4px; }
.card-heading strong { color: $text-primary; font-size: 14px; font-weight: 500; }
.card-heading span { color: $text-secondary; font-size: 12px; line-height: 1.5; }
.official-form { margin-top: 8px; }
.auth-link { margin-top: 22px; padding-top: 20px; border-top: 1px solid $border-lighter; }
.auth-link > .el-input { margin-top: 14px; }
.inline-actions, .action-row, .code-row { display: flex; align-items: center; gap: 8px; }
.code-row { margin-top: 10px; }
.code-row .el-input { flex: 1; }
.scope-list { display: flex; flex-wrap: wrap; gap: 6px; min-height: 28px; }
.maintenance-list { margin-top: 16px; border-top: 1px solid $border-lighter; }
.maintenance-list div { display: grid; grid-template-columns: 92px minmax(0, 1fr); gap: 12px; padding: 10px 0; border-bottom: 1px solid $border-lighter; }
.maintenance-list dt { color: $text-placeholder; font-size: 12px; }
.maintenance-list dd { overflow-wrap: anywhere; color: $text-regular; font-size: 12px; }
.action-row { margin-top: 16px; }
.operation-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 28px; }
.two-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.narrow-form, .request-form { max-width: 760px; }
.request-line { display: grid; grid-template-columns: 120px minmax(0, 1fr); gap: 10px; margin-bottom: 14px; }
.method-select { width: 100%; }
.result-card { margin-top: 18px; padding: 14px; border: 1px solid $border-lighter; border-radius: 10px; background: $bg-color-raised; }
.result-card pre { max-height: 420px; margin-top: 10px; overflow: auto; color: $text-regular; font: 12px/1.55 ui-monospace, SFMono-Regular, Consolas, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }
.muted { color: $text-secondary; font-size: 12px; line-height: 1.6; }
@media (max-width: 980px) {
  .status-grid, .two-column, .operation-grid { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .official-heading, .card-heading { flex-direction: column; }
  .two-fields, .request-line { grid-template-columns: 1fr; }
  .action-row, .code-row { align-items: stretch; flex-direction: column; }
}
</style>
