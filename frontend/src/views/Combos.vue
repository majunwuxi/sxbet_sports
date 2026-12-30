<script setup lang="ts">
import { computed, onBeforeUnmount, onDeactivated, onActivated, onMounted, ref } from 'vue'
import { formatDateTime } from '../utils/format'
import { api } from '../api'
import { csrfHeaders, session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { type ParlayDraftLeg, readComboDraft, saveComboDraft } from '../utils/comboDraft'
import { listenParlay } from '../utils/parlayFeed'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

const menuOpen = ref(false)
const wallets = ref<any[]>([])
const wallet = ref('')
const legs = ref<ParlayDraftLeg[]>([])
const stakeAmount = ref('5')

const parlays = ref<any[]>([])
const executionEnabled = ref(false)
const message = ref('')
const busy = ref(false)
const quoting = ref('')
const quoteError = ref<Record<string, string>>({})
const signOut = useSignOut(message)

const hashes = ref<Record<string,string>>({})
const validHash = (v:string) => /^0x[0-9a-fA-F]{64}$/.test(v.trim())
const validStake = computed(() => /^\d+(?:\.\d{1,6})?$/.test(stakeAmount.value.trim()) && Number(stakeAmount.value)>0)
const canCreate = computed(() => !busy.value && !active.value && !!wallet.value && validStake.value && legs.value.length>=2 && legs.value.length<=10)
const states:Record<string,string> = {requesting:'待询价',quoted:'已报价',executing:'提交中',confirmed:'已确认',expired:'已过期',failed:'失败',unknown:'待核实',rejected:'已拒绝'}
function marketName(question:string) {
  const text = (question || '').split(/[:：]/).pop()?.trim() || ''
  return text.split(' · ')[0].replace(/让分盘 .*/, '让分盘')
}
function restoreDraft() {
  legs.value = readComboDraft().map(leg => {
    const price = Number((leg as ParlayDraftLeg & {reference_price?:string}).reference_price)
    if (!leg.reference_decimal_odds && price > 0 && price < 1) {
      return {...leg, reference_decimal_odds: (1/price).toFixed(8)}
    }
    return leg
  })
}
const combinedRefOdds = computed(() => {
  if (legs.value.length < 2) return null
  let total = 1
  for (const leg of legs.value) {
    const o = Number(leg.reference_decimal_odds)
    if (!Number.isFinite(o) || o <= 1) return null
    total *= o
  }
  return total.toFixed(4)
})

const estimatedPayout = computed(() => {
  const s = Number(stakeAmount.value)
  const o = Number(combinedRefOdds.value)
  return Number.isFinite(s) && s > 0 && Number.isFinite(o) && o > 1 ? (s * o).toFixed(4) : null
})

function removeLeg(index: number) {
  legs.value.splice(index, 1)
  saveComboDraft(legs.value)
}

function clearDraft() {
  legs.value = []
  saveComboDraft([])
}

async function load() {
  restoreDraft()
  try {
    const [w, p] = await Promise.all([api('/wallets'), api('/parlays')])
    wallets.value = Array.isArray(w) ? w : (w?.items || [])
    if (!wallets.value.some(w => w.id === wallet.value)) wallet.value = ''
    if (wallets.value.length && !wallet.value) wallet.value = wallets.value[0].id
    parlays.value = p?.items || []
    for (const p of parlays.value) hashes.value[p.id] = p.parlay_market_hash || ''
    executionEnabled.value = Boolean(p?.execution_enabled)
  } catch (e) {
    message.value = e instanceof Error ? e.message : '加载串关数据失败'
  }
}

async function createDraft() {
  if (!canCreate.value) return
  busy.value = true
  message.value = ''
  try {
    const resp = await api('/parlays', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Idempotency-Key': crypto.randomUUID(),
        ...csrfHeaders(),
      },
      body: JSON.stringify({
        wallet_id: wallet.value,
        stake_amount: stakeAmount.value.trim(),
        legs: legs.value.map((l) => ({
          market_link_id: l.market_link_id,
          outcome_id: l.outcome_id,
          reference_decimal_odds: l.reference_decimal_odds || null,
        })),
      }),
    })
    if (resp?.parlay) {
      parlays.value.unshift(resp.parlay)
      hashes.value[resp.parlay.id] = resp.parlay.parlay_market_hash || ''
      clearDraft()
      busy.value = false
      await directQuote(resp.parlay.id)
    }
  } catch (e) {
    message.value = e instanceof Error ? e.message : '创建串关失败'
  } finally {
    busy.value = false
  }
}

