<template>
  <div class="topic-page">
    <div class="toolbar">
      <el-select v-model="stage" clearable placeholder="全部阶段" style="width: 140px" @change="load">
        <el-option v-for="(label, key) in stages" :key="key" :label="label" :value="key" />
      </el-select>
      <el-select v-model="series" clearable placeholder="全部系列" style="width: 160px" @change="load">
        <el-option v-for="s in seriesList" :key="s" :label="s" :value="s" />
      </el-select>
      <el-input v-model="q" clearable placeholder="搜索选题" style="width: 220px" @keyup.enter="load" />
      <el-button @click="load">查询</el-button>
      <div class="spacer" />
      <el-button type="primary" @click="openCreate">新建选题</el-button>
    </div>

    <el-table :data="rows" v-loading="loading" style="margin-top: 14px">
      <el-table-column prop="stageLabel" label="阶段" width="90">
        <template #default="s">
          <el-tag :type="stageType(s.row.stage)" size="small">{{ s.row.stageLabel }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="series" label="系列" width="130" show-overflow-tooltip />
      <el-table-column prop="title" label="选题标题" min-width="200" show-overflow-tooltip />
      <el-table-column prop="script" label="脚本 / 说明" min-width="240" show-overflow-tooltip />
      <el-table-column prop="note" label="备注" min-width="160" show-overflow-tooltip />
      <el-table-column label="操作" width="260" fixed="right">
        <template #default="s">
          <el-button size="small" @click="openEdit(s.row)">编辑</el-button>
          <el-button v-if="s.row.stage !== 'published'" size="small" type="primary" plain @click="advance(s.row)">推进</el-button>
          <el-button v-if="s.row.stage !== 'draft' && s.row.stage !== 'review'" size="small" type="success" plain @click="toContent(s.row)">生成草稿</el-button>
          <el-button size="small" type="danger" plain @click="remove(s.row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="dialog" :title="form.id ? '编辑选题' : '新建选题'" width="min(680px, calc(100vw - 32px))">
      <el-form label-position="top">
        <el-form-item label="选题标题">
          <el-input v-model="form.title" placeholder="如 冬季旅行避坑指南" />
        </el-form-item>
        <el-form-item label="所属系列">
          <el-input v-model="form.series" placeholder="如 冬季专题 / 双11活动（可留空）" />
        </el-form-item>
        <el-form-item label="阶段">
          <el-select v-model="form.stage" style="width: 100%">
            <el-option v-for="(label, key) in stages" :key="key" :label="label" :value="key" />
          </el-select>
        </el-form-item>
        <el-form-item label="脚本">
          <el-input v-model="form.script" type="textarea" :rows="4" placeholder="脚本或内容大纲" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.note" type="textarea" :rows="2" placeholder="灵感来源、目标人群、参考链接等" />
        </el-form-item>
        <el-form-item label="优先级">
          <el-input-number v-model="form.priority" :min="0" :max="10" />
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
import { topicApi } from '@/api/growth'

const stages = { inspiration: '灵感', topic: '选题', script: '脚本', draft: '草稿', review: '审核', published: '已发布' }
const stageOrder = ['inspiration', 'topic', 'script', 'draft', 'review', 'published']
const rows = ref([])
const seriesList = ref([])
const loading = ref(false)
const stage = ref('')
const series = ref('')
const q = ref('')
const dialog = ref(false)
const saving = ref(false)
const form = ref({ id: null, title: '', series: '', stage: 'topic', script: '', note: '', priority: 0 })

function stageType(s) {
  return { inspiration: 'info', topic: 'warning', script: 'primary', draft: '', review: 'danger', published: 'success' }[s] || ''
}

async function load() {
  loading.value = true
  try {
    const r = await topicApi.list({ stage: stage.value || undefined, series: series.value || undefined, q: q.value || undefined })
    rows.value = r.data?.items || []
    seriesList.value = r.data?.series || []
  } catch (e) {
    console.error(e)
  } finally {
    loading.value = false
  }
}

function openCreate() {
  form.value = { id: null, title: '', series: '', stage: 'topic', script: '', note: '', priority: 0 }
  dialog.value = true
}

function openEdit(row) {
  form.value = { id: row.id, title: row.title, series: row.series, stage: row.stage, script: row.script, note: row.note, priority: row.priority || 0 }
  dialog.value = true
}

async function save() {
  if (!form.value.title.trim()) return ElMessage.warning('请填写选题标题')
  saving.value = true
  try {
    if (form.value.id) await topicApi.update(form.value.id, form.value)
    else await topicApi.create(form.value)
    ElMessage.success('已保存')
    dialog.value = false
    load()
  } finally {
    saving.value = false
  }
}

async function advance(row) {
  const idx = stageOrder.indexOf(row.stage)
  const next = stageOrder[Math.min(idx + 1, stageOrder.length - 1)]
  await topicApi.update(row.id, { stage: next })
  ElMessage.success(`已推进到「${stages[next]}」`)
  load()
}

async function toContent(row) {
  await topicApi.toContent(row.id, {})
  ElMessage.success('已生成内容草稿，可在内容库中查看')
  load()
}

async function remove(row) {
  await ElMessageBox.confirm(`确认删除选题「${row.title}」？`, '提示', { type: 'warning' })
  await topicApi.remove(row.id)
  ElMessage.success('已删除')
  load()
}

onMounted(load)
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;
.topic-page { padding: 4px 0; }
.toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.spacer { flex: 1; }
</style>
