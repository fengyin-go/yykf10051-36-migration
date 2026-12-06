<template>
  <section class="page rut-mig-page" data-testid="rut-migration-page">
    <header class="page-head">
      <div>
        <h2>车辙读数单位迁移</h2>
        <p class="page-desc">
          旧库 cm / mm 原文迁移为可比毫米值并签发换算凭据；裸读数保留原文、标记未核定，不参与新决策。
          新存储可独立上线，切换支持混用与回滚旧入口。规则：{{ state?.rule_code ?? 'RUT-UNIT-MM-V1' }}
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" data-testid="reload-all" @click="reloadAll">刷新台账</button>
      </div>
    </header>

    <div v-if="banner" class="mig-banner" :class="bannerKind" data-testid="mig-banner">
      {{ banner }}
    </div>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">当前入口模式</span>
        <strong class="stat-value mode-badge" :data-mode="state?.mode">{{ modeLabel }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">新存储记录</span>
        <strong class="stat-value">{{ state?.counts.new_records ?? records.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">深度已换算(mm)</span>
        <strong class="stat-value">{{ state?.counts.converted_depth ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">深度未核定</span>
        <strong class="stat-value warn">{{ state?.counts.unverified_depth ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">迁移/确认回执</span>
        <strong class="stat-value">{{ state?.counts.receipts ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">凭据养护链接</span>
        <strong class="stat-value">{{ state?.counts.repair_links ?? 0 }}</strong>
      </article>
    </div>

    <div class="mode-bar">
      <span class="mode-hint">存储切换（中断后可恢复旧入口）：</span>
      <button
        v-for="m in modes"
        :key="m.key"
        class="btn"
        :class="{ primary: state?.mode === m.key }"
        type="button"
        :data-testid="`switch-${m.key}`"
        @click="switchMode(m.key)"
      >
        {{ m.label }}
      </button>
      <span v-if="state?.reason" class="mode-reason">最近切换原因：{{ state.reason }}（{{ state.actor }} · {{ state.updated_at }}）</span>
    </div>

    <!-- 旧库读数与单笔迁移 -->
    <h3 class="section-title">① 旧数据库车辙读数（旧入口原文，迁移不改写）</h3>
    <div class="table-scroll">
      <table class="data-table">
        <thead>
          <tr>
            <th>车辙编号（原编号）</th>
            <th>车辙深度原文</th>
            <th>车辙宽度原文</th>
            <th>数据来源 / 负责人</th>
            <th>旧状态</th>
            <th>迁移结果</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in legacyRut" :key="String(row.id)" :data-testid="`legacy-row-${String(row['车辙编号'])}`">
            <td>{{ row['车辙编号'] }}</td>
            <td><code class="raw-text">{{ row['车辙深度'] }}</code></td>
            <td><code class="raw-text">{{ row['车辙宽度'] }}</code></td>
            <td>{{ row['数据来源'] || row['负责人'] }}</td>
            <td>{{ row.status }}</td>
            <td>
              <span v-if="migratedMap[String(row['车辙编号'])]" class="mm-chip" :data-status="migratedMap[String(row['车辙编号'])].depth_status">
                {{ migratedMap[String(row['车辙编号'])].depth_status === 'unverified'
                  ? '未核定（无毫米值）'
                  : `${migratedMap[String(row['车辙编号'])].depth_mm ?? '—'} mm` }}
              </span>
              <span v-else class="muted">未迁移</span>
            </td>
            <td class="row-actions">
              <button
                class="link"
                type="button"
                :disabled="busyNo === String(row['车辙编号'])"
                :data-testid="`migrate-${String(row['车辙编号'])}`"
                @click="migrateOne(String(row['车辙编号']))"
              >
                {{ busyNo === String(row['车辙编号']) ? '迁移中…' : '迁移并签发凭据' }}
              </button>
            </td>
          </tr>
          <tr v-if="!legacyRut.length">
            <td colspan="7" class="empty-state">旧库暂无车辙记录</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="page-actions" style="margin: 10px 0 20px">
      <button class="btn primary" type="button" data-testid="migrate-all" :disabled="batchBusy" @click="migrateAll">
        {{ batchBusy ? '批量迁移中…' : '批量迁移 / 续跑（幂等）' }}
      </button>
    </div>

    <!-- 回执找回 -->
    <h3 class="section-title">② 迁移成功回执：按原编号找回（中断重启后仍可查、不重复迁移）</h3>
    <form class="filter-bar" @submit.prevent="lookup">
      <label class="filter-item" style="min-width: 260px">
        <span>原编号（车辙编号 / 旧记录 id / 回执编号）</span>
        <input v-model="lookupNo" data-testid="lookup-input" placeholder="例如 RUT-SC-NEW-22" />
      </label>
      <button class="btn primary" type="submit" data-testid="lookup-btn">找回回执</button>
      <button class="btn ghost" type="button" @click="loadReceipts()">列出全部回执</button>
    </form>
    <div v-if="lookupReceiptData" class="receipt-card" data-testid="receipt-card">
      <div class="receipt-head">
        <strong>回执 {{ lookupReceiptData.receipt_no }}</strong>
        <span class="receipt-kind">{{ lookupReceiptData.kind === 'new_confirm' ? '新记录确认' : '旧记录迁移' }}</span>
        <span class="receipt-status">{{ lookupReceiptData.status }}</span>
      </div>
      <p class="receipt-msg">{{ lookupReceiptData.message }}</p>
      <table class="mini-table">
        <thead><tr><th>字段</th><th>录入原写法</th><th>状态</th><th>毫米值</th><th>换算凭据</th></tr></thead>
        <tbody>
          <tr v-for="(adopt, field) in lookupReceiptData.adopted ?? {}" :key="field">
            <td>{{ field }}</td>
            <td><code>{{ adopt.raw }}</code></td>
            <td>{{ adopt.status }}</td>
            <td>{{ adopt.mm ?? '—' }}</td>
            <td class="cred-id">{{ adopt.credential_id ?? '—（未核定，不签发换算凭据）' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="receiptList.length && !lookupReceiptData" class="table-scroll">
      <table class="data-table">
        <thead><tr><th>回执编号</th><th>类型</th><th>原编号</th><th>行状态</th><th>时间</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="r in receiptList" :key="r.receipt_no">
            <td class="cred-id">{{ r.receipt_no }}</td>
            <td>{{ r.kind }}</td>
            <td>{{ r.source_no }}</td>
            <td>{{ r.record_status }}</td>
            <td>{{ r.created_at }}</td>
            <td>{{ r.message }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 新存储毫米记录 -->
    <h3 class="section-title">③ 新存储：可比毫米值 + 换算凭据（原文永久留存）</h3>
    <div class="table-scroll">
      <table class="data-table" data-testid="new-records-table">
        <thead>
          <tr>
            <th>车辙编号</th><th>来源</th><th>深度原文</th><th>深度 mm</th><th>深度核定</th><th>深度凭据</th>
            <th>宽度原文</th><th>宽度 mm</th><th>宽度核定</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="rec in records" :key="rec.record_no" :data-testid="`record-${rec.record_no}`">
            <td>{{ rec.record_no }}</td>
            <td>{{ rec.origin === 'new_inspection' ? '新检测确认' : '旧库迁移' }}</td>
            <td><code class="raw-text">{{ rec.depth_raw }}</code></td>
            <td><strong>{{ rec.depth_mm ?? '—' }}</strong></td>
            <td><span class="mm-chip" :data-status="rec.depth_status">{{ statusLabel(rec.depth_status) }}</span></td>
            <td class="cred-id">
              <button v-if="rec.depth_credential_id" class="link" type="button"
                      @click="showCredential(String(rec.depth_credential_id))">{{ String(rec.depth_credential_id).slice(0, 18) }}…</button>
              <span v-else>—</span>
            </td>
            <td><code class="raw-text">{{ rec.width_raw || '—' }}</code></td>
            <td>{{ rec.width_mm ?? '—' }}</td>
            <td><span class="mm-chip" :data-status="rec.width_status">{{ statusLabel(rec.width_status) }}</span></td>
          </tr>
          <tr v-if="!records.length"><td colspan="9" class="empty-state">新存储暂无记录，请先迁移或登记新读数</td></tr>
        </tbody>
      </table>
    </div>
    <div v-if="credentialDetail" class="receipt-card" data-testid="credential-card">
      <div class="receipt-head">
        <strong>车辙单位换算凭据 {{ credentialDetail.credential_id }}</strong>
        <span class="receipt-status" :data-valid="credentialDetail.valid">{{ credentialDetail.valid ? '有效（完整性复验通过）' : '无效' }}</span>
      </div>
      <p class="receipt-msg">{{ credentialDetail.verify_message }}</p>
      <dl class="cred-grid">
        <div><dt>规则</dt><dd>{{ credentialDetail.rule_code }} / {{ credentialDetail.rule_name }}</dd></div>
        <div><dt>原文</dt><dd><code>{{ credentialDetail.source_text }}</code></dd></div>
        <div><dt>换算</dt><dd>{{ credentialDetail.source_value }} {{ credentialDetail.source_unit }} × {{ credentialDetail.factor_to_mm }} = {{ credentialDetail.mm_value }} mm</dd></div>
        <div><dt>签发时间</dt><dd>{{ credentialDetail.issued_at }}</dd></div>
      </dl>
    </div>

    <!-- 新读数登记（22mm 场景） -->
    <h3 class="section-title">④ 切换窗口新检测员确认读数（新入口登记，自动换算留凭据）</h3>
    <form class="analysis-form" data-testid="new-reading-form" @submit.prevent="submitReading">
      <label>车辙编号<input v-model="readingForm['车辙编号']" data-testid="reading-no" placeholder="RUT-SC-NEW-22" /></label>
      <label>车辙深度原文<input v-model="readingForm['车辙深度']" data-testid="reading-depth" placeholder="22 mm" /></label>
      <label>车辙宽度原文<input v-model="readingForm['车辙宽度']" data-testid="reading-width" placeholder="180 mm" /></label>
      <label>检测员 / 负责人<input v-model="readingForm['负责人']" data-testid="reading-inspector" placeholder="陈一（另一位检测员）" /></label>
      <label>路段编号<input v-model="readingForm['路段编号']" data-testid="reading-segment" placeholder="SG-RUT-01" /></label>
      <button class="btn" type="button" @click="fill22">填入 22 mm 场景</button>
      <button class="btn primary" type="submit" :disabled="readingBusy" data-testid="reading-submit">
        {{ readingBusy ? '提交中…' : '确认新记录' }}
      </button>
    </form>

    <!-- 养护方案待审清单 -->
    <h3 class="section-title">⑤ 养护方案待审清单：凭换算凭据立项，工程师确认修补条件</h3>
    <form class="analysis-form" data-testid="plan-form" @submit.prevent="submitPlan">
      <label>方案编号<input v-model="planForm['方案编号']" data-testid="plan-no" placeholder="REPA-NEW-22" /></label>
      <label>引用车辙原编号
        <select v-model="planForm.original_no" data-testid="plan-ref">
          <option value="">选择新存储记录…</option>
          <option v-for="rec in eligibleRecords" :key="rec.record_no" :value="rec.record_no">
            {{ rec.record_no }}（深度 {{ rec.depth_raw }} → {{ rec.depth_mm ?? '未核定' }} mm）
          </option>
        </select>
      </label>
      <label>工程师<input v-model="planForm['负责人']" data-testid="plan-owner" placeholder="工程师" /></label>
      <button class="btn primary" type="submit" :disabled="planBusy" data-testid="plan-submit">
        {{ planBusy ? '立项中…' : '凭据立项并入待审清单' }}
      </button>
    </form>
    <div class="table-scroll">
      <table class="data-table" data-testid="review-table">
        <thead>
          <tr>
            <th>方案编号</th><th>状态</th><th>采用原写法</th><th>采用毫米</th><th>修补条件评估</th>
            <th>凭据复验</th><th>工程师动作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="plan in reviewPlans" :key="plan.id" :data-testid="`review-${plan.id}`">
            <td>{{ plan['方案编号'] }}</td>
            <td>{{ plan.status }}</td>
            <td><code class="raw-text">{{ plan['采用原写法'] }}</code></td>
            <td><strong>{{ plan['换算后毫米值'] }}</strong></td>
            <td class="condition-cell">{{ plan['修补条件评估'] }}</td>
            <td>
              <span class="mm-chip" :data-status="plan.credentials_valid ? 'converted' : 'invalid'">
                {{ plan.credentials_valid ? '全部有效' : '校验未过' }}
              </span>
              <div v-if="plan.verify_problems.length" class="error-text">{{ plan.verify_problems.join('；') }}</div>
            </td>
            <td class="row-actions">
              <button
                v-if="plan.status !== '已确认' && plan.status !== '已撤回'"
                class="link"
                type="button"
                :disabled="confirmBusyId === plan.id"
                :data-testid="`confirm-plan-${plan.id}`"
                @click="confirmPlan(plan.id)"
              >
                {{ confirmBusyId === plan.id ? '确认中…' : '按凭据确认修补条件' }}
              </button>
              <span v-else class="muted">已办结</span>
            </td>
          </tr>
          <tr v-if="!reviewPlans.length"><td colspan="7" class="empty-state">暂无凭据立项的养护方案</td></tr>
        </tbody>
      </table>
    </div>

    <!-- 历史养护方案原写法回查 -->
    <h3 class="section-title">⑥ 历史养护方案回查：续办人可查到实际采用的原写法（回滚后字段仍在）</h3>
    <div class="table-scroll">
      <table class="data-table" data-testid="history-table">
        <thead>
          <tr><th>历史方案编号</th><th>状态</th><th>引用车辙编号</th><th>实际采用原写法</th><th>采用状态说明</th><th>负责人</th></tr>
        </thead>
        <tbody>
          <tr v-for="h in historyPlans" :key="String(h.id)" :data-testid="`history-${String(h['方案编号'])}`">
            <td>{{ h['方案编号'] }}</td>
            <td>{{ h.status }}</td>
            <td>{{ h['引用车辙编号'] }}</td>
            <td><code class="raw-text">{{ h['采用原写法'] }}</code></td>
            <td class="condition-cell">{{ h['采用读数状态'] }}</td>
            <td>{{ h['负责人'] }}</td>
          </tr>
          <tr v-if="!historyPlans.length"><td colspan="6" class="empty-state">暂无带原写法留痕的历史方案</td></tr>
        </tbody>
      </table>
    </div>

    <footer class="page-foot">
      <span>车辙单位迁移工作台 · 规则 {{ state?.rule_code ?? 'RUT-UNIT-MM-V1' }} · 新表为追加式，旧模块原文与旧版部署可回滚</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { listEntries } from '@/api/backend-service'
import {
  rutMigrationApi,
  type CredentialView,
  type MigrationReceipt,
  type MigrationState,
  type RutNewRecord,
  type ReviewPlan,
} from '@/api/rut-migration'
import type { EntryRow } from '@/data/types'

const modes = [
  { key: 'new' as const, label: '进入新存储' },
  { key: 'mixed' as const, label: '混用期' },
  { key: 'legacy' as const, label: '恢复旧入口 / 回滚' },
]

const state = ref<MigrationState | null>(null)
const legacyRut = ref<EntryRow[]>([])
const records = ref<RutNewRecord[]>([])
const reviewPlans = ref<ReviewPlan[]>([])
const historyPlans = ref<EntryRow[]>([])
const receiptList = ref<MigrationReceipt[]>([])
const lookupReceiptData = ref<MigrationReceipt | null>(null)
const credentialDetail = ref<(CredentialView & { valid: boolean; verify_message: string }) | null>(null)
const migratedMap = ref<Record<string, RutNewRecord>>({})

const lookupNo = ref('RUT-SC-NEW-22')
const banner = ref('')
const bannerKind = ref<'ok' | 'err'>('ok')
const busyNo = ref('')
const batchBusy = ref(false)
const readingBusy = ref(false)
const planBusy = ref(false)
const confirmBusyId = ref<number | null>(null)

const readingForm = ref<Record<string, string>>({
  车辙编号: 'RUT-SC-NEW-22',
  车辙深度: '22 mm',
  车辙宽度: '180 mm',
  负责人: '陈一（另一位检测员）',
  路段编号: 'SG-RUT-01',
})
const planForm = ref<Record<string, string>>({ 方案编号: 'REPA-WEB-22', original_no: 'RUT-SC-NEW-22', 负责人: '工程师' })

const modeLabel = computed(() => state.value?.mode_label ?? '加载中…')
const eligibleRecords = computed(() =>
  records.value.filter((r) => r.depth_status === 'converted' && r.depth_mm !== null),
)

function flash(message: string, kind: 'ok' | 'err' = 'ok') {
  banner.value = message
  bannerKind.value = kind
  window.setTimeout(() => {
    if (banner.value === message) banner.value = ''
  }, 6000)
}

function statusLabel(status: string): string {
  switch (status) {
    case 'converted': return '已换算(mm)'
    case 'unverified': return '未核定'
    case 'invalid': return '无法识别'
    case 'missing': return '未填写'
    default: return status
  }
}

async function loadState() {
  const res = await rutMigrationApi.state()
  state.value = res.state
}

async function loadLegacy() {
  const page = await listEntries('rut', {})
  legacyRut.value = page.items
}

async function loadRecords() {
  const res = await rutMigrationApi.listRecords()
  records.value = res.items
  const map: Record<string, RutNewRecord> = {}
  for (const rec of res.items) map[rec.record_no] = rec
  migratedMap.value = map
}

async function loadReview() {
  const res = await rutMigrationApi.reviewList()
  reviewPlans.value = res.items
}

async function loadHistory() {
  const page = await listEntries('repair', {})
  historyPlans.value = page.items.filter(
    (row) => String(row['方案编号'] ?? '').startsWith('REPA-HIST-'),
  )
}

async function loadReceipts() {
  lookupReceiptData.value = null
  const res = await rutMigrationApi.listReceipts()
  receiptList.value = res.items.slice().reverse()
}

async function reloadAll() {
  await Promise.all([loadState(), loadLegacy(), loadRecords(), loadReview(), loadHistory()])
}

async function switchMode(mode: 'legacy' | 'mixed' | 'new') {
  try {
    const res = await rutMigrationApi.switchMode(
      mode,
      mode === 'legacy' ? '工作台：中断后恢复旧入口 / 回滚' : mode === 'new' ? '工作台：进入新存储' : '工作台：存量混用',
    )
    state.value = res.state
    flash(res.message)
  } catch (error) {
    flash(error instanceof Error ? error.message : '模式切换失败', 'err')
  }
}

async function migrateOne(no: string) {
  busyNo.value = no
  try {
    const res = await rutMigrationApi.migrateOne(no)
    flash(res.message)
    await Promise.all([loadState(), loadRecords()])
    lookupReceiptData.value = res.receipt
    receiptList.value = []
  } catch (error) {
    flash(error instanceof Error ? error.message : '迁移失败', 'err')
  } finally {
    busyNo.value = ''
  }
}

async function migrateAll() {
  batchBusy.value = true
  try {
    const res = await rutMigrationApi.migrateBatch()
    flash(res.message)
    await Promise.all([loadState(), loadRecords()])
  } catch (error) {
    flash(error instanceof Error ? error.message : '批量迁移失败', 'err')
  } finally {
    batchBusy.value = false
  }
}

async function lookup() {
  const no = lookupNo.value.trim()
  if (!no) return
  try {
    const res = await rutMigrationApi.lookupReceipt(no)
    lookupReceiptData.value = res.receipt
    receiptList.value = []
    flash(`已按原编号 ${no} 找回回执 ${res.receipt.receipt_no}`)
  } catch (error) {
    lookupReceiptData.value = null
    flash(error instanceof Error ? error.message : '回执未找到', 'err')
  }
}

async function showCredential(id: string) {
  try {
    const res = await rutMigrationApi.getCredential(id)
    credentialDetail.value = res.credential
  } catch (error) {
    flash(error instanceof Error ? error.message : '凭据读取失败', 'err')
  }
}

function fill22() {
  readingForm.value = {
    车辙编号: 'RUT-SC-NEW-22',
    车辙深度: '22 mm',
    车辙宽度: '180 mm',
    负责人: '陈一（另一位检测员）',
    路段编号: 'SG-RUT-01',
  }
  planForm.value.original_no = 'RUT-SC-NEW-22'
  planForm.value['方案编号'] = 'REPA-WEB-22'
}

async function submitReading() {
  readingBusy.value = true
  try {
    const values = Object.fromEntries(Object.entries(readingForm.value).filter(([, v]) => v.trim() !== ''))
    const res = await rutMigrationApi.registerReading(values)
    flash(res.message)
    await Promise.all([loadState(), loadRecords()])
    lookupNo.value = String(values['车辙编号'] ?? '')
    await lookup()
  } catch (error) {
    flash(error instanceof Error ? error.message : '新记录登记失败', 'err')
  } finally {
    readingBusy.value = false
  }
}

async function submitPlan() {
  const no = planForm.value.original_no
  if (!planForm.value['方案编号'].trim() || !no) {
    flash('请填写方案编号并选择一个有有效毫米凭据的车辙记录', 'err')
    return
  }
  planBusy.value = true
  try {
    const res = await rutMigrationApi.createRepairPlan({
      方案编号: planForm.value['方案编号'].trim(),
      references: [{ original_no: no, field: '车辙深度' }],
      负责人: planForm.value['负责人'],
    })
    flash(res.message)
    planForm.value['方案编号'] = ''
    await Promise.all([loadReview(), loadState()])
  } catch (error) {
    flash(error instanceof Error ? error.message : '凭据立项失败', 'err')
  } finally {
    planBusy.value = false
  }
}

async function confirmPlan(id: number) {
  confirmBusyId.value = id
  try {
    const res = await rutMigrationApi.confirmPlan(id)
    flash(res.message)
    await Promise.all([loadReview(), loadState()])
  } catch (error) {
    flash(error instanceof Error ? error.message : '确认失败', 'err')
    await loadReview()
  } finally {
    confirmBusyId.value = null
  }
}

onMounted(async () => {
  try {
    await reloadAll()
    await loadReceipts()
  } catch (error) {
    flash(error instanceof Error ? error.message : '迁移台账加载失败，请确认后端已启动', 'err')
  }
})
</script>

<style scoped>
.rut-mig-page .section-title {
  margin: 22px 0 10px;
  font-size: 16px;
  color: #193e32;
}
.mig-banner {
  border-radius: 8px;
  padding: 10px 14px;
  margin: 10px 0 4px;
  font-size: 13px;
  border: 1px solid;
}
.mig-banner.ok { background: #eef7f0; border-color: #b7dcc2; color: #1c6b3a; }
.mig-banner.err { background: #fdf1ef; border-color: #f0c2bb; color: #b42318; }
.mode-badge { font-size: 18px !important; }
.mode-badge[data-mode='new'] { color: #175849; }
.mode-badge[data-mode='legacy'] { color: #8a5a12; }
.mode-badge[data-mode='mixed'] { color: #1f6feb; }
.stat-value.warn { color: #b42318; }
.mode-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  margin: 12px 0;
}
.mode-hint { font-size: 13px; color: var(--muted); }
.mode-reason { font-size: 12px; color: var(--muted); flex-basis: 100%; }
.raw-text {
  font-family: 'IBM Plex Mono', ui-monospace, monospace;
  background: #f1f4f2;
  padding: 2px 6px;
  border-radius: 4px;
  white-space: nowrap;
}
.cred-id { font-family: ui-monospace, monospace; font-size: 12px; color: #344e40; word-break: break-all; }
.muted { color: var(--muted); font-size: 12px; }
.mm-chip {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  background: #e6ede7;
  color: #344e40;
  white-space: nowrap;
}
.mm-chip[data-status='converted'] { background: #dce9cc; color: #163e32; font-weight: 600; }
.mm-chip[data-status='unverified'] { background: #fdeed3; color: #8a5a12; font-weight: 600; }
.mm-chip[data-status='invalid'] { background: #fde2dd; color: #b42318; }
.receipt-card {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  margin: 10px 0;
}
.receipt-head { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.receipt-kind, .receipt-status {
  font-size: 12px;
  padding: 2px 10px;
  border-radius: 999px;
  background: #e6ede7;
  color: #344e40;
}
.receipt-status[data-valid='true'] { background: #dce9cc; color: #163e32; }
.receipt-status[data-valid='false'] { background: #fde2dd; color: #b42318; }
.receipt-msg { font-size: 13px; color: #334; margin: 8px 0; }
.mini-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.mini-table th, .mini-table td { border: 1px solid var(--border); padding: 6px 8px; text-align: left; }
.cred-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 8px; margin: 0; }
.cred-grid dt { font-size: 12px; color: var(--muted); }
.cred-grid dd { margin: 2px 0 0; font-size: 13px; }
.condition-cell { font-size: 12px; min-width: 18em; color: #40564b; }
</style>
