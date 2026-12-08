<template>
  <section class="content-library">
    <div class="library-toolbar">
      <el-input v-model="query" clearable placeholder="搜索标题、正文或平台版本" @keyup.enter="applyFilters">
        <template #prefix><el-icon><Search /></el-icon></template>
      </el-input>
      <div class="status-filter">
        <button
          v-for="item in filters"
          :key="item.value"
          type="button"
          :class="{ active: status === item.value }"
          @click="setStatus(item.value)"
        >{{ item.label }}</button>
      </div>
      <el-select v-model="platform" clearable placeholder="全部平台" @change="applyFilters">
        <el-option v-for="item in platformCatalog" :key="item.slug" :label="item.name" :value="item.slug" />
      </el-select>
      <el-button type="primary" @click="applyFilters">组合查询</el-button>
    </div>

    <div v-if="selectedIds.length" class="bulk-bar">
      <span>已选择 <strong>{{ selectedIds.length }}</strong> 条内容</span>
      <el-button size="small" type="primary" @click="openSchedule('schedule')">批量排期</el-button>
      <el-button size="small" @click="openSchedule('reschedule')">批量改期</el-button>
      <el-button size="small" @click="runBulk('copy')">复制</el-button>
      <el-button size="small" @click="openSchedule('clone_schedule')">换账号 / 平台重发</el-button>
      <el-button size="small" @click="runBulk('retry')">重试失败</el-button>
      <el-button size="small" type="danger" plain @click="runBulk('cancel')">取消任务</el-button>
      <el-button size="small" text @click="clearSelection">取消选择</el-button>
    </div>

    <div v-loading="loading" class="post-list">
      <div class="list-head">
        <el-checkbox :model-value="allSelected" :indeterminate="partiallySelected" @change="toggleAll" />
        <span>内容</span><span>平台版本</span><span>状态</span><span>更新时间</span><span />
      </div>
      <article
        v-for="post in posts"
        :key="post.id"
        class="post-row"
        :class="{ selected: selectedHas(post.id) }"
        @click="openPost(post)"
      >
        <el-checkbox :model-value="selectedHas(post.id)" @click.stop @change="toggleOne(post.id)" />
        <span class="lifecycle" aria-hidden="true">
          <span class="lifecycle-dot" :class="`is-${statusTone(post.status)}`" />
        </span>
        <span class="post-copy">
          <strong>{{ post.title || '未命名内容' }}</strong>
          <span>{{ summary(post) }}</span>
        </span>
        <span class="platform-list">
          <span v-for="variant in post.variants.slice(0, 3)" :key="variant.platform">{{ platformLabel(variant.platform) }}</span>
          <span v-if="post.variants.length > 3">+{{ post.variants.length - 3 }}</span>
        </span>
        <span class="post-status" :class="`is-${statusTone(post.status)}`">{{ statusLabel(post.status) }}</span>
        <span class="post-date mono">{{ shortDate(post.updated_at || post.created_at) }}</span>
        <el-icon><ArrowRight /></el-icon>
      </article>

      <div v-if="!loading && !posts.length" class="library-empty">
        <span class="empty-line" aria-hidden="true" />
        <div>
          <strong>{{ hasFilters ? '没有匹配内容' : '还没有内容' }}</strong>
          <p>{{ hasFilters ? '调整筛选条件后再试。' : '从第一条草稿开始。' }}</p>
        </div>
        <el-button v-if="!hasFilters && userStore.can('content.edit')" type="primary" @click="router.push('/content?view=compose')">新建内容</el-button>
      </div>
    </div>

    <div class="pagination-row">
      <span>共 {{ total }} 条</span>
      <el-pagination
        v-model:current-page="pagination.page"
        v-model:page-size="pagination.page_size"
        :page-sizes="[20, 50, 100]"
        :total="total"
        layout="sizes prev, pager, next"
        @current-change="load"
        @size-change="handlePageSize"
      />
    </div>

    <el-dialog v-model="batchDialog" :title="batchTitle" width="680px">
      <el-form label-position="top" class="batch-form">
        <div v-if="batchAction !== 'reschedule'" class="form-grid">
          <el-form-item label="目标平台">
            <el-checkbox-group v-model="schedulePlatforms">
              <el-checkbox v-for="item in platformCatalog" :key="item.slug" :value="item.slug">{{ item.name }}</el-checkbox>
            </el-checkbox-group>
          </el-form-item>
          <el-form-item label="同一平台内的发布间隔">
            <el-input-number v-model="intervalMinutes" :min="0" :max="1440" :step="5" />
            <span class="form-hint">分钟；0 表示同一时间</span>
          </el-form-item>
        </div>
        <el-form-item :label="batchAction === 'reschedule' ? '新的排期时间' : '首批发布时间'">
          <el-date-picker v-model="scheduledAt" type="datetime" value-format="YYYY-MM-DD HH:mm:ss" placeholder="选择日期时间" />
        </el-form-item>
        <template v-if="batchAction !== 'reschedule'">
          <el-form-item v-for="platformKey in schedulePlatforms" :key="platformKey" :label="`${platformLabel(platformKey)}发布账号`">
            <el-select v-model="accountMap[platformKey]" multiple filterable collapse-tags placeholder="选择账号">
              <el-option v-for="account in accountsFor(platformKey)" :key="account.id" :label="account.name" :value="account.name" />
            </el-select>
            <span v-if="!accountsFor(platformKey).length" class="form-hint danger">该平台暂无正常账号</span>
          </el-form-item>
        </template>
      </el-form>
      <el-alert
        v-if="batchAction === 'clone_schedule'"
        type="info"
        :closable="false"
        title="会复制所选内容，再使用新的账号或平台版本排期；原内容与历史任务保持不变。"
      />
      <template #footer>
        <el-button @click="batchDialog = false">取消</el-button>
        <el-button type="primary" :loading="bulkLoading" @click="submitBatch">执行</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowRight, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { opsApi } from '@/api/ops'
