<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { csrfHeaders, session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { formatDateTimeSeconds } from '../utils/format'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

const menuOpen = ref(false)
const singles = ref<any[]>([])
const parlays = ref<any[]>([])
const message = ref('')
const busyId = ref('')
const signOut = useSignOut(message)

async function load() {
  try {
    const [s, p] = await Promise.all([api('/trade-intents'), api('/parlays')])
    singles.value = s?.items || []
    parlays.value = p?.items || []
  } catch (e) {
    message.value = e instanceof Error ? e.message : '加载交易记录失败'
  }
}

async function cancelOrder(id: string) {
  busyId.value = id
  message.value = ''
  try {
    await api(`/single-orders/${encodeURIComponent(id)}/cancel`, {
      method: 'POST',
      headers: csrfHeaders(),
    })
    await load()
  } catch (e) {
    message.value = e instanceof Error ? e.message : '撤单失败'
  } finally {
    busyId.value = ''
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="workspace-shell">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace-main">
      <AppTopbar breadcrumb="账本与复盘 / 交易记录" :username="session.username" @sign-out="signOut" />
      <section class="content-card">
        <header class="section-head">
          <h2>交易记录（SX Bet 链上自动结算）</h2>
          <button class="secondary" @click="load">刷新</button>
        </header>
        <p v-if="message" class="form-message" role="alert">{{ message }}</p>

        <div class="orders-columns">
          <section>
            <h3>单场订单 ({{ singles.length }})</h3>
            <p v-if="!singles.length" class="muted">暂无单场订单。</p>
            <article v-for="item in singles" :key="item.id" class="market-card order-card">
              <header class="card-head">
                <strong>{{ item.home || '—' }} vs {{ item.away || '—' }}</strong>
                <span class="status-chip">{{ item.order_mode.toUpperCase() }} · {{ item.time_in_force }} · {{ item.state }}</span>
              </header>
              <p>{{ item.market_question }} · <strong>{{ item.outcome_label }}</strong></p>
              <p>
                投注 {{ item.stake_amount }} {{ item.base_token_symbol }} ·
                赔率 <strong>{{ item.decimal_odds }}</strong> ·
                预计返还 {{ item.expected_payout }} {{ item.base_token_symbol }}
              </p>
              <p class="muted">
                下单时间：{{ formatDateTimeSeconds(item.created_at) }} UTC+8 ·
                结算：{{ item.settlement_outcome || '待确认' }} ·
                {{ item.pnl?.label || '盈亏待确认' }}
              </p>
              <div class="button-row" v-if="item.can_cancel">
                <button class="text-button" :disabled="busyId === item.id" @click="cancelOrder(item.id)">撤单</button>
              </div>
            </article>
          </section>

          <section>
            <h3>串关交易 ({{ parlays.length }})</h3>
            <p v-if="!parlays.length" class="muted">暂无串关交易。</p>
            <article v-for="parlay in parlays" :key="parlay.id" class="market-card order-card">
              <header class="card-head">
                <strong>{{ parlay.leg_count }} 腿串关</strong>
                <span class="status-chip">{{ parlay.state }}</span>
              </header>
              <p>
                本金 {{ parlay.stake_amount }} {{ parlay.base_token_symbol }}
                <template v-if="parlay.quoted_decimal_odds"> · 赔率 <strong>{{ parlay.quoted_decimal_odds }}</strong></template>
                <template v-if="parlay.expected_payout"> · 预计返还 {{ parlay.expected_payout }} {{ parlay.base_token_symbol }}</template>
              </p>
              <p class="muted">
                下单时间：{{ formatDateTimeSeconds(parlay.created_at) }} UTC+8 ·
                结算：{{ parlay.settlement_outcome || '待确认' }} ·
                {{ parlay.pnl?.label || '盈亏待确认' }}
              </p>
            </article>
          </section>
        </div>
      </section>
    </main>
  </div>
</template>
