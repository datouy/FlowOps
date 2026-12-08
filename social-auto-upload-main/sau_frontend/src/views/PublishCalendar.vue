<template>
  <div class="publish-calendar">
    <div class="cal-header">
      <h2 v-if="!embedded">发布日历</h2>
      <div class="cal-actions">
        <el-button @click="shiftWeek(-1)">上一周</el-button>
        <el-button @click="shiftWeek(0)">本周</el-button>
        <el-button @click="shiftWeek(1)">下一周</el-button>
        <el-button @click="loadAll" :loading="loading">刷新</el-button>
      </div>
    </div>
    <el-alert v-if="!embedded" type="info" :closable="false" style="margin-bottom:14px"
      title="显示已排期的定时发布任务（在发布中心开启「定时发布」后自动出现在这里）。拖拽卡片到其他日期即可改期，撞车会自动告警。" />
    <el-alert v-if="moveConflict" type="warning" :closable="false" style="margin-bottom:14px"
      :title="'改期撞车：' + moveConflict" />
    <div v-if="selectedIds.length" class="calendar-bulk-bar">
      <span>已选择 <strong>{{ selectedIds.length }}</strong> 条排期</span>
      <el-button size="small" type="primary" @click="openBatchMove">批量改期</el-button>
      <el-button size="small" type="danger" plain @click="cancelSelected">批量取消</el-button>
      <el-button size="small" text @click="selectedIds = []">取消选择</el-button>
    </div>
    <el-card v-if="suggest.platforms.length" shadow="never" style="margin-bottom:14px">
      <template #header><span>智能排期建议</span></template>
      <div class="suggest-grid">
        <div v-for="s in suggest.platforms" :key="s.platform" class="suggest-item">
          <strong>{{ s.name }}</strong>
          <span>{{ s.times.join(' / ') }}</span>
          <small>{{ s.source === 'history' ? '基于历史表现' : '默认推荐时段' }}</small>
        </div>
      </div>
      <el-alert v-if="suggest.conflicts.length" type="warning" :closable="false" style="margin-top:10px"
        :title="'检测到 ' + suggest.conflicts.length + ' 个时间点存在多条任务撞车，请调整排期'" />
    </el-card>
    <div class="week-grid">
      <div v-for="day in weekDays" :key="day.date" class="day-cell" :class="{ today: day.isToday }"
        @dragover.prevent @drop="onDrop(day.date)">
        <div class="day-title">
          <span class="day-name">{{ day.name }}</span>
          <span class="day-date">{{ day.date.slice(5) }}</span>
        </div>
        <div class="day-body">
          <div v-if="byDate[day.date] && byDate[day.date].length" class="event-list">
            <div v-for="ev in byDate[day.date]" :key="ev.job_id + ev.scheduled_at" class="event"
                 draggable="true" @dragstart="onDrag(ev)"
                 :class="{ done: ['success','draft'].includes(ev.status), failed: ['failed','withdrawn'].includes(ev.status), selected: selectedIds.includes(ev.id) }">
              <label class="ev-select" @click.stop>
                <input type="checkbox" :checked="selectedIds.includes(ev.id)" @change="toggleSelected(ev)" />
              </label>
              <div class="ev-time">{{ ev.scheduled_at.slice(11) }}</div>
              <div class="ev-title">{{ ev.title }}</div>
              <div v-if="ev.account" class="ev-account">{{ accountShort(ev.account) }}</div>
              <div class="ev-meta">
                <el-tag size="small" :type="platformTag(ev.type)">{{ platformName(ev.type) }}</el-tag>
                <span class="ev-status">{{ statusText(ev.status) }}</span>
              </div>
            </div>
          </div>
          <div v-else class="empty-day">—</div>
        </div>
      </div>
    </div>
    <div v-if="scheduledItems.length === 0" class="hint">
      <el-empty description="当前没有排期的定时发布任务。去发布中心上传素材并开启「定时发布」即可。" />
    </div>
    <el-dialog v-model="batchMoveVisible" title="批量改期" width="430px">
      <p class="batch-dialog-copy">将选中的 {{ selectedIds.length }} 条排期移到同一时间。</p>
      <el-date-picker v-model="batchMoveAt" type="datetime" value-format="YYYY-MM-DD HH:mm:ss" placeholder="选择新的发布时间" />
      <template #footer>
        <el-button @click="batchMoveVisible = false">取消</el-button>
        <el-button type="primary" :loading="batchMoving" @click="submitBatchMove">确认改期</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
