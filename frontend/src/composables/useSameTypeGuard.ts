/**
 * 同型活跃任务提示（T242 / FR-011 后半）。
 *
 * 页面级启动入口在提交前检测同类型活跃任务：有则明确提示（提供「查看任务中心」），
 * 用户确认后仍可启动——不硬性阻止（同时运行可能是用户有意为之）。
 */

import { ElMessageBox } from 'element-plus'

import { useJobCenterStore } from '../stores/jobCenter'

export async function confirmSameTypeLaunch(jobType: string, label: string): Promise<boolean> {
  const store = useJobCenterStore()
  const active = store.activeJobOfType(jobType)
  if (!active) return true
  try {
    await ElMessageBox.confirm(
      `${label}已有进行中的同类任务（#${active.id}），进度可在任务中心查看；` +
        '同时启动可能重复处理同一批数据。',
      '已有进行中的同类任务',
      {
        confirmButtonText: '仍要启动',
        cancelButtonText: '查看任务中心',
        distinguishCancelAndClose: true,
        type: 'warning',
      },
    )
    return true
  } catch (action) {
    // 取消（而非关闭弹窗）= 去看任务中心；两种情况都不启动
    if (action === 'cancel') store.openDrawer()
    return false
  }
}
