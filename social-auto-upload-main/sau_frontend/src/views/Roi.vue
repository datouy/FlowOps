<template>
  <div class="roi-page">
    <div v-if="!embedded" class="page-head">
      <div><h2>营销活动</h2><p class="sub">活动目标、参与内容、线索、成交与投入产出归因</p></div>
      <div class="head-actions">
        <el-button @click="load" :loading="loading">刷新</el-button>
        <el-button @click="doExport('csv')">导出CSV</el-button>
        <el-button @click="doExport('xlsx')">导出 Excel</el-button>
        <el-button type="primary" @click="push" :loading="pushing">推送日报</el-button>
      </div>
    </div>

    <el-card shadow="never">
      <template #header><span>新建活动</span></template>
      <el-form inline>
        <el-form-item label="名称"><el-input v-model="form.name" placeholder="如 双11-抖音-测品" /></el-form-item>
        <el-form-item label="预算"><el-input-number v-model="form.budget" :min="0" /></el-form-item>
        <el-form-item label="目标"><el-input v-model="form.goal" placeholder="如 获取 100 条有效线索" /></el-form-item>
        <el-button type="primary" @click="create">创建</el-button>
      </el-form>
    </el-card>

    <el-card shadow="never" style="margin-top:14px">
      <el-table :data="rows" v-loading="loading" empty-text="还没有活动，先在上方新建一个活动">
        <el-table-column prop="name" label="活动" min-width="140" show-overflow-tooltip />
        <el-table-column prop="goal" label="目标" min-width="140" show-overflow-tooltip />
        <el-table-column prop="budget" label="预算" width="100" />
        <el-table-column prop="contentCount" label="内容" width="70" />
        <el-table-column prop="leads" label="线索" width="70" />
        <el-table-column prop="dealAmount" label="成交额" width="110" />
        <el-table-column label="投入产出比" width="100">
          <template #default="s">
            <span v-if="s.row.roi != null" :class="s.row.roi >= 0 ? 'roi-pos' : 'roi-neg'">{{ s.row.roi }}</span>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="s"><el-tag size="small" :type="statusType(s.row.status)">{{ campaignStatusLabel(s.row.status) }}</el-tag></template>
        </el-table-column>
        <el-table-column label="操作" width="240" fixed="right">
          <template #default="s">
            <el-button size="small" @click="openLink(s.row)">关联内容</el-button>
            <el-button size="small" type="primary" plain @click="openEdit(s.row)">详情/复盘</el-button>
            <el-button size="small" type="success" plain @click="openDeal(s.row)">记成交</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="editDialog" :title="`活动：${editForm.name}`" width="min(620px, calc(100vw - 32px))">
      <el-form label-position="top">
        <el-form-item label="活动目标"><el-input v-model="editForm.goal" /></el-form-item>
        <el-form-item label="主链接"><el-input v-model="editForm.mainLink" placeholder="投放落地页/表单链接" /></el-form-item>
        <el-form-item label="状态">
          <el-select v-model="editForm.status" style="width:100%">
            <el-option label="进行中" value="active" /><el-option label="已结束" value="ended" /><el-option label="草稿" value="draft" />
          </el-select>
        </el-form-item>
        <el-form-item label="参与内容（已关联）">
          <div class="linked">
            <el-tag v-for="c in editForm.contents" :key="c.id" size="small" style="margin:2px">{{ c.title }}</el-tag>
            <span v-if="!editForm.contents?.length" class="muted">尚未关联内容</span>
          </div>
        </el-form-item>
        <el-form-item label="活动复盘"><el-input v-model="editForm.review" type="textarea" :rows="4" placeholder="复盘结论、改进点、下轮计划" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveEdit">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="linkDialog" title="关联内容" width="min(520px, calc(100vw - 32px))">
      <el-select v-model="linkIds" multiple filterable placeholder="选择内容" style="width:100%">
        <el-option v-for="c in contents" :key="c.id" :label="c.title" :value="c.id" />
      </el-select>
      <template #footer>
        <el-button @click="linkDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveLink">关联</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="dealDialog" title="记录成交" width="min(480px, calc(100vw - 32px))">
      <el-form label-position="top">
        <el-form-item label="成交线索">
          <el-select v-model="dealForm.contactId" filterable remote :remote-method="searchContacts" :loading="contactLoading" placeholder="搜索联系人" style="width:100%">
            <el-option v-for="contact in contacts" :key="contact.id" :label="contactLabel(contact)" :value="contact.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="成交金额">
          <el-input-number v-model="dealForm.amount" :min="0" controls-position="right" style="width:100%" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dealDialog = false">取消</el-button>
        <el-button type="primary" :loading="dealSaving" @click="saveDeal">记录成交</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
