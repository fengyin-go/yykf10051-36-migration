/** 车辙单位迁移接口封装：迁移、回执、模式切换、新读数登记、凭据立项与确认。 */
import { request } from './client'

export type MigrationMode = 'legacy' | 'mixed' | 'new'

export interface CredentialView {
  credential_id: string
  rule_code: string
  field: string
  source_text: string
  source_value?: string
  source_unit?: string
  factor_to_mm?: string
  mm_value: string
  integrity?: string
  valid?: boolean
  verify_message?: string
  [key: string]: unknown
}

export interface FieldState {
  field: string
  raw_text: string
  status: 'converted' | 'unverified' | 'invalid' | 'missing'
  mm_value: string | null
  reason?: string
  credential_id?: string | null
  credential?: CredentialView | null
}

export interface RutNewRecord {
  record_no: string
  origin: string
  segment_no?: string
  depth_raw: string
  depth_mm: string | null
  depth_status: string
  depth_credential_id?: string | null
  width_raw?: string
  width_mm?: string | null
  width_status: string
  width_credential_id?: string | null
  inspector?: string
  measured_at?: string
  remark?: string
  fields?: Record<string, FieldState>
  [key: string]: unknown
}

export interface MigrationReceipt {
  receipt_no: string
  kind: 'legacy_migration' | 'new_confirm'
  source_no?: string
  source_id?: number | null
  record_status: string
  status: string
  message: string
  created_at: string
  original_no?: string
  adopted?: Record<string, { raw: string; mm: string | null; status: string; credential_id?: string | null }>
  credentials?: CredentialView[]
  [key: string]: unknown
}

export interface MigrationState {
  mode: MigrationMode
  mode_label: string
  rule_code: string
  rule_name: string
  updated_at: string
  actor?: string
  reason?: string
  counts: {
    new_records: number
    converted_depth: number
    unverified_depth: number
    receipts: number
    repair_links: number
  }
}

export interface ReviewPlan {
  id: number
  方案编号: string
  status: string
  pending: boolean
  病害类型?: string
  处置措施?: string
  负责人?: string
  采用原写法?: string
  换算后毫米值?: string
  换算凭据编号?: string
  修补条件评估?: string
  credentials_valid: boolean
  verify_problems: string[]
  references: Array<{
    original_no: string
    field: string
    raw_text: string
    mm_value: string
    credential_id: string
  }>
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = (body as { detail?: { message?: string; code?: string } }).detail
    const message = detail?.message ?? `接口返回 ${response.status}`
    const error = new Error(message) as Error & { code?: string; status?: number }
    error.code = detail?.code
    error.status = response.status
    throw error
  }
  return body as T
}

function post<T>(path: string, payload: Record<string, unknown>): Promise<T> {
  return call<T>(path, { method: 'POST', body: JSON.stringify(payload) })
}

export const rutMigrationApi = {
  state: () => call<{ ok: boolean; state: MigrationState }>('/api/rut-migration/state'),
  switchMode: (mode: MigrationMode, reason: string, actor = '工作台操作员') =>
    post<{ ok: boolean; previous_mode: MigrationMode; state: MigrationState; message: string }>(
      '/api/rut-migration/switch',
      { mode, reason, actor },
    ),
  migrateOne: (originalNo: string) =>
    post<{ ok: boolean; duplicate: boolean; already_migrated?: boolean; receipt: MigrationReceipt; record: RutNewRecord; message: string }>(
      '/api/rut-migration/migrate-one',
      { original_no: originalNo, actor: '工作台迁移员' },
    ),
  migrateBatch: (originalNos?: string[]) =>
    post<{ ok: boolean; run_id: string; status: string; counts: Record<string, number>; message: string }>(
      '/api/rut-migration/migrate',
      originalNos ? { original_nos: originalNos, actor: '工作台迁移员' } : { actor: '工作台迁移员' },
    ),
  lookupReceipt: (originalNo: string) =>
    call<{ ok: boolean; receipt: MigrationReceipt }>(
      `/api/rut-migration/receipts/lookup?original_no=${encodeURIComponent(originalNo)}`,
    ),
  listReceipts: (originalNo?: string) =>
    call<{ ok: boolean; items: MigrationReceipt[]; total: number }>(
      `/api/rut-migration/receipts${originalNo ? `?original_no=${encodeURIComponent(originalNo)}` : ''}`,
    ),
  listRecords: () => call<{ ok: boolean; items: RutNewRecord[]; total: number }>('/api/rut-migration/records'),
  getCredential: (credentialId: string) =>
    call<{ ok: boolean; credential: CredentialView & { valid: boolean; verify_message: string } }>(
      `/api/rut-migration/credentials/${encodeURIComponent(credentialId)}`,
    ),
  registerReading: (values: Record<string, string>) =>
    post<{ ok: boolean; duplicate: boolean; receipt: MigrationReceipt; record: RutNewRecord; message: string }>(
      '/api/rut-migration/readings',
      { values, actor: values['负责人'] || '工作台检测员' },
    ),
  createRepairPlan: (payload: {
    方案编号: string
    references: Array<{ original_no: string; field?: string }>
    负责人?: string
    病害类型?: string
    处置措施?: string
  }) =>
    post<{ ok: boolean; message: string; entry: Record<string, unknown>; adoptions: Array<{ mm_value: string; raw_text: string }> }>(
      '/api/rut-migration/repair-plans',
      payload as unknown as Record<string, unknown>,
    ),
  confirmPlan: (repairId: number, actor = '工作台工程师') =>
    post<{ ok: boolean; message: string; entry: { id: number; status: string; [k: string]: unknown } }>(
      `/api/rut-migration/repair-plans/${repairId}/confirm`,
      { actor },
    ),
  reviewList: () =>
    call<{
      ok: boolean
      items: ReviewPlan[]
      total: number
      converted_readings: RutNewRecord[]
      unverified_readings: Array<{ record_no: string; depth_raw: string; depth_status: string }>
    }>('/api/rut-migration/review-list'),
}
