export function validatePlatformMedia({ label = '平台', ctype = 'video', files = [], supportsImageText = true, forSubmit = false } = {}) {
  const list = Array.isArray(files) ? files : []
  const isImage = (path) => /\.(png|jpe?g|webp|gif)$/i.test(String(path || ''))
  if (ctype === 'image-text' && !supportsImageText) {
    return `${label}不支持图文发布，请改为视频或取消该平台选择`
  }
  if (forSubmit && !list.length) {
    return `${label}未选择素材文件`
  }
  const videoCount = list.filter(f => !isImage(f)).length
  const imageCount = list.filter(f => isImage(f)).length
  if (ctype === 'video' && videoCount > 0 && imageCount > 0) {
    return `${label}发布类型为视频，但素材里同时包含图片和视频，请用独立素材分开或改为图文`
  }
  if (ctype === 'video' && videoCount > 1) {
    return `${label}视频发布一次只能选择 1 个视频文件`
  }
  if (ctype === 'image-text' && videoCount > 0) {
    return `${label}图文发布不能包含视频文件`
  }
  return ''
}

export function buildPlatformVariantPayload({
  platform, draft, override = null,
} = {}) {
  const sup = override || {}
  return {
    title: sup.title || draft.title,
    body: sup.body || draft.body,
    tags: String(sup.tagsText ?? draft.tagsText ?? '').split(/[,，\s]+/).map(s => s.trim().replace(/^#/, '')).filter(Boolean),
    scheduledAt: platform?.supportsTimer ? (sup.scheduledAt || (draft.scheduleEnabled ? draft.scheduledAt : '')) : '',
    contentType: sup.contentType || draft.contentType || 'video',
    isDraft: Boolean(draft.isDraft),
    files: sup.customFiles && Array.isArray(sup.files) ? [...sup.files] : [...(draft.files || [])],
  }
}
