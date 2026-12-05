import { http } from '@/utils/request'

const BASE = '/api/v2/douyin/official'

export const douyinOfficialApi = {
  getStatus(probe = false) {
    return http.get(`${BASE}/status`, probe ? { probe: 1 } : {}, { timeout: 50000 })
  },

  configure(payload) {
    return http.post(`${BASE}/configure`, payload)
  },

  exchangeCode(code) {
    return http.post(`${BASE}/exchange`, { code })
  },

  refresh() {
    return http.post(`${BASE}/refresh`)
  },

  logout() {
    return http.post(`${BASE}/logout`)
  },

  getUserinfo() {
    return http.get(`${BASE}/userinfo`, {}, { timeout: 50000 })
  },

  listComments(payload) {
    return http.post(`${BASE}/comments/list`, payload)
  },

  replyComment(payload) {
    return http.post(`${BASE}/comments/reply`, payload)
  },

  sendMessage(payload) {
    return http.post(`${BASE}/im/send`, payload)
  },

  request(payload) {
    return http.post(`${BASE}/request`, payload)
  }
}
