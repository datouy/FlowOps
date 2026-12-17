<template>
  <div class="official-console">
    <header class="console-bar">
      <div class="console-title">
        <h1>官方私信窗口</h1>
        <span>在云策内查看并操作抖音创作者中心私信，每个账号使用独立的登录会话。</span>
      </div>
      <div class="console-actions">
        <el-select
          v-model="accountId"
          placeholder="选择抖音账号"
          size="small"
          class="account-select"
          :disabled="Boolean(sessionId)"
        >
          <el-option
            v-for="account in douyinAccounts"
            :key="account.id"
            :label="`${account.name}（${account.status}）`"
            :value="account.id"
          />
        </el-select>
        <el-button
          v-if="!sessionId"
          type="primary"
          size="small"
          :loading="opening"
          :disabled="!accountId"
          @click="openSession"
        >打开窗口</el-button>
        <template v-else>
          <el-button size="small" :loading="reloading" @click="reloadPage">刷新页面</el-button>
          <el-button size="small" type="danger" plain @click="closeSession">关闭窗口</el-button>
        </template>
      </div>
    </header>

    <div class="console-status">
      <span class="dot" :class="statusTone" />
      <span>{{ statusText }}</span>
      <span v-if="sessionId" class="mono">帧 #{{ frameVersion }}</span>
      <span v-if="lastError" class="error">{{ lastError }}</span>
    </div>

    <div ref="stageRef" class="console-stage">
      <img
        v-if="frameSrc"
        :src="frameSrc"
        class="console-frame"
        alt="官方私信窗口画面"
        @click="onClick"
        @wheel.prevent="onWheel"
        @load="onFrameLoad"
      />
      <div v-else class="console-empty">
        <p>选择账号后点「打开窗口」</p>
        <p class="hint">首次打开通常需要 1～2 分钟，请保持页面打开，画面会自动载入。</p>
      </div>
    </div>

    <footer class="console-input">
      <el-input
        v-model="text"
        size="small"
        placeholder="输入文字后按回车，内容会填入当前页面"
        :disabled="!sessionId"
        @keyup.enter="sendText"
      />
      <el-button size="small" :disabled="!sessionId" @click="sendText">填入</el-button>
      <el-button size="small" :disabled="!sessionId" @click="pressKey('Enter')">回车</el-button>
      <el-button size="small" :disabled="!sessionId" @click="pressKey('Backspace')">退格</el-button>
      <el-button size="small" :disabled="!sessionId" @click="pressKey('Escape')">Esc</el-button>
    </footer>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, onDeactivated, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { API_BASE, authHeaders } from '@/config'
import { http } from '@/utils/request'
import { useAccountStore } from '@/stores/account'

const accountStore = useAccountStore()
const accountId = ref(null)
const sessionId = ref('')
const frameVersion = ref(0)
const viewport = ref({ width: 1280, height: 860 })
const status = ref('idle')
const message = ref('')
const lastError = ref('')
const opening = ref(false)
const reloading = ref(false)
const text = ref('')
const stageRef = ref(null)
const frameSrc = ref('')
let timer = null
let pollGeneration = 0
let forceNextFrame = false
let frameController = null
let statusController = null
let frameObjectUrl = ''
let lastFrameVersion = -1
const CONSOLE_POLL_INTERVAL_MS = 700
const CONSOLE_REQUEST_TIMEOUT_MS = 8000

const douyinAccounts = computed(() =>
  accountStore.accounts.filter(account => Number(account.type) === 3)
)

const statusText = computed(() => {
  if (!sessionId.value) return '未打开'
  if (status.value === 'starting') return '正在打开页面…'
  if (status.value === 'failed') return message.value || '打开失败'
  return message.value || '页面已打开'
})

const statusTone = computed(() => {
  if (!sessionId.value) return 'is-idle'
  if (status.value === 'failed') return 'is-error'
  if (status.value === 'starting') return 'is-pending'
  return 'is-ready'
})

async function loadAccounts() {
  try {
    await accountStore.loadAccounts()
  } catch (error) {
    console.warn('加载账号失败:', error)
  }
}

async function openSession() {
  if (!accountId.value || opening.value) return
  opening.value = true
  lastError.value = ''
  try {
    const response = await http.post('/api/v2/console/open', { accountId: accountId.value })
    const data = response?.data || {}
    sessionId.value = data.id || ''
    viewport.value = data.viewport || viewport.value
    if (data.accountId) accountId.value = data.accountId
    frameVersion.value = -1
    lastFrameVersion = -1
    startPolling({ forceFrame: true })
    ElMessage.success('窗口正在打开，首次载入可能需要 1～2 分钟')
  } catch (error) {
    lastError.value = error?.message || '打开失败'
  } finally {
    opening.value = false
  }
}

