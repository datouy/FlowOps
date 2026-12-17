<template>
  <section class="work-items panel" aria-labelledby="work-items-title">
    <div class="work-heading">
      <div>
        <h2 id="work-items-title">团队工作项</h2>
        <p>可认领、分配、稍后处理和留档完成记录</p>
      </div>
      <div class="work-tools">
        <el-select v-model="scope" size="small" @change="load">
          <el-option label="全部进行中" value="active" />
          <el-option label="我的工作" value="mine" />
          <el-option label="已完成" value="done" />
        </el-select>
        <el-select v-model="type" size="small" clearable placeholder="全部类型" @change="load">
          <el-option label="线索跟进" value="lead_followup" />
          <el-option label="私信回复" value="message_reply" />
          <el-option label="评论处理" value="comment_review" />
          <el-option label="发布失败" value="publish_failed" />
          <el-option label="内容审核" value="review" />
          <el-option label="账号异常" value="account_attention" />
        </el-select>
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
      </div>
    </div>

    <div class="work-summary">
      <span><strong>{{ summary.total || 0 }}</strong> 当前队列</span>
      <span class="danger"><strong>{{ summary.overdue || 0 }}</strong> 已超时</span>
      <span><strong>{{ summary.mine || 0 }}</strong> 我的</span>
      <span><strong>{{ summary.unassigned || 0 }}</strong> 待认领</span>
    </div>

    <div v-loading="loading" class="work-list">
      <article v-for="item in items" :key="item.id" class="work-item" :class="['is-' + item.priority, { 'is-done': item.status === 'done' }]">
        <span class="type-mark">{{ typeLabel(item.item_type).slice(0, 1) }}</span>
        <button type="button" class="item-main" @click="openItem(item)">
          <span class="item-title-line">
            <strong>{{ item.title }}</strong>
            <el-tag size="small" effect="plain" :type="typeTone(item.item_type)">{{ typeLabel(item.item_type) }}</el-tag>
            <el-tag v-if="item.status === 'claimed'" size="small" type="success" effect="plain">处理中</el-tag>
            <el-tag v-if="isOverdue(item)" size="small" type="danger" effect="dark">超时</el-tag>
          </span>
          <span class="item-detail">{{ itemDetail(item) }}</span>
          <span class="item-meta">
            <span>{{ item.owner_name || '未认领' }}</span>
            <span v-if="item.due_at">截止 {{ shortDateTime(item.due_at) }}</span>
            <span v-if="item.status === 'done' && item.completion_note">完成：{{ item.completion_note }}</span>
          </span>
        </button>
        <div class="item-actions">
          <template v-if="item.status !== 'done'">
            <el-button v-if="!item.owner_name" link type="primary" @click="claim(item)">认领</el-button>
            <el-button link @click="openAssign(item)">分配</el-button>
            <el-button link @click="openSnooze(item)">稍后</el-button>
            <el-button link type="success" @click="complete(item)">完成</el-button>
          </template>
          <el-button v-else link @click="reopen(item)">重新打开</el-button>
          <el-button link @click="openItem(item)">处理</el-button>
        </div>
      </article>
      <div v-if="!loading && !items.length" class="work-empty">
        <span class="empty-line" />
        <div><strong>{{ scope === 'done' ? '还没有完成记录' : '当前没有待处理工作项' }}</strong><p>同步后，线索、评论、私信、审核与发布异常会进入这里。</p></div>
      </div>
    </div>

    <el-dialog v-model="snoozeVisible" title="稍后处理" width="430px" append-to-body>
      <p class="dialog-copy">{{ snoozeTarget?.title }}</p>
      <el-date-picker v-model="snoozeUntil" type="datetime" value-format="YYYY-MM-DD HH:mm:ss" placeholder="选择恢复提醒时间" />
      <template #footer>
        <el-button @click="snoozeVisible = false">取消</el-button>
        <el-button type="primary" :loading="acting" @click="saveSnooze">到时再提醒</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="assignVisible" title="分配工作项" width="430px" append-to-body>
      <p class="dialog-copy">{{ assignTarget?.title }}</p>
      <el-select v-model="assignOwner" filterable placeholder="选择负责人" style="width: 100%">
        <el-option v-for="member in members" :key="member.id + member.username" :label="member.displayName || member.username" :value="member.username" />
      </el-select>
      <template #footer>
        <el-button @click="assignVisible = false">取消</el-button>
        <el-button type="primary" :loading="acting" @click="saveAssign">确认分配</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { workspaceApi } from '@/api/ops'