import { publishApi } from '@/api/publish'
import { useUserStore } from '@/stores/user'
import { useAccountStore } from '@/stores/account'
import { findPlatform, normalizePlatformCatalog, resolvePlatformKey } from '@/utils/platformCatalog'

const router = useRouter()
const userStore = useUserStore()
const accountStore = useAccountStore()
const loading = ref(false)
const bulkLoading = ref(false)
const posts = ref([])
const query = ref('')
const status = ref('all')
const platform = ref('')
const total = ref(0)
const selectedIds = ref([])
const pagination = reactive({ page: 1, page_size: 20 })
const platformCatalog = ref([])
const filters = [
  { value: 'all', label: '全部' },
  { value: 'draft', label: '草稿' },
  { value: 'review', label: '待审核' },
  { value: 'scheduled', label: '已排期' },
  { value: 'published', label: '已发布' },
  { value: 'attention', label: '异常' },
]
const batchDialog = ref(false)
const batchAction = ref('schedule')
const scheduledAt = ref('')
const intervalMinutes = ref(0)
const schedulePlatforms = ref([])
const accountMap = reactive({})

const hasFilters = computed(() => Boolean(query.value.trim() || platform.value || status.value !== 'all'))
const allSelected = computed(() => posts.value.length > 0 && posts.value.every(post => selectedHas(post.id)))
const partiallySelected = computed(() => selectedIds.value.length > 0 && !allSelected.value)
const batchTitle = computed(() => ({
  schedule: '批量排期',
  reschedule: '批量改期',
  clone_schedule: '换账号 / 平台重发',
})[batchAction.value] || '批量操作')

function platformLabel(key) {
  return findPlatform(platformCatalog.value, key)?.name || key || '平台'
}

function statusLabel(value) {
  return ({ draft: '草稿', review: '待审核', scheduled: '已排期', publishing: '发布中', published: '已发布', attention: '需处理' })[value] || '草稿'
}

function statusTone(value) {
  return ({ attention: 'danger', published: 'good', review: 'warning', scheduled: 'accent', publishing: 'warning' })[value] || 'neutral'
}

function summary(post) {
  const body = String(post.body || '').replace(/\s+/g, ' ').trim()
  const content = body || `${(post.files || []).length} 个素材`
  return `${content} · 创建人：${post.created_by || '历史未记录'}`
}

function shortDate(value) {
  const text = String(value || '').replace('T', ' ')
  return text.slice(5, 16) || '—'
}

function selectedHas(id) {
  return selectedIds.value.includes(id)
}

function toggleOne(id) {
  selectedIds.value = selectedHas(id)
    ? selectedIds.value.filter(item => item !== id)
    : [...selectedIds.value, id]
}

function toggleAll(checked) {
  selectedIds.value = checked ? posts.value.map(post => post.id) : []
}

function clearSelection() {
  selectedIds.value = []
}

