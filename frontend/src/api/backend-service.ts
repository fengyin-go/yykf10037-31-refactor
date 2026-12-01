import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// 跨模块协同接口

export interface EventImpactResult {
  灾害事件: string
  事件状态: string
  发生地点: string
  影响范围: string
  关联模块: Array<{
    module: string
    count: number
    entries: Array<{
      id: number
      模块: string
      标识: string
      状态: string
      待处理: boolean
      异常: boolean
    }>
  }>
  总关联记录数: number
}

export async function getEventImpact(eventId: number): Promise<EventImpactResult> {
  const response = await request(`/api/cross-module/event-impact/${eventId}`)
  if (!response.ok) throw new Error('灾害影响链查询失败')
  return await response.json()
}

export interface StockCheckResult {
  请求数量: number
  可用储量: number
  是否充足: boolean
  匹配站点: Array<{
    站点名称: string
    现存数量: number
  }>
  短缺数量: number
}

export async function checkStock(material: string, quantity: number): Promise<StockCheckResult> {
  const response = await request(`/api/cross-module/stock-check?material_name=${encodeURIComponent(material)}&quantity=${quantity}`)
  if (!response.ok) throw new Error('储量查询失败')
  return await response.json()
}

// 联动结果凭证：灾害事件与损失评估共用同一份联动回执

export type LinkageStepStatus = '挂起' | '已办' | '失败' | '已终止'
export type LinkageReceiptStatus = '全部完成' | '部分完成' | '已终止'

export interface LinkageStep {
  key: string
  module: string
  label: string
  status: LinkageStepStatus
  record_id: number | null
  record_status: string | null
  next_action: string | null
  detail: string
}

export interface LinkageReceipt {
  id: number
  source_module: string
  source_id: number
  action: string
  status: LinkageReceiptStatus
  steps: LinkageStep[]
}

export async function getLinkageReceipts(
  sourceModule: string,
  sourceId: number,
): Promise<{ items: LinkageReceipt[]; total: number }> {
  const query = new URLSearchParams({
    source_module: sourceModule,
    source_id: String(sourceId),
  }).toString()
  const response = await request(`/api/cross-module/linkage-receipts?${query}`)
  if (!response.ok) throw new Error('联动结果凭证查询失败')
  return await response.json()
}

export async function terminateLinkageReceipt(
  receiptId: number,
): Promise<{ ok: boolean; message: string; receipt: LinkageReceipt }> {
  const response = await request(`/api/cross-module/linkage-receipts/${receiptId}/terminate`, {
    method: 'POST',
  })
  if (!response.ok) throw new Error('联动终止失败')
  return await response.json()
}