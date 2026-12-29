<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api'
import { csrfHeaders, session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { type BookWsState, type SxBookSnapshotPatch, subscribeSxBook } from '../utils/sxBookWs'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

const route = useRoute()
const props = defineProps<{ selection?: { link: string; outcome: string; marketHash?: string; isOutcomeOne?: boolean } }>()
const linkId = computed(() => props.selection?.link ?? String(route.params.link || ''))
const outcomeId = computed(() => props.selection?.outcome ?? String(route.params.outcome || ''))

const menuOpen = ref(false)
const wallets = ref<any[]>([])
const wallet = ref('')
const orderMode = ref<'taker' | 'maker'>('taker')
const timeInForce = ref<'IOC' | 'FOK' | 'GTC'>('IOC')
const stakeAmount = ref('10')
const decimalOdds = ref('')
const expirySeconds = ref(3600)
const marketHash = ref(props.selection?.marketHash || '')
const book = ref<SxBookSnapshotPatch | null>(null)
const wsState = ref<BookWsState>('disconnected')
const preview = ref<any>(null)
const result = ref<any>(null)
const message = ref('')
const busy = ref(false)

let unsubWs: (() => void) | null = null

const signOut = useSignOut(message)

watch(orderMode, (mode) => {
  timeInForce.value = mode === 'maker' ? 'GTC' : 'IOC'
})

const impliedProb = computed(() => {
  const o = Number(decimalOdds.value)
  return Number.isFinite(o) && o > 1 ? (1 / o).toFixed(4) : ''
})

const expectedPayout = computed(() => {
  const s = Number(stakeAmount.value)
  const o = Number(decimalOdds.value)
  return Number.isFinite(s) && s > 0 && Number.isFinite(o) && o > 1 ? (s * o).toFixed(4) : ''
})

async function loadInitial() {
  try {
    const wList = await api('/wallets')
    wallets.value = Array.isArray(wList) ? wList : (wList?.items || [])
    if (wallets.value.length && !wallet.value) {
      wallet.value = wallets.value[0].id
    }
    if (marketHash.value) {
      const snap = await api(`/orderbook/${encodeURIComponent(marketHash.value)}`)
      book.value = {
        outcomeOne: (snap.outcome_one || []).map((x: any) => ({
          percentageOdds: x.percentage_odds,
          impliedProb: x.implied_prob,
          decimalOdds: x.decimal_odds,
          size: x.size,
        })),
        outcomeTwo: (snap.outcome_two || []).map((x: any) => ({
          percentageOdds: x.percentage_odds,
          impliedProb: x.implied_prob,
          decimalOdds: x.decimal_odds,
          size: x.size,
        })),
        version: snap.version,
      }
      const side = props.selection?.isOutcomeOne === false ? book.value.outcomeTwo : book.value.outcomeOne
      if (!decimalOdds.value && side.length) {
        decimalOdds.value = side[0].decimalOdds
      }
      startWs()
    }
  } catch (e) {
    message.value = e instanceof Error ? e.message : '无法加载钱包或盘口信息'
  }
}

function startWs() {
  unsubWs?.()
  if (!marketHash.value || !wallet.value) return
  unsubWs = subscribeSxBook(
    marketHash.value,
    () => api(`/ws-token?wallet_id_param=${encodeURIComponent(wallet.value)}`),
    (patch) => {
      if (patch.version && patch.version > (book.value?.version || '')) book.value = patch
    },
    () => {
      wsState.value = 'disconnected'
    },
    (state) => {
      wsState.value = state
    },
  )
}

async function doPreview() {
  if (busy.value) return
  busy.value = true
  message.value = ''
  preview.value = null
  try {
    preview.value = await api('/single-orders/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...csrfHeaders() },
      body: JSON.stringify({
        wallet_id: wallet.value,
        market_link_id: linkId.value,
        outcome_id: outcomeId.value,
        order_mode: orderMode.value,
        time_in_force: timeInForce.value,
        stake_amount: stakeAmount.value,
        decimal_odds: decimalOdds.value,
        expiry_seconds: expirySeconds.value,
      }),
    })
  } catch (e) {
    message.value = e instanceof Error ? e.message : '预览失败'
  } finally {
    busy.value = false
  }
}

async function doSubmit() {
  if (busy.value) return
  busy.value = true
  message.value = ''
  try {
    const idempotencyKey = crypto.randomUUID()
    const data = await api('/single-orders', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Idempotency-Key': idempotencyKey,
        ...csrfHeaders(),
      },
      body: JSON.stringify({
        wallet_id: wallet.value,
        market_link_id: linkId.value,
        outcome_id: outcomeId.value,
        order_mode: orderMode.value,
        time_in_force: timeInForce.value,
        stake_amount: stakeAmount.value,
        decimal_odds: decimalOdds.value,
        expiry_seconds: expirySeconds.value,
        preview_token: preview.value?.preview_token,
      }),
    })
    result.value = data?.intent
    preview.value = null
  } catch (e) {
    message.value = e instanceof Error ? e.message : '下单提交失败'
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void loadInitial()
})
onUnmounted(() => {
  unsubWs?.()
})
</script>

