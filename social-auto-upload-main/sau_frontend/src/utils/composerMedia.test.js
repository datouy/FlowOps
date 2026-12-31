import { describe, expect, it } from 'vitest'
import { buildPlatformVariantPayload, validatePlatformMedia } from './composerMedia'

describe('composerMedia 平台差异化素材与类型校验', () => {
  it('视频类型混入图片与视频时直接报错', () => {
    const msg = validatePlatformMedia({ label: '抖音', ctype: 'video', files: ['a.jpg', 'b.mp4'] })
    expect(msg).toContain('抖音')
    expect(msg).toContain('图片和视频')
  })

  it('视频类型超过 1 个视频时报错', () => {
    expect(validatePlatformMedia({ label: '抖音', ctype: 'video', files: ['1.mp4', '2.mp4'] })).toContain('1 个视频')
  })

  it('不支持图文的平台选图文时被拒绝', () => {
    expect(validatePlatformMedia({ label: '某平台', ctype: 'image-text', supportsImageText: false, files: ['1.png'] })).toContain('不支持图文')
  })

  it('图文类型混入视频文件时被拒绝', () => {
    expect(validatePlatformMedia({ label: '小红书', ctype: 'image-text', supportsImageText: true, files: ['1.png', 'a.mp4'] })).toContain('图文发布不能包含视频')
  })

  it('纯图文或纯单视频通过校验', () => {
    expect(validatePlatformMedia({ label: '小红书', ctype: 'image-text', supportsImageText: true, files: ['1.png', '2.jpg'] })).toBe('')
    expect(validatePlatformMedia({ label: '抖音', ctype: 'video', files: ['1.mp4'] })).toBe('')
  })

  it('构建 variant 时显式携带 contentType、isDraft 与平台独立素材', () => {
    const payload = buildPlatformVariantPayload({
      platform: { supportsTimer: true },
      draft: { title: '主标题', body: '正文', tagsText: '旅行,攻略', files: ['main.mp4'], contentType: 'video', isDraft: true, scheduleEnabled: false },
      override: { title: '小红书标题', contentType: 'image-text', customFiles: true, files: ['a.png', 'b.png'] },
    })
    expect(payload.contentType).toBe('image-text')
    expect(payload.isDraft).toBe(true)
    expect(payload.files).toEqual(['a.png', 'b.png'])
    expect(payload.title).toBe('小红书标题')
    expect(payload.tags).toEqual(['旅行', '攻略'])
  })
})
