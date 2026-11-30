import { http } from '@/utils/request'

// 素材搜索中台（material_hub.py 挂的 /hub/* 路由）
export const hubApi = {
  // 平台能力：谁是 supported、每个平台能给什么格式、为什么视频号不支持
  platforms: () => http.get('/hub/platforms'),

  // 联网采集：mediaTypes 支持 { 平台: ['video'|'image'] }，一次表达分平台筛选
  search: (payload) => http.post('/hub/search', payload, { timeout: 600000 }),

  // 库里已有结果，按关键词 / 平台 / 格式筛选
  items: (params = {}) => http.get('/hub/items', params),

  // 选中条目下载进素材库（写 file_records，素材管理里立刻可见）
  download: (payload) => http.post('/hub/download', payload, { timeout: 600000 })
}

export default hubApi