const now = ref(Date.now())
const active = ref('')
const phase = ref('')
const candidate = ref('')
const sizeVerified = ref(false)
const deadline = ref(0)
let stopFeed: (() => void) | undefined
let clock: number | undefined
function seconds(end: number) {
  return Math.max(0, Math.floor((end - now.value) / 1000)) || 0
}
function recordState(item: any) {
  if (item.state !== 'quoted') return states[item.state] || item.state
  if (!item.quoted_percentage_odds) return '待询价'
  return seconds(Date.parse(item.quote_expires_at)) ? '已报价' : '报价已过期'
}
function resetFeed() {
  stopFeed?.()
  active.value = candidate.value = phase.value = ''
}
function startFeed(item: any) {
  resetFeed()
  active.value = item.id
  phase.value = 'connecting'
  stopFeed = listenParlay(item, () => phase.value = 'ready', (hash, verified) => {
    if (!hash) {
      phase.value = 'failed'
      return
    }
    sizeVerified.value = verified === true
    candidate.value = hash
    deadline.value = Date.now() + 55000
    phase.value = 'matched'
  })
}
function startClock() {
  now.value = Date.now()
  clock ??= window.setInterval(() => now.value = Date.now(), 500)
}
function cleanup() {
  resetFeed()
  clearInterval(clock)
  clock = undefined
}
onMounted(startClock)
onActivated(startClock)
onDeactivated(cleanup)
onBeforeUnmount(cleanup)

async function directQuote(id: string) {
  if (busy.value) return
  busy.value = true
  quoting.value = id
  message.value = '正在向 SX Bet 询价，尚未下单。'
  quoteError.value[id] = ''
  try {
    const updated = await api('/parlays/' + encodeURIComponent(id) + '/rfq', {
      method: 'POST', headers: csrfHeaders(),
    })
    hashes.value[id] = updated.parlay_market_hash
    parlays.value = parlays.value.map(item => item.id === id ? updated : item)
    message.value = '已获取报价，请在下方核对赔率及本金后确认。尚未下单。'
  } catch (e) {
    const reason = e instanceof Error ? e.message : '获取报价失败'
    quoteError.value[id] = reason
    message.value = reason + '。记录已保留，尚未下单。'
  } finally {
    quoting.value = ''
    busy.value = false
  }
}

async function bindQuote(id: string, hash:string, ttl = 45) {
  if (active.value === id) ttl = Math.floor((deadline.value - Date.now()) / 1000)
  if (ttl <= 0) return
  if (busy.value || !validHash(hash)) return
  busy.value = true
  message.value = ''
  try {
    const updated = await api(`/parlays/${encodeURIComponent(id)}/quote`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...csrfHeaders() },
      body: JSON.stringify({ parlay_market_hash: hash.trim(), remaining_seconds: ttl }),
    })
    quoteError.value[id] = ''
    if (active.value === id) resetFeed()
    hashes.value[id] = updated.parlay_market_hash
    parlays.value = parlays.value.map((item) => (item.id === id ? updated : item))
  } catch (e) {
    message.value = e instanceof Error ? e.message : '获取报价失败'
  } finally {
    busy.value = false
  }
}

async function executeParlay(item: any) {
  const id = item.id
  if (!(Date.parse(item.quote_expires_at) > Date.now() + 1000)) return
  if (busy.value || !executionEnabled.value) return
  busy.value = true
  message.value = ''
  try {
    const updated = await api(`/parlays/${encodeURIComponent(id)}/execute`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...csrfHeaders() },
      body: JSON.stringify({ parlay_market_hash: item.parlay_market_hash, percentage_odds: item.quoted_percentage_odds }),
    })
    parlays.value = parlays.value.map((item) => (item.id === id ? updated : item))
  } catch (e) {
    message.value = e instanceof Error ? e.message : '串关提交失败'
  } finally {
    busy.value = false
  }
}