function startPolling({ forceFrame = false, delay = 0 } = {}) {
  stopPolling()
  if (!sessionId.value || document.hidden) return
  forceNextFrame = forceFrame
  const generation = pollGeneration
  const poll = async () => {
    timer = null
    if (generation !== pollGeneration || !sessionId.value || document.hidden) return
    const version = await refreshStatus(generation)
    if (generation !== pollGeneration || !sessionId.value || document.hidden) return
    const shouldReadFrame = forceNextFrame || (Number.isFinite(version) && version !== lastFrameVersion)
    forceNextFrame = false
    if (shouldReadFrame) {
      const loaded = await refreshFrame(generation, version)
      if (loaded && Number.isFinite(version)) lastFrameVersion = version
    }
    if (generation === pollGeneration && sessionId.value && !document.hidden) {
      timer = window.setTimeout(poll, CONSOLE_POLL_INTERVAL_MS)
    }
  }
  timer = window.setTimeout(poll, Math.max(0, delay))
}

function stopPolling() {
  pollGeneration += 1
  if (timer !== null) {
    window.clearTimeout(timer)
    timer = null
  }
  frameController?.abort()
  statusController?.abort()
  frameController = null
  statusController = null
}

async function refreshFrame(generation = pollGeneration, version = null) {
  const activeSessionId = sessionId.value
  if (!activeSessionId || generation !== pollGeneration || document.hidden) return false
  const controller = new AbortController()
  frameController = controller
  const timeout = window.setTimeout(() => controller.abort(), CONSOLE_REQUEST_TIMEOUT_MS)
  try {
    const response = await fetch(
      `${API_BASE}/api/v2/console/frame?id=${encodeURIComponent(activeSessionId)}&t=${Date.now()}`,
      { headers: authHeaders(), cache: 'no-store', signal: controller.signal }
    )
    if (response.status !== 200) return false
    const blob = await response.blob()
    if (!blob.size) return false
    const nextUrl = URL.createObjectURL(blob)
    if (
      controller.signal.aborted
      || generation !== pollGeneration
      || document.hidden
      || sessionId.value !== activeSessionId
    ) {
      URL.revokeObjectURL(nextUrl)
      return false
    }
    if (frameObjectUrl) URL.revokeObjectURL(frameObjectUrl)
    frameObjectUrl = nextUrl
    frameSrc.value = nextUrl
    if (Number.isFinite(version)) frameVersion.value = version
    return true
  } catch (error) {
    if (!controller.signal.aborted) console.warn('读取官方窗口画面失败:', error)
    return false
  } finally {
    window.clearTimeout(timeout)
    if (frameController === controller) frameController = null
  }
}

function clearFrame() {
  frameSrc.value = ''
  if (frameObjectUrl) URL.revokeObjectURL(frameObjectUrl)
  frameObjectUrl = ''
}

async function refreshStatus(generation = pollGeneration) {
  const activeSessionId = sessionId.value
  if (!activeSessionId || generation !== pollGeneration) return null
  const controller = new AbortController()
  statusController = controller
  const timeout = window.setTimeout(() => controller.abort(), CONSOLE_REQUEST_TIMEOUT_MS)
  try {
    const response = await http.get(
      '/api/v2/console/status',
      { id: activeSessionId },
      { silent: true, signal: controller.signal, timeout: CONSOLE_REQUEST_TIMEOUT_MS }
    )
    if (controller.signal.aborted || generation !== pollGeneration || sessionId.value !== activeSessionId) {
      return null
    }
    const data = response?.data || {}
    status.value = data.status || status.value
    message.value = data.message || ''
    if (data.viewport) viewport.value = data.viewport
    const version = Number(data.version)
    if (data.status === 'failed') {
      lastError.value = data.message || '内嵌窗口异常'
    }
    return Number.isFinite(version) ? version : null
  } catch (error) {
    if (controller.signal.aborted || generation !== pollGeneration) return null
    // 会话被回收时后端返回 404：给出明确提示并复位
    stopPolling()
    sessionId.value = ''
    status.value = 'idle'
    lastError.value = '窗口已关闭（可能空闲超时）'
    return null
  } finally {
    window.clearTimeout(timeout)
    if (statusController === controller) statusController = null
  }
}

