import { describe, expect, it } from 'vitest'

import {
  findPlatform,
  normalizePlatformCatalog,
  platformDescMax,
  platformName,
  platformSupports,
  platformTagsMax,
  platformTitleMax,
  resolvePlatformKey
} from './platformCatalog'

describe('platform catalog', () => {
  const platforms = normalizePlatformCatalog([
    {
      type: 5,
      key: 'weibo',
      label: '微博',
      supportsTimer: false,
      titleMaxLength: 30
    },
    {
      type: 2,
      key: 'tencent',
      label: '视频号',
      supports_image_text: true,
      supports_draft: true,
      title_max: 30,
      desc_max: 5000,
      tags_max: 15
    }
  ])

  it('normalizes and sorts backend capability rows', () => {
    expect(platforms.map(item => item.key)).toEqual([2, 5])
    expect(platforms.map(item => item.slug)).toEqual(['tencent', 'weibo'])
    expect(findPlatform(platforms, '2')?.name).toBe('视频号')
  })

  it('uses backend capabilities instead of a local platform table', () => {
    expect(platformName(platforms, 5)).toBe('微博')
    expect(platformTitleMax(platforms, 2)).toBe(30)
    expect(platformDescMax(platforms, 2)).toBe(5000)
    expect(platformTagsMax(platforms, 2)).toBe(15)
    expect(platformSupports(platforms, 2, 'supportsImageText')).toBe(true)
    expect(platformSupports(platforms, 5, 'supportsTimer')).toBe(false)
  })

  it('resolves catalog rows by slug, type, label, or API key', () => {
    expect(resolvePlatformKey(platforms, 'weibo')).toBe('weibo')
    expect(resolvePlatformKey(platforms, 5)).toBe('weibo')
    expect(resolvePlatformKey(platforms, '微博')).toBe('weibo')
    expect(resolvePlatformKey(platforms, 'tencent')).toBe('tencent')
    expect(resolvePlatformKey(platforms, 'channels')).toBe('tencent')
    expect(platformName(platforms, 'tencent')).toBe('视频号')
  })
})