onActivated(restoreDraft)

onMounted(() => {
  void load()
})
</script>


<template>
  <div class="app-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace tickets">
      <AppTopbar breadcrumb="赛事与下单 / 串关交易" :username="session.username" @sign-out="signOut" />
      <header class="headline">
        <h1>串关交易</h1>
        <span class="mode" :class="{live:executionEnabled}">{{ executionEnabled?'实盘已启用':'仅询价模式' }}</span>
        <a class="external" href="https://sx.bet/" target="_blank" rel="noopener noreferrer">前往 SX Bet 询价 ↗</a>
      </header>
      <p v-if="message" role="status" class="notice">{{ message }}</p>
      <div class="columns">
        <section class="panel picks">
          <header class="panel-head">
            <svg viewBox="0 0 24 24"><path d="m3 7 9-5 9 5-9 5zM3 12l9 5 9-5M3 17l9 5 9-5"/></svg>
            <h2>我的串关单</h2><b class="count">{{ legs.length }}</b>
            <button v-if="legs.length" class="quiet" :disabled="busy" @click="clearDraft">清空草稿</button>
          </header>
          <ol class="leg-list">
            <li v-for="(leg,i) in legs" :key="leg.market_hash">
              <b class="num">{{ i+1 }}</b>
              <div class="pick">
                <time v-if="leg.starts_at">{{ formatDateTime(leg.starts_at) }} 北京时间</time>
                <h3>{{ leg.home }} <em>VS</em> {{ leg.away }}</h3>
                <div class="selection">
                  <span v-if="marketName(leg.market_question)">{{ marketName(leg.market_question) }}</span>
                  <strong>{{ leg.outcome_label }}</strong>
                  <b v-if="leg.reference_decimal_odds" class="odds">× {{ Number(leg.reference_decimal_odds).toFixed(3) }}</b>
                </div>
              </div>
              <button class="remove" :disabled="busy" :aria-label="'移除 '+leg.outcome_label" title="移除" @click="removeLeg(i)">×</button>
            </li>
          </ol>
          <p v-if="!legs.length" class="empty">串关单还是空的，请先选择至少两个不同盘口。</p>
          <RouterLink class="add" to="/quick-combo">＋　继续选择盘口</RouterLink>
        </section>

        <section class="panel checkout">
          <div class="summary">
            <svg viewBox="0 0 190 160" aria-hidden="true"><g transform="rotate(-23 95 80)">
              <rect x="30" y="-30" width="142" height="235" rx="2"/><path d="M30 88h142M61-30v48h80v-48M61 205v-48h80v48"/>
              <circle cx="101" cy="88" r="27"/><circle cx="101" cy="88" r="2"/>
            </g></svg>
            <div>参考返还 <small>含本金</small></div>
            <strong>{{ validStake && estimatedPayout ? Number(estimatedPayout).toFixed(2) : '—' }}</strong> USDC
            <footer>单项赔率乘积 <b>{{ combinedRefOdds ? '× '+combinedRefOdds : '待报价' }}</b></footer>
          </div>
          <div class="controls">
            <label>交易钱包
              <select v-model="wallet" :disabled="busy">
                <option v-if="!wallets.length" value="">暂无可用钱包</option>
                <option v-for="w in wallets" :key="w.id" :value="w.id">{{ w.label }}</option>
              </select>
            </label>
            <label>本金
              <span class="amount"><input v-model="stakeAmount" :disabled="busy" type="text" inputmode="decimal" maxlength="40" placeholder="0.00" /><b>USDC</b></span>
            </label>
            <div class="presets">
              <button v-for="amount in [1,5,10,20]" :key="amount" :disabled="busy" :aria-pressed="Number(stakeAmount)===amount" @click="stakeAmount=String(amount)">{{ amount }}</button>
            </div>
            <small v-if="!validStake" class="error">请输入正数，最多 6 位小数。</small>
            <button class="action" :disabled="!canCreate" @click="createDraft">{{ busy?'处理中…':'创建并获取报价' }}</button>
            <small class="hint">{{ legs.length < 2 ? '至少选择 2 个不同盘口' : '询价不会下单。返还按单项赔率估算，以实际报价为准。' }}</small>
          </div>
        </section>
      </div>

      <section class="panel history">
        <header class="panel-head">
          <svg viewBox="0 0 24 24"><path d="M3 10a9 9 0 1 1 2 8M3 4v6h6M12 7v6l4 2"/></svg>
          <h2>串关记录</h2>
          <button class="quiet" :disabled="busy" @click="load">刷新记录</button>
        </header>
        <div v-if="!parlays.length" class="empty">暂无记录，创建后的串关单会显示在这里。</div>
        <article v-for="item in parlays" :key="item.id">
          <div class="record">
            <strong>{{ item.leg_count }} 串 1</strong>
            <time>{{ formatDateTime(item.created_at) }}</time>
            <b>{{ item.stake_amount }} {{ item.base_token_symbol }}</b>
            <span class="state">{{ recordState(item) }}</span>
            <span v-if="item.error_code" class="error">{{ item.error_code }}</span>
            <span v-if="item.pnl?.label">{{ item.pnl.label }}</span>
          </div>
          <div v-for="leg in item.legs" :key="leg.id" class="history-leg">
            <span>{{ leg.home }} <em>VS</em> {{ leg.away }}</span>
            <strong>{{ marketName(leg.market_question) }} · {{ leg.outcome_label }}</strong>
            <small>{{ ({won:'已赢',lost:'已输',push:'走盘',void:'无效'} as Record<string,string>)[leg.settlement_outcome] || '待结算' }}</small>
          </div>
          <p v-if="item.quoted_decimal_odds">报价赔率 <strong>× {{ item.quoted_decimal_odds }}</strong>　预计返还 <strong>{{ item.expected_payout }} {{ item.base_token_symbol }}</strong></p>
          <div v-if="['requesting','quoted'].includes(item.state)" class="binding">
            <template v-if="active === item.id">
              <div class="feed">
                <span v-if="phase === 'connecting'">正在连接 SX Bet…</span>
                <span v-else-if="phase === 'ready'">监听中 · 请在 2 分钟内到 <a href="https://sx.bet/" target="_blank" rel="noopener noreferrer">SX Bet ↗</a> 选择相同盘口和方向，如需输入本金请保持一致，再点击 Request parlay。请保留本页。</span>
                <span v-else-if="phase === 'failed'">连接中断或超时，未匹配到完整询价。请重新监听后再询价。</span>
                <template v-else-if="seconds(deadline)">
                  <span>发现相同组合的公开询价。{{ sizeVerified ? '本金一致。' : '官方未提供本金，无法核对金额。' }}无法确认发起人，请核对你刚在官网提交的组合。约剩 {{ seconds(deadline) }} 秒</span>
                  <button class="outline" :disabled="busy" @click="bindQuote(item.id, candidate, seconds(deadline))">确认匹配并获取报价</button>
                </template>
                <span v-else>候选已过期，请重新监听并询价。</span>
                <button class="outline" :disabled="busy" @click="resetFeed">关闭</button>
              </div>
            </template>
            <template v-else>
              <p v-if="quoteError[item.id]" role="alert" class="error">{{ quoteError[item.id] }}</p>
              <button class="outline" :disabled="busy || !!active" @click="directQuote(item.id)">
                {{ quoting === item.id ? '询价中…' : item.quoted_percentage_odds && seconds(Date.parse(item.quote_expires_at)) ? '刷新报价' : '直接获取报价' }}
              </button>
              <button class="outline" :disabled="busy || !!active" @click="startFeed(item)">开启询价监听</button>
              <template v-if="item.quoted_percentage_odds">
                <span>本地有效期 {{ seconds(Date.parse(item.quote_expires_at)) }} 秒</span>
                <button class="action" :disabled="busy || !!quoteError[item.id] || !executionEnabled || !seconds(Date.parse(item.quote_expires_at))" @click="executeParlay(item)">确认提交串关</button>
              </template>
              <details>
                <summary>手动获取报价</summary>
                <input v-model="hashes[item.id]" :disabled="busy" aria-label="SX Bet 临时串关市场哈希" placeholder="市场哈希 0x…" />
                <button class="outline" :disabled="busy || !validHash(hashes[item.id] || '')" @click="bindQuote(item.id, hashes[item.id])">获取报价</button>
              </details>
            </template>
          </div>
          <details v-else-if="item.parlay_market_hash"><summary>市场哈希</summary>{{ item.parlay_market_hash }}</details>
        </article>
      </section>
    </main>
  </div>