function setStatus(value) {
  status.value = value
  pagination.page = 1
  load()
}

function applyFilters() {
  pagination.page = 1
  load()
}

function handlePageSize() {
  pagination.page = 1
  load()
}

function openPost(post) {
  router.push({ path: '/content', query: { view: 'compose', id: post.id } })
}

async function load() {
  loading.value = true
  try {
    const response = await opsApi.posts({
      q: query.value.trim() || undefined,
      status: status.value || 'all',
      platform: platform.value || undefined,
      page: pagination.page,
      page_size: pagination.page_size,
    })
    posts.value = response.data?.items || []
    total.value = Number(response.data?.total ?? posts.value.length)
    selectedIds.value = selectedIds.value.filter(id => posts.value.some(post => post.id === id))
  } catch (error) {
    ElMessage.error(error.message || '加载内容失败')
  } finally {
    loading.value = false
  }
}

async function loadPlatforms() {
  const response = await publishApi.getPlatforms()
  platformCatalog.value = normalizePlatformCatalog(response.data?.items)
}

function openSchedule(action) {
  batchAction.value = action
  batchDialog.value = true
  const variantPlatforms = new Set()
  selectedPosts.value.forEach(post => (post.variants || []).forEach(variant => {
    const key = resolvePlatformKey(platformCatalog.value, variant.platform)
    if (key) variantPlatforms.add(key)
  }))
  schedulePlatforms.value = action === 'reschedule' ? [] : [...variantPlatforms]
  const next = new Date(Date.now() + 30 * 60 * 1000)
  scheduledAt.value = formatDateTime(next)
  intervalMinutes.value = 0
  for (const key of Object.keys(accountMap)) delete accountMap[key]
  for (const key of schedulePlatforms.value) accountMap[key] = []
}

const selectedPosts = computed(() => posts.value.filter(post => selectedIds.value.includes(post.id)))

function accountsFor(platformKey) {
  const platform = findPlatform(platformCatalog.value, platformKey)
  return accountStore.accounts.filter(account =>
    account.status === '正常'
    && (Number(account.type) === Number(platform?.key) || account.platform === platform?.name)
  )
}

async function submitBatch() {
  if (!scheduledAt.value) {
    ElMessage.warning('请选择排期时间')
    return
  }
  const payload = {
    ids: selectedIds.value,
    action: batchAction.value,
    scheduledAt: scheduledAt.value,
    intervalMinutes: intervalMinutes.value,
  }
  if (batchAction.value !== 'reschedule') {
    if (!schedulePlatforms.value.length) {
      ElMessage.warning('请选择目标平台')
      return
    }
    const missing = schedulePlatforms.value.find(key => !(accountMap[key] || []).length)
    if (missing) {
      ElMessage.warning(`请选择${platformLabel(missing)}发布账号`)
      return
    }
    payload.platforms = schedulePlatforms.value
    payload.accounts = Object.fromEntries(schedulePlatforms.value.map(key => [key, accountMap[key] || []]))
  }
  bulkLoading.value = true
  try {
    const response = await opsApi.postsBulk(payload)
    ElMessage.success(response.msg || '批量操作已完成')
    if (response.data?.errors?.length) {
      ElMessage.warning(response.data.errors.map(item => `#${item.contentId}：${item.msg}`).slice(0, 3).join('；'))
    }
    batchDialog.value = false
    clearSelection()
    await load()
  } catch (error) {
    ElMessage.error(error.message || '批量操作失败')
  } finally {
    bulkLoading.value = false
  }
}

async function runBulk(action) {
  const labels = { copy: '复制', retry: '重试失败项', cancel: '取消未开始任务' }
  try {
    await ElMessageBox.confirm(`确定对已选择的 ${selectedIds.value.length} 条内容执行“${labels[action]}”吗？`, labels[action], {
      confirmButtonText: '执行',
      cancelButtonText: '取消',
      type: action === 'cancel' ? 'warning' : 'info',
    })
  } catch (error) {
    return
  }
  bulkLoading.value = true
  try {
    const response = await opsApi.postsBulk({ ids: selectedIds.value, action })
    ElMessage.success(response.msg || '操作已完成')
    clearSelection()
    await load()
  } catch (error) {
    ElMessage.error(error.message || '批量操作失败')
  } finally {
    bulkLoading.value = false
  }
}

