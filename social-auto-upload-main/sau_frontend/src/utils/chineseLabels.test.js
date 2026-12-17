import { describe, expect, it } from 'vitest'
import {
  auditActionLabel,
  campaignStatusLabel,
  formatPublishResult,
  friendlyErrorText,
  publishItemStatusLabel,
  publishJobStatusLabel,
  remotePostStatusLabel
} from './chineseLabels'

describe('chineseLabels', () => {
  it('把发布结果 JSON 转成中文摘要', () => {
    expect(formatPublishResult('{"success":2,"failed":1,"skipped":0}'))
      .toBe('成功 2 项，失败 1 项')
    expect(formatPublishResult('{"success":0,"failed":0,"skipped":1}'))
      .toBe('跳过 1 项')
  })

  it('保留已经可读的详情，空值给出下一步提示', () => {
    expect(formatPublishResult('登录凭据已失效，请重新登录')).toBe('登录凭据已失效，请重新登录')
    expect(formatPublishResult('')).toBe('请到「发布记录」查看具体原因')
  })

  it('隐藏本机路径并把常见技术错误改成可执行的提示', () => {
    expect(friendlyErrorText('上传失败：cookie文件不存在，请重新登录: E:\\private\\cookiesFile\\a.json'))
      .toBe('登录凭据不存在或已失效，请重新登录')
    expect(friendlyErrorText('profile 文件缺失 /opt/flowOps/profiles/demo'))
      .toBe('profile 文件缺失 本机文件')
    expect(formatPublishResult('{"error":"profile 文件缺失 C:\\\\private\\\\profiles\\\\demo"}'))
      .toBe('profile 文件缺失 本机文件')
  })

  it('未知发布状态不会被误报成失败', () => {
    expect(publishJobStatusLabel('pending_review')).toBe('待审核')
    expect(publishJobStatusLabel('pending', 2)).toBe('重试中')
    expect(publishJobStatusLabel('new_backend_state')).toBe('状态待确认')
    expect(publishItemStatusLabel('uncertain')).toBe('状态未知，待确认')
    expect(remotePostStatusLabel('private')).toBe('仅自己可见')
  })

  it('活动状态使用中文', () => {
    expect(campaignStatusLabel('active')).toBe('进行中')
    expect(campaignStatusLabel('ended')).toBe('已结束')
    expect(campaignStatusLabel('draft')).toBe('草稿')
  })

  it('审计动作不直接向用户展示内部英文键名', () => {
    expect(auditActionLabel('auth.login.password')).toBe('密码登录')
    expect(auditActionLabel('user.create')).toBe('新建成员')
    expect(auditActionLabel('some.unknown.action')).toBe('其他系统操作')
  })
})