<template>
  <div class="app-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace">
      <AppTopbar breadcrumb="赛事与下单 / SX Bet 单场下单" :username="session.username" @sign-out="signOut" />
      <section class="welcome-card">
        <header class="section-head">
          <div>
            <h2>SX Bet 单场下单 (OBv3)</h2>
            <p class="muted">支持 Maker 挂单 (GTC) 与 Taker 吃单 (IOC / FOK)，按阶梯步长向下取整签名提交。</p>
          </div>
          <span class="status-chip">实时盘口：{{ wsState }}</span>
        </header>

        <p v-if="message" class="form-message" role="alert">{{ message }}</p>

        <div class="order-grid">
          <form class="order-form" @submit.prevent="doPreview">
            <label>钱包
              <select v-model="wallet" required>
                <option v-for="w in wallets" :key="w.id" :value="w.id">{{ w.label }} ({{ w.wallet_address.slice(0, 8) }}…)</option>
              </select>
            </label>

            <label>下单模式
              <select v-model="orderMode">
                <option value="taker">Taker 吃单 (立即成交)</option>
                <option value="maker">Maker 挂单 (挂在订单簿)</option>
              </select>
            </label>

            <label>成交策略 (TimeInForce)
              <select v-model="timeInForce">
                <option v-if="orderMode === 'taker'" value="IOC">IOC (立即成交剩余取消)</option>
                <option v-if="orderMode === 'taker'" value="FOK">FOK (全部成交否则取消)</option>
                <option v-if="orderMode === 'maker'" value="GTC">GTC (撤单前有效)</option>
              </select>
            </label>

            <label>投注额 (USDC)
              <input v-model="stakeAmount" type="text" inputmode="decimal" placeholder="10" required />
            </label>

            <label>十进制赔率 (例如 1.95)
              <input v-model="decimalOdds" type="text" inputmode="decimal" placeholder="1.95" required />
            </label>

            <label>有效期 (秒)
              <input v-model.number="expirySeconds" type="number" min="60" max="604800" required />
            </label>

            <div class="muted" v-if="impliedProb || expectedPayout">
              隐含概率：<strong>{{ impliedProb || '—' }}</strong> · 预计返还：<strong>{{ expectedPayout || '—' }} USDC</strong>
            </div>

            <div class="button-row">
              <button type="submit" class="secondary" :disabled="busy">预览与校验</button>
              <button type="button" class="primary" :disabled="busy" @click="doSubmit">确认签名下单</button>
            </div>
          </form>

          <aside class="book-panel">
            <h3>实时订单簿</h3>
            <p class="muted" v-if="!book">暂无盘口数据（选择市场后将自动连接 Centrifugo WS）。</p>
            <div v-else>
              <p class="muted">版本：{{ book.version || '—' }}</p>
              <h4>Outcome 1 深度</h4>
              <ul class="book-list">
                <li v-for="(lv, i) in book.outcomeOne.slice(0, 5)" :key="'o1-' + i">
                  赔率 {{ lv.decimalOdds }} ({{ lv.impliedProb }}) · 可用 {{ lv.size }}
                </li>
              </ul>
              <h4>Outcome 2 深度</h4>
              <ul class="book-list">
                <li v-for="(lv, i) in book.outcomeTwo.slice(0, 5)" :key="'o2-' + i">
                  赔率 {{ lv.decimalOdds }} ({{ lv.impliedProb }}) · 可用 {{ lv.size }}
                </li>
              </ul>
            </div>
          </aside>
        </div>

        <section v-if="preview" class="preview-box">
          <h3>下单预览校验通过</h3>
          <p>投注 {{ preview.stake_amount }} {{ preview.base_token_symbol }} · 赔率 {{ preview.decimal_odds }} · 预计返还 {{ preview.expected_payout }} {{ preview.base_token_symbol }}</p>
          <p class="muted">percentageOdds: {{ preview.percentage_odds }} · 阶梯步长 {{ preview.ladder_step_size }} · 余额 {{ preview.balance ?? '未连接RPC' }} {{ preview.base_token_symbol }}</p>
        </section>

        <section v-if="result" class="result-box">
          <h3>订单已提交</h3>
          <p>状态：<strong>{{ result.state }}</strong> · 编号：{{ result.external_order_id || result.id }}</p>
          <RouterLink to="/orders" class="text-button">前往交易记录查看 →</RouterLink>
        </section>
      </section>
    </main>
  </div>
</template>
