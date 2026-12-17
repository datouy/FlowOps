const PUBLISH_LABELS = [
  ['success', '成功'],
  ['failed', '失败'],
  ['skipped', '跳过'],
  ['cancelled', '取消'],
  ['draft', '草稿'],
  ['submitted', '已提交'],
  ['processing', '处理中'],
  ['scheduled', '已排期']
]

const CAMPAIGN_STATUS = {
  active: '进行中',
  ended: '已结束',
  draft: '草稿'
}

const AUDIT_ACTIONS = {
  'auth.login.password': '密码登录',
  'auth.refresh': '刷新登录状态',
  'auth.refresh.reuse': '拦截异常续期',
  'auth.logout': '退出登录',
  'user.create': '新建成员',
  'user.password.change': '修改个人密码',
  'user.password.reset': '重置成员密码',
  'content.create': '新建内容'
}

const JOB_STATUS_LABELS = {
  pending: '排队中',
  pending_review: '待审核',
  paused: '已暂停',
  running: '发布中',
  scheduled: '等待定时',
  processing: '平台处理中',
  submitted: '已提交，未验证',
  draft: '草稿',
  success: '成功',
  partial_success: '部分成功',
  cancelled: '已取消',
  rejected: '已驳回',
  failed: '失败',
  uncertain: '状态未知，待确认'
}

const ITEM_STATUS_LABELS = {
  pending: '待发布',
  pending_review: '待审核',
  paused: '已暂停',
  scheduled: '等待定时',
  running: '发布中',
  processing: '平台处理中',
  success: '成功',
  draft: '草稿',
  failed: '失败',
  skipped: '已跳过',
  cancelled: '已取消',
  submitted: '已提交，未验证',
  uncertain: '状态未知，待确认'
}

const REMOTE_POST_STATUS_LABELS = {
  draft: '草稿',
  scheduled: '已预约',
  uploading: '上传中',
  transcoding: '转码中',
  review: '审核中',
  published: '已发表',
  failed: '平台标记失败',
  removed: '已下架',
  unknown: '状态未知',
  submitted: '已提交，待回查',
  notfound: '未查到作品',
  private: '仅自己可见'
}

const SIMPLE_RESULT_LABELS = {
  success: '成功',
  ok: '成功',
  failed: '失败',
  error: '失败',
  pending: '等待处理',
  running: '处理中',
  cancelled: '已取消',
  skipped: '已跳过'
}

/** 把本地路径和技术错误收成运营人员能直接采取行动的中文提示。 */
export function friendlyErrorText(value) {
  let text = value
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    text = value.error || value.message || value.reason || value.detail || ''
  }
  text = String(text || '').replace(/\s+/g, ' ').trim()
  if (!text) return ''

  const lowered = text.toLowerCase()
  const credentialProblem = /(不存在|失效|无法读取|损坏|缺失|重新登录|missing|expired|invalid|decrypt|corrupt|not found)/i
  const rawTechnicalWording = /cookie|decrypt|corrupt|missing|expired|invalid|not found/i
  // 后端已经写好的中文下一步提示原样保留；只整理英文技术报错和 Cookie 文件报错。
  if (rawTechnicalWording.test(lowered) && credentialProblem.test(text)) {
    return '登录凭据不存在或已失效，请重新登录'
  }

  text = text
    .replace(/(^|[\s(（:：])(?:[A-Za-z]:[\\/]|%[A-Za-z_][A-Za-z0-9_]*%[\\/]|~[\\/])[^\s，。；;]+/g, '$1本机文件')
    .replace(/(^|[\s(（:：])[\\/](?:opt|app|home|root|srv|var|tmp|Users|private|mnt|data)[\\/][^\s，。；;]+/gi, '$1本机文件')
    .replace(/(?:cookiesFile[\\/])[^\s，。；;]+/gi, '本机凭据')
  return text.replace(/\s+/g, ' ').trim().replace(/^[:：;；\s]+|[:：;；\s]+$/g, '')
}

export function formatPublishResult(detail, fallback = '请到「发布记录」查看具体原因') {
  let parsed = detail
  if (typeof detail === 'string') {
    const text = detail.trim()
    if (text.startsWith('{') && text.endsWith('}')) {
      try {
        parsed = JSON.parse(text)
      } catch {
        parsed = null
      }
    } else {
      const simple = SIMPLE_RESULT_LABELS[text.toLowerCase()]
      return simple || friendlyErrorText(text) || fallback
    }
  }
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)
    && PUBLISH_LABELS.some(([key]) => Object.prototype.hasOwnProperty.call(parsed, key))) {
    const parts = PUBLISH_LABELS
      .map(([key, label]) => [Number(parsed[key] || 0), label])
      .filter(([count]) => count > 0)
      .map(([count, label]) => `${label} ${count} 项`)
    const failedCount = Number(parsed.failed || 0)
    const reason = friendlyErrorText(
      parsed.error || parsed.reason || (failedCount > 0 ? parsed.message : '')
    )
    const summary = parts.length ? parts.join('，') : fallback
    return summary && reason ? `${summary}；${reason}` : (summary || reason || fallback)
  }
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    return friendlyErrorText(parsed) || fallback
  }
  const text = typeof detail === 'string' ? friendlyErrorText(detail) : ''
  return SIMPLE_RESULT_LABELS[text.toLowerCase()] || text || fallback
}

export function publishJobStatusLabel(status, retryCount = 0) {
  const key = String(status || '').trim()
  if (key === 'pending' && Number(retryCount || 0) > 0) return '重试中'
  return JOB_STATUS_LABELS[key] || '状态待确认'
}

export function publishJobStatusTone(status) {
  if (status === 'success') return 'success'
  if (status === 'partial_success') return 'warning'
  if (['running', 'pending', 'pending_review', 'scheduled', 'processing', 'submitted', 'paused', 'uncertain'].includes(status)) {
    return 'warning'
  }
  if (['cancelled', 'rejected', 'draft'].includes(status)) return 'info'
  return status === 'failed' ? 'danger' : 'info'
}

export function publishItemStatusLabel(status) {
  return ITEM_STATUS_LABELS[String(status || '').trim()] || '状态待确认'
}

export function remotePostStatusLabel(status) {
  return REMOTE_POST_STATUS_LABELS[String(status || '').trim()] || (status ? '状态待确认' : '—')
}

export function campaignStatusLabel(status) {
  return CAMPAIGN_STATUS[status] || status || '—'
}

export function auditActionLabel(action) {
  const key = String(action || '').trim()
  if (!key) return '未知操作'
  if (AUDIT_ACTIONS[key]) return AUDIT_ACTIONS[key]
  if (key.startsWith('content.bulk_')) return '批量处理内容'
  if (key.startsWith('publish.')) return '处理发布任务'
  if (key.startsWith('campaign.')) return '管理营销活动'
  if (key.startsWith('account.')) return '管理账号'
  return '其他系统操作'
}
