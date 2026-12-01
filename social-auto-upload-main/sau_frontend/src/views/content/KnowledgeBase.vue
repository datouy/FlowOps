<template>
  <div class="knowledge-page">
    <div class="toolbar">
      <el-select v-model="kind" clearable placeholder="全部类型" style="width: 140px" @change="load">
        <el-option v-for="(label, key) in kinds" :key="key" :label="label" :value="key" />
      </el-select>
      <el-input v-model="q" clearable placeholder="搜索标题或内容" style="width: 240px" @keyup.enter="load" />
      <el-button @click="load">查询</el-button>
      <div class="spacer" />
      <el-button type="primary" @click="openCreate">新建条目</el-button>
    </div>

    <el-table :data="rows" v-loading="loading" style="margin-top: 14px">
      <el-table-column prop="kindLabel" label="类型" width="110" />
      <el-table-column prop="title" label="标题" min-width="180" show-overflow-tooltip />
      <el-table-column prop="content" label="内容" min-width="320" show-overflow-tooltip />
      <el-table-column label="标签" width="180">
        <template #default="s">
          <el-tag v-for="t in s.row.tags" :key="t" size="small" style="margin-right: 4px">{{ t }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="启用" width="80">
        <template #default="s">
          <el-tag :type="s.row.enabled ? 'success' : 'info'" size="small">{{ s.row.enabled ? '启用' : '停用' }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="150" fixed="right">
        <template #default="s">
          <el-button size="small" @click="openEdit(s.row)">编辑</el-button>
          <el-button size="small" type="danger" plain @click="remove(s.row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="dialog" :title="form.id ? '编辑知识条目' : '新建知识条目'" width="min(680px, calc(100vw - 32px))">
      <el-form label-position="top">
        <el-form-item label="类型">
          <el-select v-model="form.kind" style="width: 100%">
            <el-option v-for="(label, key) in kinds" :key="key" :label="label" :value="key" />
          </el-select>
        </el-form-item>
        <el-form-item label="标题">
          <el-input v-model="form.title" placeholder="如 产品价格表 / 常见问题：如何预约" />
        </el-form-item>
        <el-form-item label="内容">
          <el-input v-model="form.content" type="textarea" :rows="6" placeholder="产品资料、价格口径、FAQ、话术或禁用表达" />
        </el-form-item>
        <el-form-item label="标签（逗号分隔）">
          <el-input v-model="form.tagsText" placeholder="如 价格, 预约, 服务流程" />
        </el-form-item>
        <el-form-item>
          <el-switch v-model="form.enabled" active-text="启用（参与 AI 生成与回复）" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { knowledgeApi } from '@/api/growth'

const kinds = { doc: '产品资料', faq: '常见问题', tone: '品牌语气', script: '标准话术', taboo: '禁用表达' }
const rows = ref([])
const loading = ref(false)
const kind = ref('')
const q = ref('')
const dialog = ref(false)
const saving = ref(false)
const form = ref({ id: null, kind: 'doc', title: '', content: '', tagsText: '', enabled: true })

async function load() {
  loading.value = true
  try {
    const r = await knowledgeApi.list({ kind: kind.value || undefined, q: q.value || undefined })
    rows.value = r.data || []
  } catch (e) {
    console.error(e)
  } finally {
    loading.value = false
  }
}

function openCreate() {
  form.value = { id: null, kind: 'doc', title: '', content: '', tagsText: '', enabled: true }
  dialog.value = true
}

function openEdit(row) {
  form.value = {
    id: row.id, kind: row.kind, title: row.title, content: row.content,
    tagsText: (row.tags || []).join(', '), enabled: Boolean(row.enabled)
  }
  dialog.value = true
}

async function save() {
  if (!form.value.title.trim()) return ElMessage.warning('请填写标题')
  saving.value = true
  const payload = {
    kind: form.value.kind,
    title: form.value.title.trim(),
    content: form.value.content,
    tags: form.value.tagsText.split(/[,，]/).map(x => x.trim()).filter(Boolean),
    enabled: form.value.enabled
  }
  try {
    if (form.value.id) await knowledgeApi.update(form.value.id, payload)
    else await knowledgeApi.create(payload)
    ElMessage.success('已保存')
    dialog.value = false
    load()
  } finally {
    saving.value = false
  }
}

async function remove(row) {
  await ElMessageBox.confirm(`确认删除「${row.title}」？`, '提示', { type: 'warning' })
  await knowledgeApi.remove(row.id)
  ElMessage.success('已删除')
  load()
}

onMounted(load)
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;
.knowledge-page { padding: 4px 0; }
.toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.spacer { flex: 1; }
</style>