defineProps({ embedded: Boolean })
import { ref, computed } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { opsApi } from '@/api/ops'
import { useLivePolling } from '@/composables/useLivePolling'
import { http } from '@/utils/request'

const loading = ref(false)
const movingId = ref(null)
const scheduledItems = ref([])
const suggest = ref({ platforms: [], conflicts: [] })
const weekOffset = ref(0)
const selectedIds = ref([])
const batchMoveVisible = ref(false)
const batchMoveAt = ref('')
const batchMoving = ref(false)
let suggestionErrorShown = false

const platformNames = {1:'小红书',2:'视频号',3:'抖音',4:'快手',5:'微博',6:'百家号',7:'虎扑',8:'YouTube',9:'TikTok',10:'支付宝生活号'}
const platformTags = {1:'info',2:'warning',3:'danger',4:'success',5:'danger',6:'primary',7:'warning',8:'danger',9:'info',10:'success'}
const platformName = t => platformNames[t] || ('类型' + t)
const platformTag = t => platformTags[t] || 'info'

function statusText(s) {
  return {
    pending: '已排期', scheduled: '已排期', running: '发布中', processing: '平台处理中',
    success: '已完成', draft: '草稿', failed: '失败', skipped: '已跳过',
    cancelled: '已取消', withdrawn: '已下架',
  }[s] || s
}

function accountShort(acc) {
  const base = String(acc).replace(/\.json$/i, '')
  return base.length > 12 ? base.slice(0, 8) + '…' : base
}

const weekDays = computed(() => {
  const names = ['周一','周二','周三','周四','周五','周六','周日']
  const now = new Date()
  const monday = new Date(now)
  const dow = (now.getDay() + 6) % 7
  monday.setDate(now.getDate() - dow + weekOffset.value * 7)
  const days = []
  for (let i = 0; i < 7; i++) {
    const d = new Date(monday)
    d.setDate(monday.getDate() + i)
    const iso = d.getFullYear() + '-' + String(d.getMonth()+1).padStart(2,'0') + '-' + String(d.getDate()).padStart(2,'0')
    days.push({ date: iso, name: names[i], isToday: iso === todayIso() })
  }
  return days
})

function todayIso() {
  const n = new Date()
  return n.getFullYear() + '-' + String(n.getMonth()+1).padStart(2,'0') + '-' + String(n.getDate()).padStart(2,'0')
}

function shiftWeek(n) {
  weekOffset.value = n === 0 ? 0 : weekOffset.value + n
}

const byDate = computed(() => {
  const map = {}
  for (const ev of scheduledItems.value) {
    if (!map[ev.date]) map[ev.date] = []
    map[ev.date].push(ev)
  }
  return map
})

async function loadAll() {
  loading.value = true
  try {
    const [weekResult, suggestionResult] = await Promise.allSettled([
      opsApi.scheduleWeek(),
      opsApi.scheduleSuggest()
    ])
    if (weekResult.status === 'fulfilled') {
      scheduledItems.value = weekResult.value.data
    } else {
      console.error(weekResult.reason)
    }
    if (suggestionResult.status === 'fulfilled') {
      suggest.value = suggestionResult.value.data
      suggestionErrorShown = false
    } else {
      console.warn(suggestionResult.reason)
      if (!suggestionErrorShown) {
        suggestionErrorShown = true
        ElMessage.warning('排期建议暂时不可用，周排期仍可正常查看和调整')
      }
    }
  }
  finally { loading.value = false }
}

// P1-3 拖拽改期 + 撞车校验
const dragEv = ref(null)
const moveConflict = ref('')
function onDrag(ev) { dragEv.value = ev }

function toggleSelected(ev) {
  if (!ev.id) return
  selectedIds.value = selectedIds.value.includes(ev.id)
    ? selectedIds.value.filter(id => id !== ev.id)
    : [...selectedIds.value, ev.id]
}

function openBatchMove() {
  const base = String(scheduledItems.value.find(ev => ev.id === selectedIds.value[0])?.scheduled_at || '')
  batchMoveAt.value = base || ''
  batchMoveVisible.value = true
}

async function submitBatchMove() {
  if (!batchMoveAt.value) {
    ElMessage.warning('请选择新的发布时间')
    return
  }
  batchMoving.value = true
  let ok = 0
  const errors = []
  for (const scheduledId of selectedIds.value) {
    try {
      await opsApi.scheduleMove({ scheduledId, scheduledAt: batchMoveAt.value })
      ok += 1
    } catch (error) {
      errors.push(error.message || `排期 #${scheduledId}`)
    }
  }
  if (ok) ElMessage.success(`已改期 ${ok}/${selectedIds.value.length} 条`)
  if (errors.length) ElMessage.warning(errors.slice(0, 3).join('；'))
  selectedIds.value = []
  batchMoveVisible.value = false
  batchMoving.value = false
  await loadAll()
}

