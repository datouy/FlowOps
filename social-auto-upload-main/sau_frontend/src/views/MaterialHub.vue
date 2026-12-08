<template>
  <div class="material-hub">
    <div class="page-header">
      <div>
        <h1>素材搜索</h1>
        <p class="subtitle">未登录可搜公开图片索引；登录后自动抓取平台实时结果</p>
      </div>
    </div>

    <el-card shadow="never" class="search-card">
      <div class="search-row">
        <el-input
          v-model="keyword"
          placeholder="关键词，例如：漓江"
          clearable
          style="width: 240px"
          @keyup.enter="doSearch"
        />
        <el-button type="primary" :loading="searching" @click="doSearch">搜索</el-button>
        <el-button :loading="loadingLib" @click="loadLibrary">刷新素材库</el-button>
        <span v-if="searching" class="last-run">正在抓取，滚到底为止，量大时可能要几分钟…</span>
        <span v-else-if="lastRun" class="last-run">{{ lastRun }}</span>
      </div>

      <div class="filter-row">
        <span class="filter-label">平台</span>
        <el-checkbox-group v-model="platforms" class="filter-group">
          <el-checkbox v-for="p in platformList" :key="p.key" :value="p.key" :disabled="!p.supported">
            {{ p.name }}
            <el-tag v-if="!p.supported" size="small" type="info" effect="plain">不可搜</el-tag>
            <el-tag v-else-if="p.has_account === false" size="small" type="info" effect="plain">公开可搜</el-tag>
          </el-checkbox>
        </el-checkbox-group>

        <span class="filter-label">格式</span>
        <el-checkbox-group v-model="mediaTypes" class="filter-group">
          <el-checkbox value="video">视频</el-checkbox>
          <el-checkbox value="image">图片</el-checkbox>
        </el-checkbox-group>

        <span class="filter-label">数量</span>
        <el-input-number v-model="limit" :min="0" :max="9999" size="small" controls-position="right" />
        <span class="filter-hint">0 = 不设上限，滚到底</span>
      </div>

      <div v-if="loginRequiredPlatforms.length" class="account-row">
        <span class="filter-label">采集账号</span>
        <div v-for="p in loginRequiredPlatforms" :key="p.key" class="account-picker">
          <span class="account-platform">{{ p.name }}</span>
          <el-select
            v-model="selectedAccounts[p.key]"
            placeholder="选择账号"
            clearable
            filterable
            style="width: 190px"
          >
            <el-option
              v-for="acc in accountsByPlatform(p.key)"
              :key="acc.id"
              :label="accountLabel(acc)"
              :value="Number(acc.id)"
            />
          </el-select>
        </div>
        <span class="filter-hint">未选账号的平台将走公开图片索引（仅图片）</span>
      </div>

      <el-alert
        v-if="unsupportedNote"
        :title="unsupportedNote"
        type="info"
        :closable="false"
        show-icon
        class="note"
      />
      <el-alert
        v-if="errorText"
        :title="errorText"
        type="warning"
        :closable="false"
        show-icon
        class="note"
      />
    </el-card>

    <el-tabs v-model="tab" class="hub-tabs">
      <el-tab-pane name="search">
        <template #label>搜索结果（{{ results.length }}）</template>

        <div class="toolbar">
          <el-checkbox
            :model-value="allSelected"
            :indeterminate="selectedCount > 0 && !allSelected"
            @change="toggleAll"
          >全选</el-checkbox>
          <span class="count">已选 {{ selectedCount }}</span>
          <el-button
            type="primary"
            size="small"
            :disabled="!selectedCount"
            :loading="downloading"
            @click="downloadSelected"
          >下载到素材库</el-button>
          <el-button size="small" :disabled="!selectedCount" @click="selected = []">清空选择</el-button>
        </div>

        <div v-if="!results.length" class="empty">
          还没有结果。输入关键词、勾选平台和格式，点「搜索」。
        </div>

        <div class="grid">
          <div v-for="item in results" :key="itemKey(item)" class="card">
            <label class="pick">
              <el-checkbox :model-value="isSelected(item)" @change="togglePick(item)" />
            </label>
            <div class="cover">
              <img
                v-if="item.cover_url"
                :src="item.cover_url"
                referrerpolicy="no-referrer"
                loading="lazy"
                @error="onCoverError"
              />
              <div v-else class="cover-fallback">{{ item.platform }}</div>
              <span class="badge type">{{ item.media_type === 'video' ? '视频' : '图片' }}</span>
              <span v-if="item.duration_ms" class="badge dur">{{ fmtDuration(item.duration_ms) }}</span>
            </div>
            <div class="body">
              <div class="title" :title="item.title">{{ item.title || '（无标题）' }}</div>
              <div class="meta">
                <span class="platform">{{ platformLabel(item.platform) }}</span>
                <span class="author">{{ item.author || '—' }}</span>
                <span class="like">👍 {{ fmtCount(item.like_count) }}</span>
              </div>
              <div class="actions">
                <a :href="item.page_url" target="_blank" rel="noreferrer">原作品</a>
                <span v-if="item.material_id" class="in-lib">已入库</span>
                <span v-else-if="!item.media_url" class="no-media">无直链</span>
              </div>
            </div>
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane name="library">
        <template #label>素材库（{{ libraryTotal }}）</template>

        <div class="toolbar">
          <el-input
            v-model="libKeyword"
            placeholder="按关键词过滤"
            clearable
            style="width: 200px"
            @input="reloadLibrary"
          />
          <el-select v-model="libPlatforms" multiple placeholder="全部平台" style="width: 200px" @change="reloadLibrary">
            <el-option v-for="p in platformList" :key="p.key" :label="p.name" :value="p.key" />
          </el-select>
          <el-select v-model="libMediaTypes" multiple placeholder="全部格式" style="width: 160px" @change="reloadLibrary">
            <el-option label="视频" value="video" />
            <el-option label="图片" value="image" />
          </el-select>
          <span class="count">共 {{ libraryTotal }} 条</span>
        </div>

        <div v-if="!library.length" class="empty">库里还没有采集结果。</div>

        <el-table :data="library" style="width: 100%">
          <el-table-column label="平台" width="100">
            <template #default="scope">{{ platformLabel(scope.row.platform) }}</template>
          </el-table-column>
          <el-table-column label="格式" width="80">
            <template #default="scope">
              <el-tag size="small" :type="scope.row.media_type === 'video' ? 'warning' : 'success'">
                {{ scope.row.media_type === 'video' ? '视频' : '图片' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="title" label="标题" show-overflow-tooltip />
          <el-table-column prop="author" label="作者" width="140" show-overflow-tooltip />
          <el-table-column label="点赞" width="90">
            <template #default="scope">{{ fmtCount(scope.row.like_count) }}</template>
          </el-table-column>
          <el-table-column label="状态" width="100">
            <template #default="scope">
              <el-tag v-if="scope.row.material_id" size="small" type="success">已入库</el-tag>
              <span v-else>—</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="200">
            <template #default="scope">
              <a :href="scope.row.page_url" target="_blank" rel="noreferrer" class="table-link">原作品</a>
              <el-button
                v-if="!scope.row.material_id"
                size="small"
                @click="downloadOne(scope.row)"
              >下载</el-button>
            </template>
          </el-table-column>
        </el-table>

        <el-pagination
          v-if="libraryTotal > libPageSize"
          class="lib-pager"
          layout="total, prev, pager, next"
          :total="libraryTotal"
          :page-size="libPageSize"
          :current-page="libPage"
          @current-change="onLibPageChange"
        />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { hubApi } from '@/api/hub'
import { useAccountStore } from '@/stores/account'
import { waitForTask } from '@/api/task'

const tab = ref('search')
const keyword = ref('漓江')
const limit = ref(0)
const platforms = ref(['douyin', 'xiaohongshu'])
const mediaTypes = ref(['video', 'image'])
const platformList = ref([])
const searching = ref(false)
const loadingLib = ref(false)
const downloading = ref(false)
const results = ref([])
const library = ref([])
const libraryTotal = ref(0)
const libPage = ref(1)
const libPageSize = ref(50)
const selected = ref([])
const errors = ref({})
const skipped = ref({})
const lastRun = ref('')

const accountStore = useAccountStore()
const selectedAccounts = ref({})

// hub 平台 key -> 账号平台 type（与 account_store.PLATFORMS 对齐）
const HUB_ACCOUNT_TYPE = { douyin: 3, xiaohongshu: 1, kuaishou: 4, weibo: 5, tencent: 2 }

const libKeyword = ref('')
const libPlatforms = ref([])
const libMediaTypes = ref([])

const unsupportedNote = computed(() => {
  const notes = Object.entries(skipped.value).map(([key, why]) => {
    const name = platformLabel(key)
    return `${name}：${why}`
  })
  return notes.join('；')
})

const errorText = computed(() => {
  const rows = Object.entries(errors.value).map(([key, why]) => `${platformLabel(key)}：${why}`)
  return rows.join('；')
})

const selectedCount = computed(() => selected.value.length)
const allSelected = computed(() => results.value.length > 0 && selected.value.length === results.value.length)

const loginRequiredPlatforms = computed(() =>
  platformList.value.filter((p) => p.supported && p.need_login)
)

function accountsByPlatform(key) {
  const type = HUB_ACCOUNT_TYPE[key]
  if (!type) return []
  return accountStore.accounts.filter((acc) => Number(acc.type) === type)
}

function accountLabel(acc) {
  return acc.name || acc.identity || `账号 ${acc.id}`
}

function platformLabel(key) {
  const found = platformList.value.find((p) => p.key === key)
  if (found) return found.name
  const fallback = { douyin: '抖音', xiaohongshu: '小红书', weibo: '微博', kuaishou: '快手', tencent: '视频号' }
  return fallback[key] || key
}

function fmtCount(value) {
  const n = Number(value) || 0
  if (n >= 100000000) return `${(n / 100000000).toFixed(1)}亿`
  if (n >= 10000) return `${(n / 10000).toFixed(1)}万`
  return String(n)
}

function fmtDuration(ms) {
  const total = Math.round((Number(ms) || 0) / 1000)
  const m = Math.floor(total / 60)
  const s = total % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

function itemKey(item) {
  return `${item.platform}:${item.item_id}`
}

function isSelected(item) {
  return selected.value.some((row) => itemKey(row) === itemKey(item))
}

function togglePick(item) {
  if (isSelected(item)) {
    selected.value = selected.value.filter((row) => itemKey(row) !== itemKey(item))
  } else {
    selected.value = [...selected.value, { platform: item.platform, item_id: item.item_id }]
  }
}

function toggleAll(value) {
  selected.value = value ? results.value.map((row) => ({ platform: row.platform, item_id: row.item_id })) : []
}

function onCoverError(event) {
  event.target.style.visibility = 'hidden'
}

async function loadPlatforms() {
  try {
    // 响应拦截器已经把 axios response 解包成 { code, data, msg }
    const res = await hubApi.platforms()
    const payload = res.data || {}
    platformList.value = Object.entries(payload).map(([key, meta]) => ({ key, ...meta }))
  } catch (err) {
    ElMessage.error(`读取平台能力失败：${err.message || err}`)
  }
}

async function doSearch() {
  const kw = String(keyword.value || '').trim()
  if (!kw) {
    ElMessage.warning('先输入关键词')
    return
  }
  if (!platforms.value.length) {
    ElMessage.warning('至少选择一个平台')
    return
  }
  searching.value = true
  selected.value = []
  errors.value = {}
  skipped.value = {}
  try {
    const accounts = {}
    loginRequiredPlatforms.value.forEach((p) => {
      if (!platforms.value.includes(p.key)) return
      const id = selectedAccounts.value[p.key]
      if (id) accounts[p.key] = Number(id)
    })
    const payload = { keyword: kw, platforms: platforms.value, limit: limit.value }
    if (mediaTypes.value.length) payload.mediaTypes = mediaTypes.value
    if (Object.keys(accounts).length) payload.accounts = accounts
    const started = Date.now()
    const res = await hubApi.search(payload)
    const taskId = res.data?.taskId
    if (!taskId) throw new Error('后台没有返回任务 ID')
    const body = await waitForTask(taskId, {
      timeout: 900000,
      onUpdate: (task) => {
        if (task && typeof task.progress === 'number') {
          lastRun.value = `正在采集 ${task.progress}%`
        }
      }
    })
    results.value = body.items || []
    errors.value = body.errors || {}
    skipped.value = body.skipped || {}
    const secs = Math.round((Date.now() - started) / 1000)
    lastRun.value = `最近一次：${new Date().toLocaleTimeString()} · ${results.value.length} 条 · ${secs}s`
    if (results.value.length) {
      ElMessage.success(`抓到 ${results.value.length} 条（${secs}s）`)
      libPage.value = 1
      loadLibrary()
    } else {
      ElMessage.warning('没有搜到结果，看看下面的提示')
    }
  } catch (err) {
    const msg = err?.response?.data?.msg || err.message || err
    ElMessage.error(`搜索失败：${msg}`)
  } finally {
    searching.value = false
  }
}

async function loadLibrary() {
  loadingLib.value = true
  try {
    const params = {
      limit: libPageSize.value,
      offset: (libPage.value - 1) * libPageSize.value
    }
    if (libKeyword.value) params.keyword = libKeyword.value
    if (libPlatforms.value.length) params.platforms = libPlatforms.value.join(',')
    if (libMediaTypes.value.length) params.mediaTypes = libMediaTypes.value.join(',')
    const res = await hubApi.items(params)
    library.value = res.data || []
    libraryTotal.value = Number(res.total) || library.value.length
  } catch (err) {
    ElMessage.error(`读取素材库失败：${err.message || err}`)
  } finally {
    loadingLib.value = false
  }
}

function reloadLibrary() {
  libPage.value = 1
  loadLibrary()
}

function onLibPageChange(page) {
  libPage.value = page
  loadLibrary()
}

async function downloadSelected() {
  const groups = {}
  selected.value.forEach((row) => {
    groups[row.platform] = groups[row.platform] || []
    groups[row.platform].push(row.item_id)
  })
  downloading.value = true
  let ok = 0
  let failed = 0
  try {
    for (const [platform, ids] of Object.entries(groups)) {
      const res = await hubApi.download({ platform, itemIds: ids })
      const body = res.data || {}
      ok += (body.done || []).length
      failed += (body.failed || []).length
      ;(body.failed || []).forEach((row) => console.warn('下载失败', row))
    }
    if (ok) ElMessage.success(`已入库 ${ok} 个文件，去「素材管理」就能看到`)
    if (failed) ElMessage.warning(`有 ${failed} 个失败，详情见控制台`)
    selected.value = []
    await loadLibrary()
  } catch (err) {
    ElMessage.error(`下载失败：${err.message || err}`)
  } finally {
    downloading.value = false
  }
}

async function downloadOne(row) {
  try {
    const res = await hubApi.download({ platform: row.platform, itemIds: [row.item_id] })
    const body = res.data || {}
    if ((body.done || []).length) {
      ElMessage.success('已入库')
      await loadLibrary()
    } else {
      ElMessage.warning('下载失败，详情见控制台')
      console.warn(body.failed)
    }
  } catch (err) {
    ElMessage.error(`下载失败：${err.message || err}`)
  }
}

onMounted(async () => {
  await loadPlatforms()
  await accountStore.loadAccounts()
  await loadLibrary()
})
</script>

<style scoped>
.material-hub {
  padding: 4px 4px 32px;
}
.page-header h1 {
  margin: 0 0 4px;
  font-size: 22px;
}
.subtitle {
  margin: 0 0 16px;
  color: #8a8f99;
  font-size: 13px;
}
.search-card {
  margin-bottom: 12px;
}
.search-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.last-run {
  color: #8a8f99;
  font-size: 12px;
}
.filter-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 14px;
}
.filter-label {
  color: #5c6270;
  font-size: 13px;
}
.filter-hint {
  color: #9aa0aa;
  font-size: 12px;
}
.account-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 12px;
}
.account-picker {
  display: flex;
  align-items: center;
  gap: 6px;
}
.account-platform {
  color: #5c6270;
  font-size: 13px;
}
.lib-pager {
  margin-top: 14px;
  justify-content: flex-end;
}
.filter-group {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-right: 8px;
}
.note {
  margin-top: 12px;
}
.hub-tabs {
  margin-top: 4px;
}
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}
.count {
  color: #8a8f99;
  font-size: 13px;
}
.empty {
  padding: 48px 0;
  text-align: center;
  color: #9aa0aa;
}
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 14px;
}
.card {
  position: relative;
  border: 1px solid #eceef2;
  border-radius: 10px;
  overflow: hidden;
  background: #fff;
  transition: box-shadow 0.18s ease;
}
.card:hover {
  box-shadow: 0 6px 18px rgba(20, 24, 35, 0.08);
}
.pick {
  position: absolute;
  top: 6px;
  left: 8px;
  z-index: 2;
  background: rgba(255, 255, 255, 0.9);
  border-radius: 6px;
  padding: 0 4px;
}
.cover {
  position: relative;
  aspect-ratio: 3 / 4;
  background: #f4f5f7;
}
.cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.cover-fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  color: #b9bec7;
  font-size: 13px;
}
.badge {
  position: absolute;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  color: #fff;
}
.badge.type {
  top: 8px;
  right: 8px;
  background: rgba(20, 24, 35, 0.66);
}
.badge.dur {
  bottom: 8px;
  right: 8px;
  background: rgba(20, 24, 35, 0.55);
}
.body {
  padding: 8px 10px 10px;
}
.title {
  font-size: 13px;
  line-height: 1.4;
  height: 2.8em;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  color: #8a8f99;
  font-size: 12px;
}
.meta .platform {
  color: #3a3f4b;
  font-weight: 500;
}
.meta .author {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  font-size: 12px;
}
.actions a,
.table-link {
  color: #2f6bff;
  text-decoration: none;
}
.in-lib {
  color: #16a34a;
}
.no-media {
  color: #c9ccd3;
}
.table-link {
  margin-right: 12px;
}
</style>