async function sendInput(kind, payload = {}) {
  if (!sessionId.value) return
  try {
    await http.post('/api/v2/console/input', { id: sessionId.value, kind, payload }, { silent: true })
    if (sessionId.value && !document.hidden) startPolling({ forceFrame: true, delay: 120 })
  } catch (error) {
    lastError.value = error?.message || '操作失败'
  }
}

function imagePoint(event) {
  const img = event.currentTarget
  const rect = img.getBoundingClientRect()
  const natural = img.naturalWidth || viewport.value.width
  const naturalHeight = img.naturalHeight || viewport.value.height
  const x = ((event.clientX - rect.left) / rect.width) * natural
  const y = ((event.clientY - rect.top) / rect.height) * naturalHeight
  return { x: Math.round(x), y: Math.round(y) }
}

function onClick(event) {
  const point = imagePoint(event)
  sendInput('click', point)
}

let wheelAt = 0
function onWheel(event) {
  const now = Date.now()
  if (now - wheelAt < 120) return
  wheelAt = now
  sendInput('scroll', { deltaY: event.deltaY })
}

function sendText() {
  const value = String(text.value || '')
  if (!value) return
  sendInput('text', { text: value })
  text.value = ''
}

function pressKey(key) {
  sendInput('key', { key })
}

async function reloadPage() {
  reloading.value = true
  try {
    await sendInput('reload')
    ElMessage.success('已通知页面刷新')
  } finally {
    reloading.value = false
  }
}

function onFrameLoad() {
  // 画面尺寸拿到后用真实像素做坐标换算
  const img = stageRef.value?.querySelector('img')
  if (img?.naturalWidth && Math.abs(img.naturalWidth - viewport.value.width) > 2) {
    viewport.value = { width: img.naturalWidth, height: img.naturalHeight }
  }
}

async function closeSession() {
  const id = sessionId.value
  stopPolling()
  clearFrame()
  sessionId.value = ''
  status.value = 'idle'
  message.value = ''
  if (id) {
    try {
      await http.post('/api/v2/console/close', { id }, { silent: true })
    } catch (error) {
      console.warn('关闭内嵌窗口失败:', error)
    }
  }
}

function handleVisibilityChange() {
  // 标签页不可见后没有必要继续解码远端截图；同时释放后端的浏览器与账号租约。
  if (document.hidden) void closeSession()
}

onMounted(async () => {
  document.addEventListener('visibilitychange', handleVisibilityChange)
  await loadAccounts()
  if (!accountId.value && douyinAccounts.value.length) {
    accountId.value = douyinAccounts.value[0].id
  }
})

// 顶层路由被 KeepAlive 缓存，onBeforeUnmount 不会在切走时触发。
onDeactivated(() => void closeSession())

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  void closeSession()
})
</script>

<style lang="scss" scoped>
.official-console {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
  gap: 10px;
}

.console-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.console-title {
  display: flex;
  flex-direction: column;
  gap: 2px;

  h1 {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
    line-height: 1.35;
    color: var(--el-text-color-primary);
  }

  span {
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
}

.console-actions {
  display: flex;
  align-items: center;
  gap: 8px;

  .account-select {
    width: 220px;
  }
}

.console-status {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);

  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #c0c4cc;

    &.is-ready { background: #2f9e44; }
    &.is-pending { background: #d98324; }
    &.is-error { background: #d64545; }
  }

  .error {
    color: #d64545;
  }
}

.console-stage {
  flex: 1;
  min-height: 320px;
  border: 1px solid var(--el-border-color-light);
  border-radius: 10px;
  background: #f5f6f8;
  overflow: auto;
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 8px;
}

.console-frame {
  width: 100%;
  max-width: 1280px;
  cursor: crosshair;
  border-radius: 6px;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.08);
  background: #fff;
}

.console-empty {
  margin: auto;
  text-align: center;
  color: var(--el-text-color-secondary);
  font-size: 13px;

  .hint {
    margin-top: 6px;
    font-size: 12px;
    color: var(--el-text-color-placeholder);
  }
}

.console-input {
  display: flex;
  align-items: center;
  gap: 8px;
}

@media (max-width: 720px) {
  .console-actions {
    width: 100%;
    flex-wrap: wrap;

    .account-select {
      width: 100%;
    }
  }

  .console-input {
    flex-wrap: wrap;

    :deep(.el-input) {
      flex: 1 1 100%;
    }
  }

  .console-status {
    flex-wrap: wrap;
  }
}
</style>
