<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import { api } from '../api'
import { csrfHeaders, session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { type ParlayDraftLeg, readComboDraft, saveComboDraft } from '../utils/comboDraft'
import { formatDateTime, formatDateTimeSeconds } from '../utils/format'
import { addMinutesBeijing, defaultQuickComboWindow, parseBeijingInputValue } from '../utils/quickComboTime'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

type Side = {label:string; index:number; filled:boolean; price:string|null; decimal_odds:string|null}
type Market = {market_hash:string; category:string; line:string|null; outcomes:Side[]}
type Team = {name_zh:string|null; source_name:string}
type Game = {id:string; external_id:string; starts_at:string; league_name:string; sx_event_url:string;
  home_team:Team; away_team:Team; markets?:Market[]; error?:string; configured?:boolean}
const menuOpen = ref(false)
const sport = ref('football')
const range = ref(defaultQuickComboWindow())
const games = ref<Game[]>([])
const draft = ref<ParlayDraftLeg[]>([])
const message = ref('')
const signOut = useSignOut(message)
const loading = ref(false)
const busy = ref('')
const expanded = ref(false)
const updated = ref('')
const truncated = ref(false)
const picked = computed(() => new Map(draft.value.map(l => [l.market_hash, l])))
const categories = computed(() => [
  ['1x2', '胜平负'], ['moneyline', '胜负'], ['spreads', sport.value === 'nba' ? '让分' : '让球'],
  ['totals', sport.value === 'nba' ? '总分大小' : '大小球'], ['dnb', '平局退款'],
])
function groups(g:Game) {
  return categories.value.map(([key,title]) => {
    const rank = (m:Market) => key !== '1x2' ? Number(m.line) :
      m.outcomes[0].label === g.home_team.source_name ? 0 : /^(tie|draw)$/i.test(m.outcomes[0].label) ? 1 : 2
    return {key,title,markets:(g.markets || []).filter(m => m.category === key).sort((a,b) => rank(a)-rank(b))}
  }).filter(group => group.markets.length)
}
const name = (t:Team) => t.name_zh || t.source_name
const selected = (m:Market,o:Side) => picked.value.get(m.market_hash)?.outcome_label === o.label
let revision = 0
let timer: ReturnType<typeof setInterval> | undefined
async function load(reset = false) {
  const id = ++revision
  const start = parseBeijingInputValue(range.value.start)
  const end = parseBeijingInputValue(range.value.end)
  if (reset) { games.value = []; updated.value = ''; truncated.value = false }
  if (!start || !end || start >= end) {
    loading.value = false
    message.value = '请选择有效的时间段，结束时间须晚于开始时间。'
    return
  }
  loading.value = true
  message.value = ''
  const query = new URLSearchParams({sport:sport.value,start_at:start.toISOString(),end_at:end.toISOString()})
  try {
    const result = await api('/quick-parlay/games?' + query)
    if (id !== revision) return
    truncated.value = result.truncated
    const previous = new Map(games.value.map(g => [g.id, g.markets]))
    games.value = result.games.map((g:Game) => ({...g, markets:previous.get(g.id)}))
    const queue = [...games.value]
    async function worker() {
      while (queue.length && id === revision) {
        const game = queue.shift()!
        try {
          const prices = await api('/quick-parlay/games/' + game.id + '/prices')
          if (id !== revision) return
          game.markets = prices.markets
          game.configured = prices.configured
        } catch (e) {
          game.markets = []
          game.error = e instanceof Error ? e.message : '盘口加载失败'
        }
      }
    }
    await Promise.all([worker(),worker(),worker()])
    if (id === revision) updated.value = formatDateTimeSeconds(new Date())
  } catch (e) {
    if (id === revision) {
      games.value = []
      updated.value = ''
      message.value = e instanceof Error ? e.message : '加载赛事失败'
    }
  } finally {
    if (id === revision) loading.value = false
  }
}
function resetTime() {
  range.value = defaultQuickComboWindow()
  void load(true)
}
function changeStart() {
  range.value.end = addMinutesBeijing(range.value.start) || ''
  void load(true)
}
function remove(hash:string) {
  draft.value = readComboDraft().filter(l => l.market_hash !== hash)
  saveComboDraft(draft.value)
  if (!draft.value.length) expanded.value = false
}
async function choose(g:Game,m:Market,o:Side) {
  if (busy.value) return
  if (selected(m,o)) return remove(m.market_hash)
  if (!o.price) return
  busy.value = m.market_hash
  message.value = ''
  try {
    const leg = await api('/games/' + g.id + '/prepare-selection', {
      method:'POST', headers:{'Content-Type':'application/json', ...csrfHeaders()},
      body:JSON.stringify({event_id:g.external_id,market_id:m.market_hash,outcome_index:o.index,outcome_label:o.label}),
    })
    if (leg.market_hash !== m.market_hash || leg.outcome_label !== o.label) throw new Error('选项已变化，请刷新价格')
    const others = readComboDraft().filter(l => l.market_hash !== m.market_hash)
    if (others.length >= 10) throw new Error('每张串关单最多选择 10 项')
    draft.value = [...others, {...leg,home:name(g.home_team),away:name(g.away_team),reference_decimal_odds:o.decimal_odds}]
    saveComboDraft(draft.value)
  } catch (e) { message.value = e instanceof Error ? e.message : '选项核验失败，请刷新价格' }
  finally { busy.value = '' }
}
function activate() {
  if (timer) return
  draft.value = readComboDraft()
  void load(true)
  timer = setInterval(() => { if (!document.hidden && !loading.value && !busy.value) void load() },60000)
}
function stop() { revision++; clearInterval(timer); timer = undefined }
onMounted(activate)
onActivated(activate)
onDeactivated(stop)
onBeforeUnmount(stop)
</script>

<template>
  <div class="app-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace quick-page">
      <AppTopbar breadcrumb="工作台 / 快速串关" :username="session.username" @sign-out="signOut" />
      <div class="page-heading"><div>
        <h1>快速串关下单</h1>
        <p class="muted">点击盘口选项加入底部串关单。百分比为参考概率，成交以 SX Bet 报价为准。</p>
      </div></div>
      <section class="welcome-card quick-combo-filters">
        <div class="quick-combo-sport-row">
          <span class="quick-combo-label">比赛项目</span>
          <div class="quick-combo-sport-tabs">
            <button v-for="s in ['football','nba']" :key="s" class="quick-combo-tab" :class="{'is-active':sport===s}"
              :aria-pressed="sport===s" @click="sport=s; load(true)">{{ s==='football'?'足球':'NBA' }}</button>
          </div>
        </div>
        <div class="quick-combo-time-row">
          <label class="quick-combo-field"><span>开始时间（北京时间）</span>
            <input type="datetime-local" v-model="range.start" @change="changeStart"></label>
          <label class="quick-combo-field"><span>结束时间（北京时间）</span>
            <input type="datetime-local" v-model="range.end" @change="load(true)"></label>
          <button class="text-button" @click="resetTime">重置默认时间</button>
          <button class="text-button" :disabled="loading" @click="load()">{{ loading?'刷新中…':'刷新价格' }}</button>
        </div>
        <p class="muted quick-combo-status" role="status">
          <template v-if="updated">{{ updated }} UTC+8 更新 · </template>每 60 秒自动刷新 ·
          {{ truncated?'仅显示前 50 场，请缩短时间段':'共 '+games.length+' 场赛事' }} ·
          <span class="quick-combo-legend-filled">红底</span>表示已有成交记录
        </p>
      </section>
      <p v-if="!loading && !games.length && !message" class="welcome-card muted">当前时间段暂无开放赛事，请调整开始或结束时间。</p>
      <div class="quick-combo-list">
        <article v-for="g in games" :key="g.id" class="welcome-card quick-combo-game">
          <header class="quick-combo-game-head">
            <div class="quick-combo-game-meta"><span class="quick-combo-league">{{ g.league_name }}</span> · {{ formatDateTime(g.starts_at) }} UTC+8</div>
            <h2 class="quick-combo-matchup">
              <a class="quick-combo-matchup-link" :href="g.sx_event_url" target="_blank" rel="noopener noreferrer">
                <template v-for="(team,i) in [g.home_team,g.away_team]" :key="i">
                  <span v-if="i" class="quick-combo-vs">VS</span>
                  <span class="quick-combo-team">{{ name(team) }} <small v-if="team.name_zh" class="quick-combo-team-en">{{ team.source_name }}</small></span>
                </template>
              </a>
            </h2>
          </header>
          <p v-if="g.error" role="alert">{{ g.error }}</p>
          <p v-else-if="!g.markets" class="muted">正在查询盘口…</p>
          <p v-else-if="!g.markets.length" class="muted">暂无开放盘口</p>
          <p v-else-if="g.configured===false" class="muted">请配置钱包 API Key 以获取报价。</p>
          <div class="quick-combo-groups">
            <section v-for="group in groups(g)" :key="group.key" class="quick-combo-group">
              <h3>{{ group.title }}</h3>
              <div class="quick-combo-markets" :class="{three:group.key==='1x2',lines:group.key==='spreads'||group.key==='totals'}">
                <div v-for="m in group.markets" :key="m.market_hash" class="quick-combo-market">
                  <h4>{{ group.key==='totals'?'O/U '+m.line : group.key==='1x2' ? m.outcomes[0].label : group.key==='spreads' ? m.outcomes[0].label : g.home_team.source_name+' vs '+g.away_team.source_name }}</h4>
                  <div class="outcome-list quick-combo-outcomes">
                    <button v-for="o in m.outcomes" :key="o.index" class="quick-combo-outcome"
                      :class="{'is-filled':o.filled,'is-selected':selected(m,o)}" :aria-pressed="selected(m,o)"
                      :disabled="!!busy || (!o.price && !selected(m,o))" @click="choose(g,m,o)">
                      <small>{{ group.key==='1x2'?(o.index===0?'是':'否'):o.label }}</small>
                      <b>{{ o.price ? (Number(o.price)*100).toFixed(1)+'%' : '暂无报价' }}</b>
                    </button>
                  </div>
                </div>
              </div>
            </section>
          </div>
        </article>
      </div>
      <aside v-if="draft.length || busy || message" class="slip">
        <p v-if="message" role="alert">{{ message }} <button class="text-button" @click="message=''">关闭</button></p>
        <div v-if="expanded" class="legs">
          <div v-for="l in draft" :key="l.outcome_id"><span>{{ l.home }} vs {{ l.away }} · {{ l.outcome_label }}</span>
            <button class="text-button" @click="remove(l.market_hash)">移除</button></div>
        </div>
        <div class="bar">
          <button v-if="draft.length" class="text-button" :aria-expanded="expanded" @click="expanded=!expanded">串关单 · 已选 {{ draft.length }} 项 {{ expanded?'收起 ↓':'展开 ↑' }}</button>
          <span v-if="busy">正在核验选项…</span>
          <RouterLink v-if="draft.length" to="/combos" class="primary">查看串关单 →</RouterLink>
        </div>
      </aside>
    </main>
  </div>
</template>

<style scoped>
.quick-page { padding-bottom: 90px }
.quick-combo-market { align-content:start; min-width:0; padding:12px; background:#f7faf8; border:1px solid #e5eee9; border-radius:12px }
.quick-combo-market h4 { color:var(--pine); overflow-wrap:anywhere }
.quick-combo-outcome { padding:7px 10px; font-size:13px; border:1px solid transparent; color:var(--pine); cursor:pointer }
.quick-combo-outcome small { background:#0c694510; padding:5px; border-radius:6px; font-weight:600; text-align:left }
.quick-combo-outcome b { white-space:nowrap }
.quick-combo-outcome:disabled:not(.is-selected) { opacity:.64 }
.quick-combo-outcome:hover:not(:disabled) { box-shadow:0 0 0 2px #29956e55 }
.slip { position:sticky; z-index:3; bottom:12px; margin-top:16px; padding:12px 18px; background:white; border:1px solid #b8dace; border-radius:14px; box-shadow:0 6px 30px #07392722 }
.slip p { margin:0; color:#a03330 }
.bar,.legs div { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px }
.bar a { margin-left:auto; padding:10px 16px; border-radius:9px; color:white; text-decoration:none }
.legs { max-height:35vh; overflow:auto; font-size:14px }
.legs div { border-bottom:1px solid var(--line); padding:8px 0 }
.lines .quick-combo-outcomes { flex-direction:column; align-items:flex-start }
.quick-combo-outcome { max-width:100% }
.quick-combo-outcome small { overflow-wrap:anywhere }
@media(min-width:1360px) { .quick-combo-markets.lines { grid-template-columns:repeat(5,minmax(0,1fr)) } }
@media(min-width:1024px) { .quick-combo-markets.three { grid-template-columns:repeat(3,minmax(0,1fr)) } }
@media(max-width:620px) { .quick-combo-field { width:100%; min-width:0 } .quick-combo-market { padding:10px } }
</style>