import { formatPublishResult } from '@/utils/chineseLabels'
import { useLivePolling } from '@/composables/useLivePolling'

const router = useRouter()
const loading = ref(false)
const acting = ref(false)
const scope = ref('active')
const type = ref('')
const items = ref([])
const summary = ref({})
const snoozeVisible = ref(false)
const snoozeTarget = ref(null)
const snoozeUntil = ref('')
const assignVisible = ref(false)
const assignTarget = ref(null)
const assignOwner = ref('')
const members = ref([])

async function load() {
  loading.value = true
  try {
    const response = await workspaceApi.workItems({
      scope: scope.value,
      type: type.value || undefined,
    })
    items.value = response.data?.items || []
    summary.value = response.data?.summary || {}
  } catch (error) {
    if (scope.value !== 'done') ElMessage.error(error.message || '加载工作项失败')
  } finally {
    loading.value = false
  }
}

async function loadMembers() {
  try {
    const response = await workspaceApi.members()
    members.value = response.data || []
  } catch (error) {
    members.value = []
  }
}

function openItem(item) {
  if (item.route) router.push(item.route)
}

async function claim(item) {
  try {
    await workspaceApi.claim(item.id)
    ElMessage.success('已加入我的工作项')
    await load()
  } catch (error) {
    ElMessage.error(error.message || '认领失败')
  }
}

function openSnooze(item) {
  snoozeTarget.value = item
  const next = new Date(Date.now() + 2 * 60 * 60 * 1000)
  const pad = value => String(value).padStart(2, '0')
  snoozeUntil.value = `${next.getFullYear()}-${pad(next.getMonth() + 1)}-${pad(next.getDate())} ${pad(next.getHours())}:${pad(next.getMinutes())}:00`
  snoozeVisible.value = true
}

function openAssign(item) {
  assignTarget.value = item
  assignOwner.value = item.owner_name || ''
  assignVisible.value = true
}

async function saveAssign() {
  if (!assignOwner.value) {
    ElMessage.warning('请选择负责人')
    return
  }
  acting.value = true
  try {
    await workspaceApi.assign(assignTarget.value.id, { owner: assignOwner.value })
    ElMessage.success('工作项已分配')
    assignVisible.value = false
    await load()
  } catch (error) {
    ElMessage.error(error.message || '分配失败')
  } finally {
    acting.value = false
  }
}

async function saveSnooze() {
  if (!snoozeUntil.value) {
    ElMessage.warning('请选择稍后处理时间')
    return
  }
  acting.value = true
  try {
    await workspaceApi.snooze(snoozeTarget.value.id, { until: snoozeUntil.value })
    ElMessage.success('已稍后处理')
    snoozeVisible.value = false
    await load()
  } catch (error) {
    ElMessage.error(error.message || '稍后处理失败')
  } finally {
    acting.value = false
  }
}

async function complete(item) {
  try {
    const result = await ElMessageBox.prompt('填写处理结果，形成可追溯的完成记录。', '完成工作项', {
      inputType: 'textarea',
      inputPlaceholder: '例如：已回复客户并约定明天下午再次确认',
      confirmButtonText: '完成',
      cancelButtonText: '取消',
    })
    await workspaceApi.complete(item.id, { note: result.value || '' })
    ElMessage.success('工作项已完成')
    await load()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(error.message || '完成失败')
  }
}

