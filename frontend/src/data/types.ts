/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}

export type EvidenceMaterial = {
  测点编号: string
  位移记录id: number
  当前状态: string
  有发布资格: boolean
  待确认撤回: string | null
  正式撤回单: string | null
  历次正式撤回单: string[]
  清单变更结果: string | null
  说明: string
}

export type EvidenceEligibility = {
  报告编号: string
  对应桥梁: string
  报告状态: string
  材料: EvidenceMaterial[]
  失去发布资格: string[]
  待确认材料: string[]
  可发布: boolean
  提示: string
  放行发布: boolean
  办理去向说明: string
}