</template>

<style scoped>
.tickets { --muted:#647b75; --rule:#e3ece8; --ink:#123930; color:var(--ink); padding-bottom:60px }
.headline,.panel-head,.selection,.record,.history-leg,.binding,.summary footer { display:flex; align-items:center; gap:10px; flex-wrap:wrap }
.headline { margin:28px 0 20px; gap:14px }
.tickets h1,.tickets h2,.tickets h3 { margin:0; color:var(--ink); line-height:1.4 }
.tickets h1 { font-size:28px; letter-spacing:-1px }
.tickets h2 { font-size:17px }
.tickets h3 { font-size:17px; margin:4px 0 12px }
.mode,.state,.count { background:#edf3f1; border-radius:24px; padding:5px 10px; font-size:12px; font-weight:650; color:#47655b }
.live,.count { background:#ddf5e9; color:#086649 }
.mode::before { content:''; display:inline-block; width:7px; height:7px; background:currentColor; border-radius:50%; margin-right:6px; vertical-align:1px }
.external,.quiet { font-size:13px; margin-left:auto; text-decoration:none; color:var(--action); font-weight:600 }
.tickets button { font:inherit; cursor:pointer }
.tickets button:disabled { opacity:.5; cursor:not-allowed }
.tickets .quiet { background:none; border:0; padding:6px 0; font-size:13px; color:var(--muted) }
.tickets .quiet:hover,.external:hover { text-decoration:underline; color:var(--action) }
.columns { display:grid; grid-template-columns:minmax(0,1.65fr) minmax(300px,1fr); gap:20px; align-items:start }
.panel { min-width:0; background:white; border:1px solid #dbe7e1; box-shadow:var(--lift); border-radius:17px; overflow:hidden; font-size:14px }
.panel-head { border-bottom:1px solid var(--rule); padding:17px 23px }
.panel-head svg { stroke:var(--action); fill:none; stroke-width:1.9; stroke-linecap:round; stroke-linejoin:round; width:21px }
.leg-list { list-style:none; margin:0; padding:0 23px }
.leg-list li { display:flex; align-items:flex-start; gap:14px; padding:22px 0; position:relative }
.leg-list li + li { border-top:1px solid var(--rule) }
.num { display:grid; place-items:center; border-radius:50%; background:#e6f5ee; color:#096949; width:28px; height:28px; font-size:13px; flex:none }
.leg-list li:not(:last-child)::before { content:''; position:absolute; top:55px; bottom:-17px; left:13px; border-left:2px dashed #cbe3d8 }
.pick { min-width:0; flex:1; overflow-wrap:anywhere }
time,.hint,.history-leg small { font-size:12px; color:var(--muted) }
em { font:700 11px sans-serif; color:#82978f; padding:0 6px }
.selection { background:#f3f8f5; padding:10px 13px; border-radius:9px; gap:8px; color:#096949 }
.selection span { color:#516e64; font-size:12px; border-right:1px solid #ccded4; padding-right:10px }
.odds { margin-left:auto; font-variant-numeric:tabular-nums }
.tickets .remove { color:#758c83; background:white; border:1px solid var(--rule); border-radius:8px; font-size:19px; width:29px; height:29px; flex:none; line-height:1 }
.remove:hover { background:#fff1ef; color:#b33 }
.add { display:block; margin:0 23px 22px; border:1px dashed #a9cabb; padding:13px; text-align:center; font-weight:650; color:#086649; text-decoration:none; border-radius:10px }
.add:hover,.presets button:hover { background:#edf8f2 }
.summary { background:linear-gradient(110deg,#0c3b33,#0c624b); padding:23px; position:relative; isolation:isolate; overflow:hidden; color:#def7ec; font-size:13px }
.summary svg { position:absolute; height:115%; top:-10%; right:-30px; fill:none; stroke:#beffda; opacity:.17; z-index:-1 }
.summary small { margin-left:6px; color:#bbd8cf }
.summary strong { display:inline-block; margin:6px 5px 14px 0; font-size:34px; letter-spacing:-1px; color:#b6f7cd; overflow-wrap:anywhere; max-width:100% }
.summary footer { border-top:1px solid #ffffff36; padding-top:13px; justify-content:space-between }
.summary b { color:white; font-size:16px }
.controls { display:grid; padding:21px 23px; gap:15px; grid-template-columns:minmax(0,1fr) }
.controls label { display:grid; gap:7px; font-size:13px; font-weight:650; min-width:0 }
.panel input,.panel select { box-sizing:border-box; min-width:0; width:100%; height:43px; border:1px solid #ceded6; border-radius:9px; background:white; color:var(--ink); font-weight:500; font-family:inherit; font-size:14px; padding:0 12px }
.panel input:focus,.panel select:focus { outline:3px solid #0c815118; border-color:var(--action) }
.amount { position:relative }
.amount input { padding-right:65px; font-size:18px; font-weight:650 }
.amount b { color:var(--muted); position:absolute; right:13px; top:13px; font-size:12px }
.presets { display:grid; grid-template-columns:repeat(4,1fr); gap:7px; margin-top:-6px }
.presets button,.outline { background:#f8faf9; border:1px solid var(--rule); border-radius:8px; padding:7px; color:#375d51 }
.presets button[aria-pressed=true],.tickets .outline { background:#ebf9f1; border-color:#8fcbb0; color:#086649; font-weight:650 }
details { font-size:12px; color:var(--muted); overflow-wrap:anywhere }
summary { cursor:pointer; padding:3px 0 }
details[open] summary { margin-bottom:8px }
.tickets .action { background:#086649; color:white; border:0; border-radius:10px; font-weight:700; padding:13px 16px }
.action:hover:not(:disabled) { background:#07583f }
.hint { text-align:center; line-height:1.6; margin-top:-6px }
.error { color:#b64130 }
.history { margin-top:20px }
.empty { color:var(--muted); padding:32px 18px; text-align:center; margin:0 }
.history article { padding:20px 23px; border-bottom:1px solid var(--rule); overflow-wrap:anywhere }
.record { margin-bottom:14px }
.record b { margin-left:auto }
.history-leg { padding:8px 0; gap:14px }
.history-leg small { margin-left:auto }
.feed { display:flex; flex-wrap:wrap; align-items:center; gap:12px; background:#edf8f2; padding:14px; border-radius:12px; line-height:1.7 }
.binding { margin-top:14px }
.binding input { flex:1 1 200px }
.binding .outline { height:43px; padding:0 14px }
.notice { position:sticky; top:10px; z-index:2; color:#594315; background:#fff7e4; border:1px solid #f2dfac; padding:12px 16px; border-radius:10px; font-size:14px }
@media(max-width:960px) {
  .columns { grid-template-columns:minmax(0,1fr); gap:14px }
  .headline { gap:8px; margin:20px 0 14px }
  .tickets h1 { font-size:23px }
  .external { font-size:12px }
  .panel-head,.history article,.controls,.summary { padding:16px }
  .leg-list { padding:0 14px }
  .leg-list li { gap:9px; padding:16px 0 }
  .leg-list li:not(:last-child)::before { top:48px; bottom:-10px }
  .tickets h3 { font-size:15px }
  .selection { margin-right:-36px; padding:9px }
  .add { margin:0 14px 16px }
}
</style>