defineProps({ embedded: Boolean })
import { ref, onMounted } from 'vue'
import { opsApi } from '@/api/ops'
import { campaignApi } from '@/api/growth'
import { dmApi } from '@/api/dm'
import { API_BASE, withToken } from '@/config'
import { campaignStatusLabel } from '@/utils/chineseLabels'

const loading = ref(false)
const pushing = ref(false)
const rows = ref([])
const contents = ref([])
const form = ref({ name: '', budget: 0, goal: '' })
const editDialog = ref(false)
const linkDialog = ref(false)
const saving = ref(false)
const editForm = ref({ id: null, name: '', goal: '', mainLink: '', status: 'active', review: '', contents: [] })
const linkIds = ref([])
const linkTarget = ref(null)
const dealDialog = ref(false)
const dealSaving = ref(false)
const contactLoading = ref(false)
const contacts = ref([])
const dealForm = ref({ campaignId: null, contactId: null, amount: 0 })

function statusType(s) {
  return { active: 'success', ended: 'info', draft: 'warning' }[s] || 'info'
}

async function load() {
  loading.value = true
  try {
    const r = await campaignApi.list()
    rows.value = r.data || []
    const rc = await opsApi.contents()
    contents.value = rc.data || []
  } catch (e) { console.error(e) } finally { loading.value = false }
}

async function create() {
  if (!form.value.name.trim()) return ElMessage.warning('请填写活动名称')
  await campaignApi.create(form.value)
  ElMessage.success('已创建')
  form.value = { name: '', budget: 0, goal: '' }
  load()
}

function openEdit(row) {
  editForm.value = { id: row.id, name: row.name, goal: row.goal || '', mainLink: row.mainLink || '', status: row.status || 'active', review: row.review || '', contents: row.contents || [] }
  editDialog.value = true
}

async function saveEdit() {
  saving.value = true
  try {
    await campaignApi.update(editForm.value.id, editForm.value)
    ElMessage.success('已保存')
    editDialog.value = false
    load()
  } finally { saving.value = false }
}

function openLink(row) {
  linkTarget.value = row
  linkIds.value = (row.contents || []).map(c => c.id)
  linkDialog.value = true
}

async function saveLink() {
  saving.value = true
  try {
    await campaignApi.linkContents(linkTarget.value.id, linkIds.value)
    ElMessage.success('已关联')
    linkDialog.value = false
    load()
  } finally { saving.value = false }
}

function openDeal(row) {
  dealForm.value = { campaignId: row.id, contactId: null, amount: 0 }
  dealDialog.value = true
  searchContacts('')
}

function contactLabel(contact) {
  return [contact.nickname, contact.platform, contact.account].filter(Boolean).join(' · ') || `线索 #${contact.id}`
}

async function searchContacts(query) {
  contactLoading.value = true
  try {
    const response = await dmApi.getConversations({ q: query || '', page: 1, page_size: 30 })
    contacts.value = response.data?.items || response.data || []
  } catch (error) { console.warn('加载线索失败:', error) } finally { contactLoading.value = false }
}

async function saveDeal() {
  if (!dealForm.value.contactId) return ElMessage.warning('请选择成交线索')
  dealSaving.value = true
  try {
    await opsApi.roiDealClose({ contactId: dealForm.value.contactId, amount: Number(dealForm.value.amount || 0), campaignId: dealForm.value.campaignId })
    ElMessage.success('已记成交并归因')
    dealDialog.value = false
    load()
  } finally { dealSaving.value = false }
}

function doExport(fmt) {
  const url = withToken(API_BASE + opsApi.roiExport(fmt))
  window.open(url, '_blank')
}

async function push() {
  pushing.value = true
  try { const r = await opsApi.roiPush(); ElMessage.success(r.data?.pushed ? '已推送' : '推送通道未配置，已记录操作') }
  finally { pushing.value = false }
}

onMounted(load)
defineExpose({ load })
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;
.roi-page { padding: 8px 4px; }
.page-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 14px; }
.page-head h2 { margin: 0 0 6px; }
.sub { color: #909399; font-size: 13px; margin: 0; }
.head-actions { display: flex; gap: 8px; }
.roi-pos { color: #67c23a; font-weight: 600; }
.roi-neg { color: #f56c6c; font-weight: 600; }
.linked { min-height: 24px; }
.muted { color: #c0c4cc; font-size: 12px; }
</style>
