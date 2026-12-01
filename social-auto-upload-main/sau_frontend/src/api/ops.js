import { http } from '@/utils/request'

// P0/P1 台面统一 API：执行层 / 串行 / 指纹 / 适配 / 审计 / 内容中台 / 驾驶舱 / 日历 / ROI / 开放
export const opsApi = {
  executors: () => http.get('/api/v2/executors'),
  serialStatus: () => http.get('/api/v2/serial/status'),
  fingerprintProbe: (params) => http.get('/api/v2/fingerprint/probe', params),
  selectorsGet: (platform) => http.get(`/api/v2/selectors/${platform}`),
  selectorsRefresh: () => http.post('/api/v2/selectors/refresh', {}),
  selectorsDrift: (payload) => http.post('/api/v2/selectors/drift', payload),
  rbacStatus: () => http.get('/api/v2/rbac/status'),
  auditLogs: (limit = 200) => http.get('/api/v2/audit/logs', { limit }),
  migrationsRun: (dryRun = true) => http.post('/api/v2/migrations/run', { dryRun }),
  contents: () => http.get('/api/v2/contents'),
  posts: (params = {}) => http.get('/api/v2/posts', params),
  post: (id) => http.get(`/api/v2/posts/${id}`),
  postSave: (id, payload) => id
    ? http.patch(`/api/v2/posts/${id}`, payload)
    : http.post('/api/v2/posts', payload),
  postSubmit: (id, payload) => http.post(`/api/v2/posts/${id}/submit`, payload),
  contentCreate: (payload) => http.post('/api/v2/contents', payload),
  variants: (cid) => http.get(`/api/v2/contents/${cid}/variants`),
  variantSave: (cid, payload) => http.post(`/api/v2/contents/${cid}/variants`, payload),
  contentSubmit: (cid, payload) => http.post(`/api/v2/contents/${cid}/submit`, payload),
  postsBulk: (payload) => http.post('/api/v2/posts/bulk', payload),
  cockpit: () => http.get('/api/v2/dashboard/cockpit'),
  scheduleMove: (payload) => http.post('/api/v2/schedule/move', payload),
  scheduleWeek: () => http.get('/schedule/week'),
  scheduleSuggest: () => http.get('/schedule/suggest'),
  roiSummary: () => http.get('/api/v2/roi/summary'),
  roiCampaignCreate: (payload) => http.post('/api/v2/roi/campaigns', payload),
  roiDealClose: (payload) => http.post('/api/v2/roi/deals', payload),
  roiExport: (format = 'csv') => `/api/v2/roi/export?format=${format}`,
  roiPush: () => http.post('/api/v2/roi/push', {}),
  webhooksSubscribe: (payload) => http.post('/api/v2/webhooks/subscribe', payload),
  webhooksEmit: (payload) => http.post('/api/v2/webhooks/emit', payload),
}

export const workspaceApi = {
  members: () => http.get('/api/v2/workspace/members'),
  leads: (params = {}) => http.get('/api/v2/leads/workbench', params),
  leadHistory: (id) => http.get(`/api/v2/leads/${id}/history`),
  setFollowUp: (id, payload) => http.put(`/api/v2/leads/${id}/follow-up`, payload),
  completeFollowUp: (id, payload = {}) => http.post(`/api/v2/leads/${id}/complete-follow-up`, payload),
  setLeadStage: (id, payload) => http.post(`/api/v2/leads/${id}/stage`, payload),
  workItems: (params = {}) => http.get('/api/v2/workspace/items', params),
  claim: (id) => http.post(`/api/v2/workspace/items/${id}/claim`, {}),
  assign: (id, payload) => http.post(`/api/v2/workspace/items/${id}/assign`, payload),
  snooze: (id, payload) => http.post(`/api/v2/workspace/items/${id}/snooze`, payload),
  complete: (id, payload = {}) => http.post(`/api/v2/workspace/items/${id}/complete`, payload),
  reopen: (id) => http.post(`/api/v2/workspace/items/${id}/reopen`, {}),
}
