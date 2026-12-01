<template>
  <div class="comment-page">
    <div v-if="!embedded" class="page-head">
      <div>
        <h2>评论运营</h2>
        <p class="sub">评论同步 · 回复 · 点赞 · 删除 · 置顶</p>
      </div>
      <div class="head-actions">
        <el-tag v-if="lastSyncText" type="info" effect="plain" round>{{ lastSyncText }}</el-tag>
        <el-button :loading="loading" @click="loadComments">刷新</el-button>
        <el-button :loading="syncing" type="primary" @click="runSync">同步评论</el-button>
      </div>
    </div>

    <el-alert
      v-if="!embedded && !hasComments && !loading"
      title="还没有评论"
      type="info"
      show-icon
      :closable="false"
      style="margin-bottom: 14px"
    />

    <el-card shadow="never" class="panel-card">
      <div class="filter-row">
        <el-select v-model="filters.platform" clearable placeholder="全部平台" @change="loadComments">
          <el-option v-for="item in platforms" :key="item" :label="item" :value="item" />
        </el-select>
        <el-select v-model="filters.account" clearable filterable placeholder="全部账号" @change="loadComments">
          <el-option v-for="item in accounts" :key="item" :label="item" :value="item" />
        </el-select>
        <el-input
          v-model="filters.keyword"
          clearable
          placeholder="搜索评论内容 / 作者"
          style="max-width: 260px"
          @keyup.enter="loadComments"
        />
        <el-select v-model="filters.intent_level" clearable placeholder="商机识别" @change="loadComments">
          <el-option label="高意向" value="high" />
          <el-option label="普通咨询" value="medium" />
          <el-option label="一般互动" value="low" />
        </el-select>
        <el-select v-model="filters.risk_level" clearable placeholder="风险识别" @change="loadComments">
          <el-option label="负面评论" value="negative" />
          <el-option label="正常" value="normal" />
        </el-select>
        <el-select v-model="filters.processing_status" clearable placeholder="处理状态" @change="loadComments">
          <el-option label="未处理" value="pending" />
          <el-option label="已回复" value="replied" />
          <el-option label="已处理" value="handled" />
          <el-option label="已转线索" value="converted" />
        </el-select>
        <el-button @click="loadComments">查询</el-button>
        <el-button v-if="embedded" type="primary" :loading="syncing" @click="runSync">同步</el-button>
      </div>

      <div v-if="selectedIds.length" class="batch-bar">
        <span>已选择 <strong>{{ selectedIds.length }}</strong> 条评论</span>
        <el-button size="small" type="primary" plain @click="openBatchReply">批量回复</el-button>
        <el-button size="small" @click="batchAction('like', { liked: true })">批量点赞</el-button>
        <el-button size="small" @click="batchAction('mark_handled')">标记已处理</el-button>
        <el-button size="small" type="success" plain @click="batchAction('convert_to_lead')">转为线索</el-button>
        <el-button size="small" text @click="clearSelection">取消选择</el-button>
      </div>

      <el-table ref="commentTable" :data="comments" v-loading="loading" style="width: 100%" stripe row-key="id" @selection-change="handleSelectionChange">
        <el-table-column type="selection" width="44" />
        <el-table-column label="平台" width="88">
          <template #default="s">
            <el-tag size="small" effect="plain">{{ s.row.platform || '—' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="账号" width="130" prop="account" show-overflow-tooltip />
        <el-table-column label="作品" width="150" show-overflow-tooltip>
          <template #default="s">{{ s.row.source_title || '—' }}</template>
        </el-table-column>
        <el-table-column label="作者" width="120" prop="author" show-overflow-tooltip />
        <el-table-column label="评论内容" min-width="240">
          <template #default="s">
            <div class="comment-content">{{ s.row.content || '—' }}</div>
            <div class="insight-row">
              <el-tag size="small" :type="commentIntentTone(s.row.intent_level)" effect="plain">
                {{ commentIntentText(s.row.intent_level) }}
              </el-tag>
              <el-tag v-if="s.row.risk_level === 'negative'" size="small" type="danger" effect="dark">负面风险</el-tag>
              <span v-if="s.row.classification_reason" class="insight-reason">{{ s.row.classification_reason }}</span>
            </div>
            <div v-if="s.row.reply_text" class="comment-replied">
              已回复：{{ s.row.reply_text }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="互动" width="120">
          <template #default="s">
            <span class="metric">赞 {{ s.row.like_count || 0 }}</span>
            <span class="metric">回 {{ s.row.reply_count || 0 }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="130">
          <template #default="s">
            <el-tag v-if="s.row.processing_status === 'converted'" size="small" type="success" effect="dark">已转线索</el-tag>
            <el-tag v-else-if="s.row.processing_status === 'handled'" size="small" type="success" effect="plain">已处理</el-tag>
            <el-tag v-else-if="s.row.replied_at" size="small" type="info" effect="plain">已回复</el-tag>
            <span v-else class="muted">未处理</span>
            <div v-if="s.row.pinned" class="status-sub">已置顶</div>
            <div v-else-if="s.row.liked" class="status-sub">已点赞</div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="280" fixed="right">
          <template #default="s">
            <el-button link type="primary" size="small" @click="openReply(s.row)">回复</el-button>
            <el-button
              v-if="s.row.processing_status !== 'converted'"
              link
              type="success"
              size="small"
              @click="convertComment(s.row)"
            >转线索</el-button>
            <el-button
              link
              :type="s.row.liked ? 'success' : 'default'"
              size="small"
              @click="toggleLike(s.row)"
            >
              {{ s.row.liked ? '取消赞' : '点赞' }}
            </el-button>
            <el-button
              link
              :type="s.row.pinned ? 'warning' : 'default'"
              size="small"
              @click="togglePin(s.row)"
            >
              {{ s.row.pinned ? '取消置顶' : '置顶' }}
            </el-button>
            <el-button link type="danger" size="small" @click="removeComment(s.row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无评论" :image-size="60" />
        </template>
      </el-table>
      <div v-if="commentPagination.has_next" class="load-more-wrap">
        <el-button size="small" text :loading="loadingMore" @click="loadMoreComments">加载更多评论</el-button>
      </div>
    </el-card>

    <el-dialog v-model="replyDialog" title="回复评论" width="520px">
      <div v-if="replyTarget" class="reply-preview">
        <div class="reply-preview-author">{{ replyTarget.author || '未知作者' }}</div>
        <div class="reply-preview-content">{{ replyTarget.content }}</div>
      </div>
      <el-input
        v-model="replyText"
        type="textarea"
        :rows="4"
        maxlength="500"
        show-word-limit
        placeholder="输入回复内容，将直接发送到平台评论区"
      />
      <template #footer>
        <el-button @click="replyDialog = false">取消</el-button>
        <el-button type="primary" :loading="replying" @click="submitReply">发送回复</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="batchReplyDialog" title="批量回复评论" width="560px">
      <p class="dialog-hint">将向已选择的 {{ selectedIds.length }} 条评论发送同一段回复。可使用 {author} 称呼评论作者。</p>
      <el-input
        v-model="batchReplyText"
        type="textarea"
        :rows="5"
        maxlength="500"
        show-word-limit
        placeholder="例如：{author} 你好，已私信你详细资料，请注意查看。"
      />
      <template #footer>
        <el-button @click="batchReplyDialog = false">取消</el-button>
        <el-button type="primary" :loading="batchReplying" @click="submitBatchReply">发送并更新状态</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
defineProps({ embedded: Boolean })
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { commentApi } from '@/api/comment'
import { waitForTask } from '@/api/task'

const comments = ref([])
const commentTable = ref(null)
const selectedIds = ref([])
const capabilities = ref([])
const loading = ref(false)
const syncing = ref(false)
const loadingMore = ref(false)
const lastSyncText = ref('')
const commentPagination = ref({ page: 1, page_size: 50, total: 0, pages: 0, has_next: false })

const filters = ref({
  platform: '',
  account: '',
  keyword: '',
  intent_level: '',
  risk_level: '',
  processing_status: '',
})

const replyDialog = ref(false)
const replyTarget = ref(null)
const replyText = ref('')
const replying = ref(false)
const batchReplyDialog = ref(false)
const batchReplyText = ref('')
const batchReplying = ref(false)

const platforms = computed(() => {
  const names = new Set()
  comments.value.forEach(item => item.platform && names.add(item.platform))
  capabilities.value.forEach(item => item.supported && names.add(item.name))
  return Array.from(names)
})

const accounts = computed(() => {
  const names = new Set()
  comments.value.forEach(item => item.account && names.add(item.account))
  return Array.from(names)
})

const hasComments = computed(() => comments.value.length > 0)

async function loadComments() {
  loading.value = true
  try {
    const params = {}
    if (filters.value.platform) params.platform = filters.value.platform
    if (filters.value.account) params.account = filters.value.account
    if (filters.value.keyword.trim()) params.q = filters.value.keyword.trim()
    if (filters.value.intent_level) params.intent_level = filters.value.intent_level
    if (filters.value.risk_level) params.risk_level = filters.value.risk_level
    if (filters.value.processing_status) params.processing_status = filters.value.processing_status
    params.page = 1
    params.page_size = commentPagination.value.page_size || 50
    const res = await commentApi.list(params)
    const data = res.data || {}
    comments.value = data.items || []
    selectedIds.value = []
    commentPagination.value = data.pagination || commentPagination.value
    if (Array.isArray(data.capabilities)) {
      capabilities.value = data.capabilities
    }
  } catch (error) {
    console.warn('加载评论失败:', error)
  } finally {
    loading.value = false
  }
}

async function loadMoreComments() {
  if (loadingMore.value || !commentPagination.value.has_next) return
  loadingMore.value = true
  try {
    const params = {
      page: commentPagination.value.page + 1,
      page_size: commentPagination.value.page_size
    }
    if (filters.value.platform) params.platform = filters.value.platform
    if (filters.value.account) params.account = filters.value.account
    if (filters.value.keyword.trim()) params.q = filters.value.keyword.trim()
    if (filters.value.intent_level) params.intent_level = filters.value.intent_level
    if (filters.value.risk_level) params.risk_level = filters.value.risk_level
    if (filters.value.processing_status) params.processing_status = filters.value.processing_status
    const res = await commentApi.list(params)
    const data = res.data || {}
    const known = new Set(comments.value.map(item => item.id))
    comments.value.push(...(data.items || []).filter(item => !known.has(item.id)))
    commentPagination.value = data.pagination || commentPagination.value
  } catch (error) {
    ElMessage.error(error.message || '加载更多评论失败')
  } finally {
    loadingMore.value = false
  }
}

async function loadStatus() {
  try {
    const res = await commentApi.status()
    const data = res.data || {}
    if (data.last_run_at) {
      lastSyncText.value = `上次同步 ${data.last_run_at}`
    }
  } catch (error) {
    console.warn('读取评论同步状态失败:', error)
  }
}

async function runSync() {
  syncing.value = true
  try {
    const res = await commentApi.sync()
    const data = await waitForTask(res.data)
    const count = data?.synced || 0
    ElMessage.success(`同步完成，新增 ${count} 条评论`)
    await loadComments()
    await loadStatus()
  } catch (error) {
    console.warn('评论同步失败:', error)
  } finally {
    syncing.value = false
  }
}

function openReply(row) {
  replyTarget.value = row
  replyText.value = row.reply_text || ''
  replyDialog.value = true
}

async function submitReply() {
  const text = replyText.value.trim()
  if (!text) {
    ElMessage.warning('回复内容不能为空')
    return
  }
  replying.value = true
  try {
    await commentApi.reply(replyTarget.value.id, text)
    ElMessage.success('回复已发送')
    replyDialog.value = false
    await loadComments()
  } catch (error) {
    console.warn('回复评论失败:', error)
  } finally {
    replying.value = false
  }
}

function handleSelectionChange(rows) {
  selectedIds.value = rows.map(row => row.id)
}

function clearSelection() {
  selectedIds.value = []
  commentTable.value?.clearSelection()
}

function openBatchReply() {
  batchReplyText.value = ''
  batchReplyDialog.value = true
}

async function submitBatchReply() {
  const text = batchReplyText.value.trim()
  if (!text) {
    ElMessage.warning('批量回复内容不能为空')
    return
  }
  batchReplying.value = true
  try {
    const response = await commentApi.batch({ ids: selectedIds.value, action: 'reply', text })
    ElMessage.success(response.msg || '批量回复已完成')
    batchReplyDialog.value = false
    await loadComments()
  } catch (error) {
    ElMessage.error(error.message || '批量回复失败')
  } finally {
    batchReplying.value = false
  }
}

async function batchAction(action, payload = {}) {
  if (!selectedIds.value.length) return
  const labels = { like: '批量点赞', mark_handled: '标记已处理', convert_to_lead: '转为线索' }
  try {
    await ElMessageBox.confirm(`确定对已选择的 ${selectedIds.value.length} 条评论执行“${labels[action] || action}”吗？`, labels[action] || '批量操作', {
      confirmButtonText: '执行',
      cancelButtonText: '取消',
    })
  } catch (error) {
    return
  }
  try {
    const response = await commentApi.batch({ ids: selectedIds.value, action, ...payload })
    ElMessage.success(response.msg || '批量操作已完成')
    await loadComments()
  } catch (error) {
    ElMessage.error(error.message || '批量操作失败')
  }
}

async function convertComment(row) {
  try {
    await ElMessageBox.confirm('将创建客户线索，并默认安排 2 小时内跟进。', '评论转线索', {
      confirmButtonText: '转为线索',
      cancelButtonText: '取消',
    })
  } catch (error) {
    return
  }
  try {
    const response = await commentApi.convertToLead(row.id, {})
    ElMessage.success(response.msg || '已转为线索')
    await loadComments()
  } catch (error) {
    ElMessage.error(error.message || '评论转线索失败')
  }
}

function commentIntentText(level) {
  return ({ high: '高意向商机', medium: '普通咨询', low: '一般互动' })[level] || '待识别'
}

function commentIntentTone(level) {
  return ({ high: 'danger', medium: 'warning', low: 'info' })[level] || 'info'
}

async function toggleLike(row) {
  try {
    await commentApi.like(row.id, !row.liked)
    ElMessage.success(row.liked ? '已取消点赞' : '已点赞')
    await loadComments()
  } catch (error) {
    console.warn('点赞操作失败:', error)
  }
}

async function togglePin(row) {
  try {
    await commentApi.pin(row.id, !row.pinned)
    ElMessage.success(row.pinned ? '已取消置顶' : '评论已置顶')
    await loadComments()
  } catch (error) {
    console.warn('置顶操作失败:', error)
  }
}

async function removeComment(row) {
  try {
    await ElMessageBox.confirm(
      `确定删除「${(row.content || '').slice(0, 20)}」这条评论吗？删除后平台上不可恢复。`,
      '删除评论',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
  } catch (error) {
    return
  }
  try {
    await commentApi.remove(row.id)
    ElMessage.success('评论已删除')
    await loadComments()
  } catch (error) {
    console.warn('删除评论失败:', error)
  }
}

onMounted(async () => {
  await loadComments()
  await loadStatus()
})
</script>

<style scoped>
.comment-page { padding: 6px 2px 20px; }
.page-head {
  display: flex; align-items: flex-start; justify-content: space-between;
  gap: 16px; margin-bottom: 14px;
}
.page-head h2 { margin: 0 0 4px; font-size: 20px; }
.page-head .sub { margin: 0; color: #909399; font-size: 13px; }
.head-actions { display: flex; align-items: center; gap: 8px; }
.panel-card { border-radius: 8px; }
.filter-row { display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; }
.batch-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; padding: 10px 12px; border: 1px solid #d9ecff; border-radius: 7px; background: #f4f9ff; color: #606266; font-size: 13px; }
.batch-bar strong { color: #409eff; }
.comment-content { line-height: 1.5; word-break: break-word; }
.insight-row { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; margin-top: 5px; }
.insight-reason { color: #909399; font-size: 11px; }
.status-sub { margin-top: 3px; color: #909399; font-size: 11px; }
.dialog-hint { margin-bottom: 12px; color: #909399; font-size: 13px; line-height: 1.6; }
.comment-replied {
  margin-top: 4px; font-size: 12px; color: #67c23a;
  background: #f0f9eb; padding: 3px 6px; border-radius: 4px;
}
.metric { margin-right: 8px; font-size: 12px; color: #909399; }
.muted { color: #c0c4cc; font-size: 12px; }
.reply-preview {
  margin-bottom: 12px; padding: 10px 12px; background: #f5f7fa; border-radius: 6px;
}
.reply-preview-author { font-weight: 600; margin-bottom: 4px; font-size: 13px; }
.reply-preview-content { color: #606266; font-size: 13px; line-height: 1.5; }
</style>
