const fallback = (item) => String(item?.label || item?.name || '未知平台')
const aliases = {
  channels: 'tencent'
}

function canonicalKey(value) {
  const text = String(value ?? '').trim()
  return aliases[text.toLowerCase()] || text
}

export function normalizePlatformCatalog(items) {
  return (Array.isArray(items) ? items : [])
    .map(item => ({
      key: Number(item?.type ?? item?.key ?? 0),
      slug: String(item?.key ?? item?.type ?? ''),
      name: fallback(item),
      supportsImageText: Boolean(item?.supportsImageText ?? item?.supports_image_text),
      supportsArticle: Boolean(item?.supportsArticle ?? item?.supports_article),
      supportsTimer: Boolean(item?.supportsTimer ?? item?.supports_timer),
      supportsDraft: Boolean(item?.supportsDraft ?? item?.supports_draft),
      verificationSupported: Boolean(item?.verificationSupported ?? item?.verification_supported),
      titleMaxLength: Number(item?.titleMaxLength ?? item?.title_max ?? 30),
      tagsMax: Number(item?.tagsMax ?? item?.tags_max ?? 8),
      descMaxLength: Number(item?.descMaxLength ?? item?.desc_max ?? 1000)
    }))
    .filter(item => item.key > 0)
    .sort((left, right) => left.key - right.key)
}

export function findPlatform(items, platformKey) {
  const text = canonicalKey(platformKey)
  if (!text) return null
  const lower = text.toLowerCase()
  return (items || []).find(item =>
    String(item?.key ?? '') === text
    || String(item?.slug ?? '').toLowerCase() === lower
    || String(item?.type ?? '') === text
    || String(item?.name ?? '').toLowerCase() === lower
    || String(item?.label ?? '').toLowerCase() === lower
  ) || null
}

export function resolvePlatformKey(items, value) {
  const text = canonicalKey(value)
  if (!text) return ''
  const match = findPlatform(items, text)
  return String(match?.slug ?? match?.key ?? text).toLowerCase()
}

export function platformName(items, platformKey) {
  return findPlatform(items, platformKey)?.name || '平台'
}

export function platformTitleMax(items, platformKey) {
  return Number(findPlatform(items, platformKey)?.titleMaxLength || 30)
}

export function platformDescMax(items, platformKey) {
  return Number(findPlatform(items, platformKey)?.descMaxLength || 1000)
}

export function platformTagsMax(items, platformKey) {
  return Number(findPlatform(items, platformKey)?.tagsMax || 8)
}

export function platformSupports(items, platformKey, capability) {
  return Boolean(findPlatform(items, platformKey)?.[capability])
}
