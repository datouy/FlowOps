<template>
  <section class="lead-workbench">
    <div class="p0-metrics">
      <button type="button" :class="{ active: filters.queue === 'overdue' }" @click="setQueue('overdue')">
        <span>已超时</span><strong class="danger">{{ metrics.overdue || 0 }}</strong><small>优先联系，避免线索冷却</small>
      </button>
      <button type="button" :class="{ active: filters.queue === 'today' }" @click="setQueue('today')">
        <span>今日待跟进</span><strong>{{ metrics.today || 0 }}</strong><small>按约定时间完成动作</small>
      </button>
      <button type="button" :class="{ active: filters.queue === 'upcoming' }" @click="setQueue('upcoming')">
        <span>已安排</span><strong>{{ upcomingCount }}</strong><small>未来跟进计划</small>
      </button>
      <button type="button" :class="{ active: filters.owner === 'unassigned' }" @click="toggleUnassigned">
        <span>无人负责</span><strong>{{ metrics.unassigned || 0 }}</strong><small>认领或分配给团队成员</small>
      </button>
      <div class="readonly-metric">
        <span>平均首响</span><strong>{{ firstResponseText }}</strong><small>从客户首条消息到我方首次回复</small>
      </div>
      <div class="readonly-metric">
        <span>最长未回复</span><strong>{{ longestUnansweredText }}</strong><small>当前仍在等待的客户</small>
      </div>
    </div>

    <el-card shadow="never" class="lead-card">
      <template #header>
        <div class="card-head">
          <div>
            <strong>线索跟进工作台</strong>
            <span>负责人、下次跟进、超时队列与阶段记录</span>
          </div>
          <div class="head-actions">
            <el-button :loading="loading" @click="load">刷新</el-button>
            <el-button @click="exportVisible">导出当前队列</el-button>
          </div>
        </div>
      </template>

      <div class="filter-row">
        <el-select v-model="filters.queue" clearable placeholder="全部跟进状态" @change="load">
          <el-option label="已超时" value="overdue" />
          <el-option label="今日待跟进" value="today" />
          <el-option label="未来已安排" value="upcoming" />
          <el-option label="已完成" value="done" />
        </el-select>
        <el-select v-model="filters.owner" clearable filterable placeholder="全部负责人" @change="load">
          <el-option label="我的线索" value="me" />
          <el-option label="无人负责" value="unassigned" />
          <el-option v-for="member in members" :key="member.id + member.username" :label="member.displayName || member.username" :value="member.username" />
        </el-select>
        <el-select v-model="filters.stage" clearable placeholder="全部阶段" @change="load">
          <el-option v-for="(label, key) in stageMap" :key="key" :label="label" :value="key" />
        </el-select>
        <el-input v-model="filters.q" clearable placeholder="搜索客户 / 联系方式 / 备注" @keyup.enter="load" />
        <el-button type="primary" @click="load">查询</el-button>
      </div>

      <el-table :data="items" v-loading="loading" stripe row-key="id" class="lead-table">
        <el-table-column label="客户" min-width="170">
          <template #default="scope">
            <strong>{{ scope.row.nickname || '匿名客户' }}</strong>
            <div class="muted">{{ scope.row.platform }} · {{ scope.row.account || '未填写账号' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="阶段 / 意向" width="132">
          <template #default="scope">
            <el-tag size="small" effect="plain">{{ scope.row.stage_label || stageMap[scope.row.stage] }}</el-tag>
            <el-tag size="small" class="second-tag" :type="intentTone(scope.row.intent)">{{ intentText(scope.row.intent) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="需求信息" min-width="220">
          <template #default="scope">
            <div>{{ needText(scope.row) }}</div>
            <div class="muted ellipsis">{{ scope.row.last_content || scope.row.notes || '暂无最近消息' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="负责人" width="132">
          <template #default="scope">
            <div v-if="scope.row.owner_name">{{ scope.row.owner_name }}</div>
            <el-button v-else link type="primary" @click="openFollowUp(scope.row)">认领线索</el-button>
          </template>
        </el-table-column>
        <el-table-column label="下次跟进" width="176">
          <template #default="scope">
            <div class="follow-time" :class="'is-' + queueTone(scope.row.follow_up_queue)">
              {{ shortDateTime(scope.row.next_follow_up_at) || '未安排' }}
            </div>
            <div class="muted">{{ queueText(scope.row) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="响应表现" width="150">
          <template #default="scope">
            <div>首响 {{ scope.row.first_response_minutes == null ? '—' : formatMinutes(scope.row.first_response_minutes) }}</div>
            <div class="muted" :class="{ 'is-danger': scope.row.unanswered_hours >= 6 }">
              未回复 {{ scope.row.unanswered_hours ? formatHours(scope.row.unanswered_hours) : '无' }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="210" fixed="right">
          <template #default="scope">
            <el-button link type="primary" @click="openConversation(scope.row)">打开会话</el-button>
            <el-button link @click="openFollowUp(scope.row)">安排</el-button>
            <el-button link @click="showHistory(scope.row)">记录</el-button>
            <el-button link type="success" @click="completeFollowUp(scope.row)">完成</el-button>
          </template>
        </el-table-column>
        <template #empty><el-empty description="当前队列没有线索" :image-size="72" /></template>
      </el-table>
    </el-card>

    <el-dialog v-model="followDialog" :title="form.id ? `安排跟进 · ${form.nickname || '客户'}` : '安排跟进'" width="560px">
      <el-form label-position="top" class="follow-form">
        <div class="form-grid">
          <el-form-item label="负责人">
            <el-select v-model="form.owner" clearable filterable placeholder="选择负责人">
              <el-option v-for="member in members" :key="member.id + member.username" :label="member.displayName || member.username" :value="member.username" />
            </el-select>
          </el-form-item>
          <el-form-item label="下次跟进时间">
            <el-date-picker v-model="form.nextFollowUpAt" type="datetime" value-format="YYYY-MM-DD HH:mm:ss" placeholder="选择日期时间" />
          </el-form-item>
        </div>
        <el-form-item label="跟进阶段">
          <el-select v-model="form.stage" placeholder="选择阶段">
            <el-option v-for="(label, key) in stageMap" :key="key" :label="label" :value="key" />
          </el-select>
        </el-form-item>
        <el-form-item label="本次跟进说明">
          <el-input v-model="form.note" type="textarea" :rows="4" placeholder="记录客户最新需求、承诺或下一步动作" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="followDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveFollowUp">保存安排</el-button>
      </template>
    </el-dialog>

    <el-drawer v-model="historyVisible" title="跟进与阶段记录" size="480px">
      <div v-loading="historyLoading" class="history-body">
        <div class="history-head">
          <strong>{{ historyContact?.nickname || '客户' }}</strong>
          <span>{{ historyContact?.platform }} · {{ historyContact?.account || '未填写账号' }}</span>
        </div>
        <el-timeline>
          <el-timeline-item
            v-for="event in timeline"
            :key="event.key"
            :timestamp="event.created_at"
            :type="event.type === 'stage' ? 'primary' : 'success'"
          >
            <strong>{{ event.title }}</strong>
            <p>{{ event.detail }}</p>
          </el-timeline-item>
        </el-timeline>
        <el-empty v-if="!timeline.length" description="还没有跟进记录" :image-size="64" />
      </div>
    </el-drawer>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { workspaceApi } from '@/api/ops'
import { intentTagType, intentText } from '@/utils/dm-format'

const router = useRouter()
const loading = ref(false)
const saving = ref(false)
const items = ref([])
const metrics = ref({})
const members = ref([])
const filters = reactive({ queue: '', owner: '', stage: '', q: '' })
const followDialog = ref(false)
const form = reactive({ id: null, nickname: '', owner: '', nextFollowUpAt: '', stage: 'new', note: '' })
const historyVisible = ref(false)
const historyLoading = ref(false)
const historyContact = ref(null)
const history = ref({ stages: [], followups: [] })
const stageMap = { new: '新咨询', engaged: '已互动', qualified: '已留资', contacted: '已联系', converted: '已成交', lost: '已流失' }

const upcomingCount = computed(() => items.value.filter(item => item.follow_up_queue === 'upcoming').length)
const firstResponseText = computed(() => metrics.value.first_response_minutes_avg == null
  ? '—'
  : formatMinutes(metrics.value.first_response_minutes_avg))
const longestUnansweredText = computed(() => formatHours(metrics.value.longest_unanswered_hours || 0))
const timeline = computed(() => [
  ...(history.value.stages || []).map(item => ({
    key: `stage-${item.id}`,
    type: 'stage',
    created_at: item.created_at,
    title: item.from_stage ? `${stageMap[item.from_stage] || item.from_stage} → ${stageMap[item.to_stage] || item.to_stage}` : `创建为 ${stageMap[item.to_stage] || item.to_stage}`,
    detail: [item.note, item.actor_name ? `操作人：${item.actor_name}` : ''].filter(Boolean).join(' · '),
  })),
  ...(history.value.followups || []).map(item => ({
    key: `follow-${item.id}`,
    type: 'follow',
    created_at: item.completed_at || item.created_at,
    title: item.status === 'done' ? '完成一次跟进' : `安排 ${item.due_at || '后续跟进'}`,
    detail: [item.note, item.owner_name ? `负责人：${item.owner_name}` : ''].filter(Boolean).join(' · '),
  })),
].sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || ''))))

async function load() {
  loading.value = true
  try {
    const response = await workspaceApi.leads({
      queue: filters.queue || undefined,
      owner: filters.owner || undefined,
      stage: filters.stage || undefined,
      q: filters.q.trim() || undefined,
      limit: 1000,
    })
    items.value = response.data?.items || []
    metrics.value = response.data?.metrics || {}
    members.value = response.data?.members || members.value
  } catch (error) {
    ElMessage.error(error.message || '加载线索工作台失败')
  } finally {
    loading.value = false
  }
}

function setQueue(queue) {
  filters.queue = filters.queue === queue ? '' : queue
  load()
}

function toggleUnassigned() {
  filters.owner = filters.owner === 'unassigned' ? '' : 'unassigned'
  load()
}

function openConversation(row) {
  router.push({ path: '/inbox', query: { view: 'messages', contact: row.id, platform: row.platform || '' } })
}

function openFollowUp(row) {
  Object.assign(form, {
    id: row.id,
    nickname: row.nickname || '客户',
    owner: row.owner_name || '',
    nextFollowUpAt: row.next_follow_up_at || defaultFollowTime(),
    stage: row.stage || 'new',
    note: row.notes || '',
  })
  followDialog.value = true
}

async function saveFollowUp() {
  if (!form.nextFollowUpAt && !form.owner) {
    ElMessage.warning('请至少指定负责人或下次跟进时间')
    return
  }
  saving.value = true
  try {
    await workspaceApi.setFollowUp(form.id, {
      owner: form.owner,
      nextFollowUpAt: form.nextFollowUpAt,
      status: form.nextFollowUpAt ? 'pending' : 'none',
      note: form.note,
    })
    if (form.stage) await workspaceApi.setLeadStage(form.id, { stage: form.stage, note: form.note })
    ElMessage.success('跟进安排已保存')
    followDialog.value = false
    await load()
  } catch (error) {
    ElMessage.error(error.message || '保存跟进安排失败')
  } finally {
    saving.value = false
  }
}

async function completeFollowUp(row) {
  try {
    const result = await ElMessageBox.prompt('记录本次沟通结果，便于下一位同事接手。', '完成跟进', {
      inputType: 'textarea',
      inputPlaceholder: '例如：已确认人数与日期，客户明日上午回复报价',
      confirmButtonText: '完成',
      cancelButtonText: '取消',
    })
    await workspaceApi.completeFollowUp(row.id, { note: result.value || '' })
    ElMessage.success('本次跟进已完成并留档')
    await load()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(error.message || '完成跟进失败')
  }
}

async function showHistory(row) {
  historyContact.value = row
  history.value = { stages: [], followups: [] }
  historyVisible.value = true
  historyLoading.value = true
  try {
    const response = await workspaceApi.leadHistory(row.id)
    history.value = response.data || { stages: [], followups: [] }
  } catch (error) {
    ElMessage.error(error.message || '加载跟进记录失败')
  } finally {
    historyLoading.value = false
  }
}

function exportVisible() {
  const header = ['客户', '平台', '账号', '阶段', '意向', '负责人', '下次跟进', '首响分钟', '未回复小时']
  const rows = items.value.map(item => [
    item.nickname, item.platform, item.account, stageMap[item.stage] || item.stage,
    intentText(item.intent), item.owner_name, item.next_follow_up_at,
    item.first_response_minutes ?? '', item.unanswered_hours || 0,
  ])
  const csv = '\ufeff' + [header, ...rows].map(row => row.map(value => `"${String(value ?? '').replaceAll('"', '""')}"`).join(',')).join('\n')
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `线索跟进队列-${new Date().toISOString().slice(0, 10)}.csv`
  link.click()
  URL.revokeObjectURL(url)
}

function defaultFollowTime() {
  const date = new Date(Date.now() + 2 * 60 * 60 * 1000)
  const pad = value => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:00`
}

function needText(item) {
  const parts = []
  if (item.travel_date) parts.push(item.travel_date)
  if (item.traveler_count) parts.push(`${item.traveler_count} 人`)
  if (item.budget) parts.push(item.budget)
  if (item.origin) parts.push(`从${item.origin}出发`)
  return parts.join(' · ') || '需求待确认'
}

function shortDateTime(value) {
  return String(value || '').replace('T', ' ').slice(0, 16)
}

function queueTone(queue) {
  return ({ overdue: 'danger', today: 'warning', upcoming: 'info', done: 'success' })[queue] || 'muted'
}

function queueText(item) {
  if (item.follow_up_queue === 'overdue') return `已超时 ${formatHours(item.follow_up_overdue_hours)}`
  if (item.follow_up_queue === 'today') return '今天需要完成'
  if (item.follow_up_queue === 'upcoming') return '已安排'
  if (item.follow_up_queue === 'done') return '最近一次已完成'
  return '尚未安排'
}

function intentTone(intent) {
  return intentTagType(intent)
}

function formatMinutes(value) {
  const minutes = Number(value || 0)
  if (minutes < 60) return `${minutes} 分钟`
  if (minutes < 1440) return `${(minutes / 60).toFixed(minutes < 600 ? 1 : 0)} 小时`
  return `${(minutes / 1440).toFixed(1)} 天`
}

function formatHours(value) {
  const hours = Number(value || 0)
  if (!hours) return '0 小时'
  if (hours < 24) return `${hours} 小时`
  return `${(hours / 24).toFixed(1)} 天`
}

onMounted(load)
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;
.lead-workbench { display: flex; flex-direction: column; gap: 16px; }
.p0-metrics { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 10px; }
.p0-metrics button, .readonly-metric { display: flex; flex-direction: column; gap: 5px; min-height: 106px; padding: 14px; border: 1px solid $border-lighter; border-radius: 12px; background: $paper; text-align: left; }
.p0-metrics button { color: inherit; cursor: pointer; }
.p0-metrics button:hover, .p0-metrics button.active { border-color: $primary-color; background: $primary-color-soft; }
.p0-metrics span { color: $text-secondary; font-size: 12px; }
.p0-metrics strong { color: $text-primary; font-family: ui-monospace, Consolas, monospace; font-size: 24px; }
.p0-metrics strong.danger, .is-danger { color: $danger-color; }
.p0-metrics small { color: $text-placeholder; font-size: 11px; line-height: 1.4; }
.lead-card :deep(.el-card__header) { padding: 16px 18px; }
.card-head, .head-actions, .filter-row { display: flex; align-items: center; gap: 10px; }
.card-head { justify-content: space-between; }
.card-head > div:first-child { display: flex; flex-direction: column; gap: 4px; }
.card-head span { color: $text-secondary; font-size: 12px; }
.filter-row { flex-wrap: wrap; margin-bottom: 14px; }
.filter-row :deep(.el-input) { max-width: 280px; }
.lead-table :deep(.cell) { line-height: 1.5; }
.muted { color: $text-secondary; font-size: 12px; margin-top: 3px; }
.ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.second-tag { margin-left: 4px; }
.follow-time { font-size: 12px; font-weight: 500; }
.follow-time.is-danger { color: $danger-color; }
.follow-time.is-warning { color: $warning-color; }
.form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.form-grid :deep(.el-select), .form-grid :deep(.el-date-editor) { width: 100%; }
.history-head { display: flex; flex-direction: column; gap: 4px; margin-bottom: 18px; }
.history-head span { color: $text-secondary; font-size: 12px; }
.history-body p { margin-top: 5px; color: $text-secondary; font-size: 12px; }
@media (max-width: 1180px) { .p0-metrics { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 720px) {
  .p0-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .card-head, .filter-row { align-items: stretch; flex-direction: column; }
  .form-grid { grid-template-columns: 1fr; }
}
</style>