async function reopen(item) {
  try {
    await workspaceApi.reopen(item.id)
    ElMessage.success('工作项已重新打开')
    await load()
  } catch (error) {
    ElMessage.error(error.message || '重新打开失败')
  }
}

function isOverdue(item) {
  return item.status !== 'done' && item.due_at && String(item.due_at).replace('T', ' ') < localNow()
}

function localNow() {
  const date = new Date()
  const pad = value => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

function shortDateTime(value) {
  return String(value || '').replace('T', ' ').slice(5, 16)
}

function typeLabel(value) {
  return ({
    lead_followup: '线索跟进', message_reply: '私信回复', comment_review: '评论处理',
    publish_failed: '发布失败', review: '内容审核', account_attention: '账号异常',
  })[value] || '运营任务'
}

function itemDetail(item) {
  if (item.item_type === 'publish_failed') {
    return formatPublishResult(item.detail)
  }
  return item.detail || '进入对应模块处理'
}

function typeTone(value) {
  return ({ publish_failed: 'danger', account_attention: 'danger', comment_review: 'warning', review: 'info', message_reply: 'success', lead_followup: 'primary' })[value] || 'info'
}

useLivePolling(() => load(), { interval: 120000 })
onMounted(() => {
  load()
  loadMembers()
})
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;
.work-items { margin-top: 16px; overflow: hidden; }
.work-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 18px 20px 12px; }
.work-heading h2 { font-size: 15px; font-weight: 600; }
.work-heading p { margin-top: 4px; color: $text-secondary; font-size: 11px; }
.work-tools { display: flex; gap: 8px; align-items: center; }
.work-summary { display: flex; gap: 20px; padding: 0 20px 14px; color: $text-secondary; font-size: 11px; }
.work-summary strong { margin-right: 4px; color: $text-primary; font-family: ui-monospace, Consolas, monospace; }
.work-summary .danger strong { color: $danger-color; }
.work-list { border-top: 1px solid $border-lighter; }
.work-item { display: grid; grid-template-columns: 30px minmax(0, 1fr) auto; align-items: center; gap: 12px; padding: 13px 20px; border-bottom: 1px solid $border-lighter; }
.work-item:last-child { border-bottom: 0; }
.work-item:hover { background: $bg-color-raised; }
.work-item.is-urgent { box-shadow: inset 3px 0 0 $danger-color; }
.work-item.is-high { box-shadow: inset 3px 0 0 $warning-color; }
.work-item.is-done { opacity: .72; }
.type-mark { width: 26px; height: 26px; display: inline-flex; align-items: center; justify-content: center; border-radius: 8px; background: $primary-color-soft; color: $primary-color-dark; font-size: 12px; font-weight: 600; }
.item-main { min-width: 0; display: flex; flex-direction: column; gap: 4px; color: inherit; border: 0; background: transparent; text-align: left; cursor: pointer; }
.item-title-line { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.item-title-line strong { font-size: 13px; font-weight: 600; }
.item-detail { overflow: hidden; color: $text-secondary; font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }
.item-meta { display: flex; gap: 12px; flex-wrap: wrap; color: $text-placeholder; font-size: 11px; }
.item-actions { display: flex; align-items: center; gap: 2px; }
.work-empty { display: flex; align-items: center; gap: 16px; padding: 28px 20px; }
.empty-line { width: 42px; height: 1px; background: $primary-color; }
.work-empty p { margin-top: 4px; color: $text-secondary; font-size: 12px; }
.dialog-copy { margin-bottom: 14px; color: $text-secondary; font-size: 13px; }
@media (max-width: 900px) {
  .work-heading { flex-direction: column; }
  .work-tools { width: 100%; flex-wrap: wrap; }
  .work-item { grid-template-columns: 26px minmax(0, 1fr); }
  .item-actions { grid-column: 2; justify-content: flex-start; }
}
</style>
