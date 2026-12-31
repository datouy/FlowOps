+<template>
  <el-dialog
    v-model="visible"
    title="平台短信验证码"
    width="min(440px, calc(100vw - 32px))"
    :close-on-click-modal="false"
    append-to-body
    class="global-verify-dialog"
    @opened="focusInput"
    @update:model-value="onVisibleChange"
  >
    <div v-if="request" class="verify-body">
      <el-alert
        v-if="request.error"
        :title="request.error"
        type="warning"
        :closable="false"
        class="verify-alert"
      />
      <p class="verify-tip">{{ request.message || '平台要求短信验证，请查看手机短信并输入验证码。' }}</p>
      <div class="verify-meta">
        <span v-if="request.platform">平台：{{ request.platform }}</span>
        <span v-if="request.account_name">账号：{{ request.account_name }}</span>
        <span v-if="request.title">任务：{{ request.title }}</span>
      </div>
      <el-input
        ref="inputRef"
        v-model="code"
        size="large"
        inputmode="numeric"
        maxlength="8"
        placeholder="请输入 4-8 位数字验证码"
        aria-label="平台短信验证码"
        class="verify-input"
        @keyup.enter="submit"
      />
      <p class="verify-hint">提交后会自动填入平台验证窗口并继续当前发布任务。</p>
    </div>
    <template #footer>
      <div class="verify-footer">
        <el-button :loading="resending" @click="resend">重新发送</el-button>
        <div>
          <el-button @click="dismiss">稍后输入</el-button>
          <el-button
            type="primary"
            :loading="submitting"
            :disabled="code.trim().length < 4"
            data-testid="verify-submit"
            @click="submit"
          >确认提交</el-button>
        </div>
      </div>
    </template>
  </el-dialog>
  <el-button
    v-if="request && !visible"
    type="warning"
    class="verify-floating-btn"
    @click="reopen"
  >
    发布任务等待验证码
  </el-button>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { publishApi } from '@/api/publish'

const props = defineProps({
  enabled: { type: Boolean, default: true }
})

const request = ref(null)
const visible = ref(false)
const code = ref('')
const submitting = ref(false)
const resending = ref(false)
const inputRef = ref(null)
const dismissedId = ref('')
let timer = null

function clearTimer() {
  if (timer) {
    clearTimeout(timer)
    timer = null
  }
}

function schedule(ms) {
  clearTimer()
  timer = setTimeout(poll, ms)
}

async function poll() {
  if (!props.enabled) {
    schedule(5000)
    return
  }
  try {
    const res = await publishApi.getPendingVerify()
    const next = res.data || null
    if (!next || next.status !== 'pending') {
      request.value = null
      visible.value = false
      dismissedId.value = ''
      schedule(5000)
      return
    }
    const changed = !request.value || request.value.id !== next.id || request.value.updated_at !== next.updated_at
    request.value = next
    if (next.id !== dismissedId.value && (!visible.value || changed)) {
      visible.value = true
    }
    schedule(3000)
  } catch {
    schedule(8000)
  }
}

function focusInput() {
  setTimeout(() => inputRef.value?.focus?.(), 80)
}

function onVisibleChange(value) {
  visible.value = value
  if (!value && request.value) dismissedId.value = request.value.id
}

function dismiss() {
  if (request.value) dismissedId.value = request.value.id
  visible.value = false
}

function reopen() {
  dismissedId.value = ''
  visible.value = true
  focusInput()
}

async function submit() {
  const value = code.value.trim()
  if (!request.value || value.length < 4 || submitting.value) return
  submitting.value = true
  try {
    await publishApi.submitVerify(request.value.id, value)
    ElMessage.success('验证码已提交，正在继续发布')
    code.value = ''
    visible.value = false
    schedule(1000)
  } catch (error) {
    ElMessage.error(error?.message || '验证码提交失败')
    schedule(500)
  } finally {
    submitting.value = false
  }
}

async function resend() {
  if (!request.value || resending.value) return
  resending.value = true
  try {
    await publishApi.resendVerify(request.value.id)
    ElMessage.success('已请求重新发送验证码')
  } catch (error) {
    ElMessage.error(error?.message || '重新发送失败')
  } finally {
    resending.value = false
  }
}

onMounted(() => schedule(1200))
onBeforeUnmount(clearTimer)
</script>

<style scoped>
.verify-body { display: flex; flex-direction: column; gap: 12px; }
.verify-alert { margin-bottom: 4px; }
.verify-tip { margin: 0; color: var(--el-text-color-regular); font-size: 14px; }
.verify-meta { display: flex; flex-direction: column; gap: 4px; color: var(--el-text-color-secondary); font-size: 12px; }
.verify-input :deep(input) { letter-spacing: 4px; font-size: 20px; }
.verify-hint { margin: 0; color: var(--el-text-color-secondary); font-size: 12px; }
.verify-footer { display: flex; justify-content: space-between; align-items: center; width: 100%; }
.verify-floating-btn { position: fixed; right: 24px; bottom: 24px; z-index: 2000; box-shadow: 0 4px 16px rgba(0, 0, 0, 0.16); }
</style>
