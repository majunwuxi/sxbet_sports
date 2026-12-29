<script setup lang="ts">
import { computed, onActivated, onMounted, ref } from 'vue'
import { api } from '../api'
import { csrfHeaders, session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { type ParlayDraftLeg, readComboDraft, saveComboDraft } from '../utils/comboDraft'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

const menuOpen = ref(false)
const wallets = ref<any[]>([])
const wallet = ref('')
const legs = ref<ParlayDraftLeg[]>([])
const stakeAmount = ref('5')
const parlayMarketHash = ref('')
const parlays = ref<any[]>([])
const executionEnabled = ref(false)
const message = ref('')
const busy = ref(false)
const signOut = useSignOut(message)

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
  legs.value = readComboDraft()
  try {
    const [w, p] = await Promise.all([api('/wallets'), api('/parlays')])
    wallets.value = Array.isArray(w) ? w : (w?.items || [])
    if (wallets.value.length && !wallet.value) wallet.value = wallets.value[0].id
    parlays.value = p?.items || []
    executionEnabled.value = Boolean(p?.execution_enabled)
  } catch (e) {
    message.value = e instanceof Error ? e.message : '加载串关数据失败'
  }
}

async function createDraft() {
  if (busy.value || legs.value.length < 2) return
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
        stake_amount: stakeAmount.value,
        parlay_market_hash: parlayMarketHash.value.trim() || null,
        legs: legs.value.map((l) => ({
          market_link_id: l.market_link_id,
          outcome_id: l.outcome_id,
          reference_decimal_odds: l.reference_decimal_odds || null,
        })),
      }),
    })
    if (resp?.parlay) {
      parlays.value.unshift(resp.parlay)
      clearDraft()
      message.value = '已创建串关记录。绑定 SX Bet 临时串关 marketHash 后即可获取 60 秒报价并下单。'
    }
  } catch (e) {
    message.value = e instanceof Error ? e.message : '创建串关失败'
  } finally {
    busy.value = false
  }
}

async function bindQuote(id: string) {
  const hash = window.prompt('请输入 SX Bet 临时串关 marketHash (0x... 64位十六进制)：')
  if (!hash) return
  busy.value = true
  message.value = ''
  try {
    const updated = await api(`/parlays/${encodeURIComponent(id)}/quote`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...csrfHeaders() },
      body: JSON.stringify({ parlay_market_hash: hash.trim() }),
    })
    parlays.value = parlays.value.map((item) => (item.id === id ? updated : item))
  } catch (e) {
    message.value = e instanceof Error ? e.message : '获取报价失败'
  } finally {
    busy.value = false
  }
}

async function executeParlay(id: string) {
  busy.value = true
  message.value = ''
  try {
    const updated = await api(`/parlays/${encodeURIComponent(id)}/execute`, {
      method: 'POST',
      headers: csrfHeaders(),
    })
    parlays.value = parlays.value.map((item) => (item.id === id ? updated : item))
  } catch (e) {
    message.value = e instanceof Error ? e.message : '串关提交失败'
  } finally {
    busy.value = false
  }
}

onActivated(() => { legs.value = readComboDraft() })

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="app-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace">
      <AppTopbar breadcrumb="赛事与下单 / 串关交易" :username="session.username" @sign-out="signOut" />
      <section class="welcome-card">
        <header class="section-head">
          <div>
            <h2>SX Bet 串关交易 (Parlay RFQ)</h2>
            <p class="muted">
              SX Bet 串关通过 60 秒临时 marketHash RFQ 撮合；当前实盘开关：
              <strong>{{ executionEnabled ? '已启用' : '已关闭（仅草稿）' }}</strong>
            </p>
          </div>
          <a class="text-button" href="https://sx.bet/" target="_blank" rel="noopener noreferrer">前往 SX Bet 发起串关询价 ↗</a>
        </header>

        <p v-if="message" class="form-message" role="status">{{ message }}</p>

        <section class="draft-panel">
          <h3>当前草稿（{{ legs.length }} 腿）</h3>
          <p v-if="!legs.length" class="muted">请从「赛事中心」或「快速串关」添加至少 2 个不同盘口。</p>
          <ul v-else class="leg-list">
            <li v-for="(leg, idx) in legs" :key="leg.market_hash">
              <span>{{ idx + 1 }}. {{ leg.home }} vs {{ leg.away }} · {{ leg.market_question }} · {{ leg.outcome_label }}</span>
              <span v-if="leg.reference_decimal_odds" class="muted">参考赔率 {{ leg.reference_decimal_odds }}</span>
              <button class="text-button" @click="removeLeg(idx)">移除</button>
            </li>
          </ul>
          <div v-if="legs.length >= 2" class="draft-controls">
            <label>钱包
              <select v-model="wallet">
                <option v-for="w in wallets" :key="w.id" :value="w.id">{{ w.label }}</option>
              </select>
            </label>
            <label>本金 (USDC)
              <input v-model="stakeAmount" type="text" inputmode="decimal" />
            </label>
            <label>可选 marketHash (已有临时串关时填写)
              <input v-model="parlayMarketHash" type="text" placeholder="0x..." />
            </label>
            <p class="muted" v-if="combinedRefOdds">
              参考综合赔率：<strong>{{ combinedRefOdds }}</strong> · 预计返还：<strong>{{ estimatedPayout }} USDC</strong>
            </p>
            <div class="button-row">
              <button class="primary" :disabled="busy" @click="createDraft">创建串关记录</button>
              <button class="secondary" @click="clearDraft">清空草稿</button>
            </div>
          </div>
        </section>

        <section class="list-panel">
          <h3>串关记录</h3>
          <p v-if="!parlays.length" class="muted">暂无串关记录。</p>
          <article v-for="item in parlays" :key="item.id" class="market-card">
            <header class="card-head">
              <strong>{{ item.leg_count }} 腿串关 · {{ item.stake_amount }} {{ item.base_token_symbol }}</strong>
              <span class="status-chip">{{ item.state }}</span>
              <span v-if="item.pnl?.label" class="muted">{{ item.pnl.label }}</span>
            </header>
            <p class="muted" v-if="item.parlay_market_hash">marketHash: {{ item.parlay_market_hash }}</p>
            <p v-if="item.quoted_decimal_odds">报价赔率：<strong>{{ item.quoted_decimal_odds }}</strong> · 预计返还：<strong>{{ item.expected_payout }} {{ item.base_token_symbol }}</strong></p>
            <ul>
              <li v-for="leg in item.legs" :key="leg.id">
                {{ leg.home }} vs {{ leg.away }} · {{ leg.market_question }} · {{ leg.outcome_label }}
                <span class="muted">({{ leg.settlement_outcome || '待结算' }})</span>
              </li>
            </ul>
            <div class="button-row">
              <button v-if="!item.quoted_percentage_odds" class="secondary" :disabled="busy" @click="bindQuote(item.id)">绑定 marketHash 获取报价</button>
              <button v-if="item.state === 'quoted' && item.quoted_percentage_odds" class="primary" :disabled="busy || !executionEnabled" @click="executeParlay(item.id)">确认提交串关</button>
            </div>
          </article>
        </section>
      </section>
    </main>
  </div>
</template>
