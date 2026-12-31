export function segmentTagType(segment) {
  return { new: 'success', interested: 'warning', existing: 'info' }[segment] || 'info'
}

export function intentText(intent) {
  return { high: '高意向', medium: '中意向', low: '低意向' }[intent] || intent || '未识别'
}

export function intentTagType(intent) {
  return { high: 'danger', medium: 'warning', low: 'info' }[intent] || 'info'
}

export function deliveryText(status) {
  return {
    sent: '已发送',
    ready: '待发送',
    pending: '发送中',
    failed: '失败',
    uncertain: '待确认是否送达',
    received: '已接收',
  }[status] || status || ''
}

export function deliveryTagType(status) {
  return { sent: 'success', ready: 'warning', pending: 'info', failed: 'danger', uncertain: 'warning' }[status] || 'info'
}

export function avatarText(name) {
  return String(name || '客').trim().slice(0, 1).toUpperCase()
}

export function shortTime(value) {
  if (!value) return ''
  const text = String(value)
  const now = new Date()
  const today = [
    now.getFullYear(),
    String(now.getMonth() + 1).padStart(2, '0'),
    String(now.getDate()).padStart(2, '0'),
  ].join('-')
  if (text.slice(0, 10) === today) return text.slice(11, 16)
  return text.slice(5, 10)
}

export function shortDateTime(value) {
  if (!value) return ''
  return String(value).replace('T', ' ').slice(0, 16)
}

const IMAGE_MEDIA_EXTENSIONS = new Set([
  'avif', 'bmp', 'gif', 'jpeg', 'jpg', 'png', 'webp',
])
const VIDEO_MEDIA_EXTENSIONS = new Set([
  'm4v', 'mkv', 'mov', 'mp4', 'ogv', 'webm',
])

function mediaExtension(value) {
  const path = String(value || '').split(/[?#]/, 1)[0]
  const dot = path.lastIndexOf('.')
  return dot >= 0 ? path.slice(dot + 1).toLowerCase() : ''
}

export function preferredMediaPath(message = {}) {
  const mediaType = String(message.media_type || '').toLowerCase()
  const mediaPath = String(message.media_path || '')
  const thumbPath = String(message.media_thumb_path || '')
  if (mediaType === 'video') {
    if (IMAGE_MEDIA_EXTENSIONS.has(mediaExtension(thumbPath))) return thumbPath
    if (IMAGE_MEDIA_EXTENSIONS.has(mediaExtension(mediaPath))) return mediaPath
    if (VIDEO_MEDIA_EXTENSIONS.has(mediaExtension(mediaPath)) || mediaPath) return mediaPath
  }
  return mediaPath || thumbPath
}

export function messageMediaKind(message = {}) {
  const mediaType = String(message.media_type || '').toLowerCase()
  const path = preferredMediaPath(message)
  const extension = mediaExtension(path)
  if (['image', 'sticker', 'emotion'].includes(mediaType)) return 'image'
  if (IMAGE_MEDIA_EXTENSIONS.has(extension)) return 'image'
  if (mediaType === 'video' || VIDEO_MEDIA_EXTENSIONS.has(extension)) return 'video'
  return mediaType ? 'file' : ''
}

export function isVideoPoster(message = {}) {
  return String(message.media_type || '').toLowerCase() === 'video'
    && messageMediaKind(message) === 'image'
}

export function messageTimeText(message = {}) {
  const sentAt = shortDateTime(message.sent_at)
  if (sentAt) return sentAt
  if (message.direction !== 'outbound') return ''
  return shortDateTime(message.ingested_at || message.created_at || message.sort_at)
}
