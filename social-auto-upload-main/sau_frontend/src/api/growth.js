import { http } from '@/utils/request'

// P1 增长能力：知识库 / 选题库 / Campaign / 行动建议
export const knowledgeApi = {
  list: (params = {}) => http.get('/api/v2/knowledge', params),
  create: (payload) => http.post('/api/v2/knowledge', payload),
  update: (id, payload) => http.patch(`/api/v2/knowledge/${id}`, payload),
  remove: (id) => http.delete(`/api/v2/knowledge/${id}`),
  context: () => http.get('/api/v2/knowledge/context')
}

export const topicApi = {
  list: (params = {}) => http.get('/api/v2/topics', params),
  create: (payload) => http.post('/api/v2/topics', payload),
  update: (id, payload) => http.patch(`/api/v2/topics/${id}`, payload),
  remove: (id) => http.delete(`/api/v2/topics/${id}`),
  toContent: (id, payload = {}) => http.post(`/api/v2/topics/${id}/to-content`, payload),
  reuse: (payload) => http.post('/api/v2/topics/reuse', payload)
}

export const campaignApi = {
  list: () => http.get('/api/v2/campaigns'),
  create: (payload) => http.post('/api/v2/campaigns', payload),
  update: (id, payload) => http.patch(`/api/v2/campaigns/${id}`, payload),
  remove: (id) => http.delete(`/api/v2/campaigns/${id}`),
  linkContents: (id, contentIds) => http.post(`/api/v2/campaigns/${id}/contents`, { contentIds })
}

export const insightsApi = {
  recommendations: (params = {}) => http.get('/api/v2/insights/recommendations', params)
}