function formatDateTime(date) {
  const pad = value => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:00`
}

onMounted(async () => {
  await Promise.allSettled([
    accountStore.loadAccounts(),
    loadPlatforms(),
  ])
  await load()
})
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;
.library-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 16px; }
.library-toolbar :deep(.el-input) { width: min(320px, 100%); }
.library-toolbar :deep(.el-select) { width: 140px; }
.status-filter { display: flex; align-items: center; gap: 2px; }
.status-filter button { min-height: 32px; padding: 0 10px; color: $text-secondary; border: 0; border-radius: 7px; background: transparent; cursor: pointer; }
.status-filter button:hover { color: $text-primary; background: $bg-color-raised; }
.status-filter button.active { color: $text-primary; background: $paper; box-shadow: inset 0 0 0 1px $border-lighter; }
.bulk-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; padding: 10px 12px; border: 1px solid rgba($primary-color, .2); border-radius: 9px; background: $primary-color-soft; color: $text-secondary; font-size: 12px; }
.bulk-bar strong { color: $primary-color-dark; }
.post-list { overflow: hidden; min-height: 180px; border: 1px solid $border-lighter; border-radius: 14px; background: $paper; }
.list-head, .post-row { display: grid; grid-template-columns: 28px 16px minmax(220px, 1fr) minmax(150px, .7fr) 80px 78px 16px; align-items: center; gap: 12px; padding: 0 18px; }
.list-head { min-height: 38px; color: $text-placeholder; border-bottom: 1px solid $border-lighter; background: $bg-color-raised; font-size: 11px; }
.list-head span:nth-child(2) { grid-column: 2 / 4; }
.post-row { width: 100%; min-height: 68px; color: inherit; border-bottom: 1px solid $border-lighter; text-align: left; cursor: pointer; transition: background-color $duration-base $ease-out; }
.post-row:last-child { border-bottom: 0; }
.post-row:hover, .post-row.selected { background: $bg-color-raised; }
.lifecycle { position: relative; align-self: stretch; }
.lifecycle::before { position: absolute; top: 10px; bottom: 10px; left: 5px; width: 1px; background: $border-light; content: ''; }
.lifecycle-dot { position: absolute; top: 50%; left: 2px; width: 7px; height: 7px; border: 1px solid $paper; border-radius: 50%; background: $ink-300; transform: translateY(-50%); }
.lifecycle-dot.is-good { background: $success-color; }
.lifecycle-dot.is-warning { background: $warning-color; }
.lifecycle-dot.is-danger { background: $danger-color; }
.lifecycle-dot.is-accent { background: $primary-color; }
.post-copy { min-width: 0; display: flex; flex-direction: column; gap: 5px; }
.post-copy strong { overflow: hidden; color: $text-primary; font-size: 14px; font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.post-copy span { overflow: hidden; color: $text-secondary; font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }
.platform-list { display: flex; flex-wrap: wrap; gap: 4px; }
.platform-list span { padding: 2px 6px; color: $text-secondary; border: 1px solid $border-lighter; border-radius: 5px; font-size: 11px; }
.post-status { font-size: 12px; }
.post-status.is-good { color: $success-color; }
.post-status.is-warning { color: $warning-color; }
.post-status.is-danger { color: $danger-color; }
.post-status.is-accent { color: $primary-color; }
.post-date { color: $text-placeholder; font-size: 11px; }
.post-row > .el-icon { color: $text-placeholder; }
.library-empty { display: flex; align-items: center; gap: 16px; padding: 32px 24px; }
.empty-line { width: 44px; height: 1px; background: $primary-color; }
.library-empty div { flex: 1; }
.library-empty strong { font-weight: 500; }
.library-empty p { margin-top: 4px; color: $text-secondary; font-size: 13px; }
.pagination-row { display: flex; align-items: center; justify-content: space-between; margin-top: 14px; color: $text-secondary; font-size: 12px; }
.form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.batch-form :deep(.el-select), .batch-form :deep(.el-date-editor) { width: 100%; }
.form-hint { margin-left: 8px; color: $text-secondary; font-size: 12px; }
.form-hint.danger { color: $danger-color; }
@media (max-width: 900px) {
  .library-toolbar { align-items: stretch; flex-direction: column; }
  .status-filter { overflow-x: auto; }
  .list-head { display: none; }
  .post-row { grid-template-columns: 24px 14px minmax(0, 1fr) 70px 16px; }
  .platform-list, .post-date { display: none; }
  .form-grid { grid-template-columns: 1fr; }
}
</style>
