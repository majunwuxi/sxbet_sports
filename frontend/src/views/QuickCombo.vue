<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { type ParlayDraftLeg, readComboDraft, saveComboDraft } from '../utils/comboDraft'
import { formatDateTime } from '../utils/format'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

const menuOpen = ref(false)
const sport = ref<'football' | 'nba'>('football')
const games = ref<any[]>([])
const draft = ref<ParlayDraftLeg[]>([])
const message = ref('')
const signOut = useSignOut(message)

const draftCount = computed(() => draft.value.length)

async function load() {
  draft.value = readComboDraft()
  try {
    const res = await api(`/quick-parlay/games?sport=${sport.value}`)
    games.value = res?.games || []
  } catch (e) {
    message.value = e instanceof Error ? e.message : '加载快速串关赛事失败'
  }
}

function addLeg(game: any, market: any, outcome: any) {
  if (draft.value.some((l) => l.market_hash === market.market_hash)) {
    message.value = '该盘口已在草稿中'
    return
  }
  draft.value.push({
    game_id: game.id,
    market_link_id: market.market_link_id,
    outcome_id: outcome.id,
    market_hash: market.market_hash,
    home: game.home,
    away: game.away,
    market_question: market.question,
    outcome_label: outcome.label,
    starts_at: game.starts_at,
  })
  saveComboDraft(draft.value)
  message.value = `已加入草稿：${game.home} vs ${game.away} · ${outcome.label}`
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="workspace-shell">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace-main">
      <AppTopbar breadcrumb="赛事与下单 / 快速串关" :username="session.username" @sign-out="signOut" />
      <section class="content-card">
        <header class="section-head">
          <div>
            <h2>快速串关选腿</h2>
            <p class="muted">默认筛选下一个整点起 80 分钟内的 SX Bet 开放赛事。</p>
          </div>
          <div class="button-row">
            <select v-model="sport" @change="load">
              <option value="football">足球</option>
              <option value="nba">NBA</option>
            </select>
            <RouterLink to="/combos" class="primary">查看串关草稿 ({{ draftCount }})</RouterLink>
          </div>
        </header>
        <p v-if="message" class="form-message" role="status">{{ message }}</p>
        <p v-if="!games.length" class="muted">当前时间段暂无开放赛事。</p>

        <article v-for="g in games" :key="g.id" class="market-card">
          <header class="card-head">
            <strong>{{ g.home }} vs {{ g.away }}</strong>
            <span class="muted">{{ g.league_name || g.sport }} · {{ formatDateTime(g.starts_at) }}</span>
          </header>
          <div v-for="m in g.markets" :key="m.market_hash" class="quick-market-row">
            <span class="muted">{{ m.question }}</span>
            <div class="button-row">
              <button
                v-for="o in m.outcomes"
                :key="o.id"
                class="secondary"
                @click="addLeg(g, m, o)"
              >
                + {{ o.label }}
              </button>
            </div>
          </div>
        </article>
      </section>
    </main>
  </div>
</template>
