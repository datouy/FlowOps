<template>
  <div class="insights-page">
    <header class="page-heading">
      <div class="page-heading__copy">
        <h1>洞察</h1>
        <p v-if="activeView === 'leads'">线索成本、成交归因与每日推送</p>
      </div>
      <div v-if="activeView === 'leads'" class="page-heading__actions">
        <el-button :loading="roiRefreshing" @click="refreshRoi">刷新</el-button>
        <el-button @click="exportRoi('csv')">导出 CSV</el-button>
        <el-button @click="exportRoi('xlsx')">导出 Excel</el-button>
        <el-button type="primary" :loading="roiPushing" @click="pushRoi">推送日报</el-button>
      </div>
    </header>

    <nav class="view-switch" aria-label="洞察视图">
      <button
        v-for="item in views"
        :key="item.value"
        :class="{ active: activeView === item.value }"
        @click="setView(item.value)"
      >{{ item.label }}</button>
    </nav>

    <component ref="currentViewRef" :is="currentComponent" :key="activeView" embedded />
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { API_BASE, withToken } from '@/config'
import { opsApi } from '@/api/ops'
import WeeklyReport from './WeeklyReport.vue'
import PublishRecords from './PublishRecords.vue'
import Roi from './Roi.vue'

const route = useRoute()
const router = useRouter()
const views = [
  { value: 'overview', label: '概览' },
  { value: 'works', label: '作品' },
  { value: 'leads', label: '线索' }
]
const components = { overview: WeeklyReport, works: PublishRecords, leads: Roi }
const activeView = ref('overview')
const currentViewRef = ref(null)
const roiRefreshing = ref(false)
const roiPushing = ref(false)
const currentComponent = computed(() => components[activeView.value] || WeeklyReport)

function normalizeView(value) {
  return Object.prototype.hasOwnProperty.call(components, value) ? value : 'overview'
}

function setView(value) {
  router.push({ path: '/insights', query: { ...route.query, view: value } })
}

async function refreshRoi() {
  if (roiRefreshing.value) return
  roiRefreshing.value = true
  try {
    await currentViewRef.value?.load?.()
  } finally {
    roiRefreshing.value = false
  }
}

function exportRoi(format) {
  const url = withToken(API_BASE + opsApi.roiExport(format))
  window.open(url, '_blank', 'noopener')
}

async function pushRoi() {
  if (roiPushing.value) return
  roiPushing.value = true
  try {
    const response = await opsApi.roiPush()
    ElMessage.success(response.data?.pushed ? '投入产出日报已推送' : '推送通道未配置，已记录操作')
  } catch (error) {
    ElMessage.error(`投入产出日报推送失败：${error?.message || error}`)
  } finally {
    roiPushing.value = false
  }
}

watch(() => route.query.view, value => {
  activeView.value = normalizeView(value)
}, { immediate: true })

onMounted(() => {
  if (!route.query.view) router.replace({ path: '/insights', query: { ...route.query, view: 'overview' } })
})
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;
.insights-page { padding-bottom: 24px; }
.view-switch { display: flex; gap: 4px; margin: -8px 0 18px; padding: 4px; width: fit-content; border: 1px solid $border-lighter; border-radius: 10px; background: $bg-color-raised; }
.view-switch button { min-height: 32px; padding: 0 14px; color: $text-secondary; border: 0; border-radius: 7px; background: transparent; cursor: pointer; }
.view-switch button.active { color: $text-primary; background: $paper; box-shadow: inset 0 0 0 1px $border-lighter; }
</style>