async function cancelSelected() {
  try {
    await ElMessageBox.confirm(`确定取消已选择的 ${selectedIds.value.length} 条排期吗？未开始任务将不再发布。`, '批量取消', {
      confirmButtonText: '取消任务', cancelButtonText: '返回', type: 'warning',
    })
  } catch (error) {
    return
  }
  const jobIds = [...new Set(scheduledItems.value.filter(ev => selectedIds.value.includes(ev.id)).map(ev => ev.job_id))]
  let ok = 0
  for (const jobId of jobIds) {
    try {
      await http.post(`/publish/jobs/${jobId}/cancel`)
      ok += 1
    } catch (error) {
      console.warn('取消排期任务失败', jobId, error)
    }
  }
  ElMessage.success(`已取消 ${ok}/${jobIds.length} 个发布任务`)
  selectedIds.value = []
  await loadAll()
}
async function onDrop(date) {
  if (!dragEv.value) return
  const ev = dragEv.value
  dragEv.value = null
  const sid = ev.id
  if (!sid) { ElMessage.warning('该任务暂无排期ID，仅支持已展开的定时任务拖拽'); return }
  const timePart = String(ev.scheduled_at || '10:00').slice(11) || '10:00'
  const newAt = `${date} ${timePart}`
  if (newAt === ev.scheduled_at) return
  movingId.value = sid
  try {
    const r = await opsApi.scheduleMove({ scheduledId: sid, scheduledAt: newAt })
    if (r.data?.conflict) {
      moveConflict.value = `${newAt} 有 ${r.data.conflicts?.length || 2} 条任务撞车，建议换个时段`
      ElMessage.warning(moveConflict.value)
    } else {
      moveConflict.value = ''
      ElMessage.success(`已改期到 ${newAt}`)
    }
    await loadAll()
  } catch (e) { console.error(e) }
  finally { movingId.value = null }
}

useLivePolling(loadAll, { interval: 30000 })
loadAll()
</script>

<style scoped>
.publish-calendar { padding: 8px 4px; }
.cal-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }
.cal-actions { display: flex; gap: 8px; }
.calendar-bulk-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; padding: 10px 12px; color: #606266; border: 1px solid #d9ecff; border-radius: 7px; background: #f4f9ff; font-size: 13px; }
.calendar-bulk-bar strong { color: #409eff; }
.week-grid { display: grid; grid-template-columns: repeat(7, 1fr); gap: 8px; }
.suggest-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.suggest-item { background: #f5f7fa; border-radius: 6px; padding: 10px; display: flex; flex-direction: column; gap: 4px; }
.suggest-item small { color: #909399; }
.day-cell { background: #fff; border-radius: 8px; min-height: 220px; display: flex; flex-direction: column; overflow: hidden; }
.day-cell.today { outline: 2px solid #409eff; }
.day-title { background: #f5f7fa; padding: 8px 10px; display: flex; justify-content: space-between; font-size: 13px; }
.day-cell.today .day-title { background: #ecf5ff; color: #409eff; font-weight: 600; }
.day-body { padding: 6px; flex: 1; overflow-y: auto; }
.event { position: relative; background: #f4f8ff; border-left: 3px solid #409eff; border-radius: 4px; padding: 6px; margin-bottom: 6px; font-size: 12px; }
.event.selected { box-shadow: 0 0 0 2px #409eff; }
.ev-select { position: absolute; top: 5px; right: 6px; display: flex; }
.ev-select input { cursor: pointer; }
.event.done { border-left-color: #67c23a; background: #f0f9eb; }
.event.failed { border-left-color: #f56c6c; background: #fef0f0; }
.ev-time { font-weight: 700; color: #409eff; }
.ev-title { margin: 4px 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ev-meta { display: flex; align-items: center; gap: 6px; }
.ev-status { color: #909399; }
.ev-account { color: #67c23a; font-size: 11px; margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.empty-day { color: #c0c4cc; text-align: center; padding-top: 30px; }
.hint { margin-top: 16px; }
.batch-dialog-copy { margin-bottom: 12px; color: #909399; font-size: 13px; }
</style>
