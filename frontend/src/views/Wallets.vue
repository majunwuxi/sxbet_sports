<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

const menuOpen = ref(false)
const wallets = ref<any[]>([])
const selected = ref<any>(null)
const message = ref('')
const loading = ref(false)
const busy = ref(false)
const signOut = useSignOut(message)

async function loadWallets() {
  loading.value = true
  message.value = ''
  try {
    const res = await api('/wallets')
    wallets.value = Array.isArray(res) ? res : (res?.items || [])
    if (wallets.value.length) {
      const targetId = selected.value?.id && wallets.value.some((w: any) => w.id === selected.value.id)
        ? selected.value.id
        : wallets.value[0].id
      await inspectWallet(targetId)
    } else {
      selected.value = null
    }
  } catch (e) {
    message.value = e instanceof Error ? e.message : '加载钱包列表失败'
  } finally {
    loading.value = false
  }
}

async function inspectWallet(id: string) {
  busy.value = true
  message.value = ''
  try {
    selected.value = await api(`/wallets/${encodeURIComponent(id)}/status`)
  } catch (e) {
    message.value = e instanceof Error ? e.message : '钱包诊断失败'
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void loadWallets()
})
</script>

<template>
  <div class="app-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace wallet-workspace">
      <AppTopbar breadcrumb="系统管理 / 钱包状态" :username="session.username" @sign-out="signOut" />
      <header class="page-heading">
        <div>
          <h1>SX Rollup 钱包诊断</h1>
          <p class="muted">链 ID 4162 · 检查钱包私钥签名、API Key 鉴权、链上 USDC 余额与 OBv3 Escrow 授权状态。</p>
        </div>
        <button type="button" class="secondary" :disabled="loading || busy" @click="loadWallets">
          {{ loading || busy ? '检查中…' : '刷新诊断' }}
        </button>
      </header>

      <p v-if="message" class="form-message" role="alert">{{ message }}</p>

      <section v-if="loading && !wallets.length" class="welcome-card">
        <p class="muted">正在读取钱包列表…</p>
      </section>

      <section v-else-if="!wallets.length" class="welcome-card">
        <h2>尚未配置 SX Bet 钱包</h2>
        <p class="muted">
          请在服务器执行 <code>sudo /opt/sxbet-src/sxbet_sports/.venv/bin/python -m backend.init_env --output /etc/sxbet/sxbet.env</code>
          录入钱包私钥与 SX Bet API Key，然后执行 <code>sudo systemctl restart sxbet-api sxbet-worker</code>。
        </p>
      </section>

      <template v-else>
        <section class="welcome-card">
          <div class="wallet-list" style="display:flex;flex-wrap:wrap;gap:10px;">
            <button
              v-for="w in wallets"
              :key="w.id"
              type="button"
              :class="selected?.id === w.id ? 'primary' : 'secondary'"
              :disabled="busy"
              @click="inspectWallet(w.id)"
            >
              {{ w.label }} ({{ w.wallet_type }})
            </button>
          </div>
        </section>

        <section v-if="selected" class="welcome-card" style="margin-top:16px;">
          <h2 style="margin-top:0;">{{ selected.label }}</h2>
          <p class="muted">钱包地址：<code>{{ selected.wallet_address }}</code></p>
          <p v-if="selected.proxy_wallet" class="muted">OBv3 Proxy 钱包：<code>{{ selected.proxy_wallet }}</code></p>
          <p class="muted">签名地址：<code>{{ selected.signer_address }}</code></p>
          <p v-if="selected.balance_source === 'obv3_api'">
            可用余额：<strong>{{ selected.balance ?? '—' }} {{ selected.symbol || 'USDC' }}</strong>
            · 托管/挂单中：<strong>{{ selected.escrowed_balance ?? '0' }} {{ selected.symbol || 'USDC' }}</strong>
          </p>
          <p v-else>
            可用余额：<strong>{{ selected.balance ?? '—' }} {{ selected.symbol || 'USDC' }}</strong>
            · Escrow 授权：<strong>{{ selected.allowance ?? '—' }} {{ selected.symbol || 'USDC' }}</strong>
          </p>
          <p v-if="selected.escrow_address" class="muted">OBv3 Escrow 合约：<code>{{ selected.escrow_address }}</code></p>
          <ul style="list-style:none;padding:0;margin:14px 0 0;display:grid;gap:8px;">
            <li v-for="step in selected.steps || []" :key="step.step" style="padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:#f8fbfa;">
              <strong :style="{ color: step.ok ? '#086649' : '#b42318' }">{{ step.ok ? '✓' : '✗' }} {{ step.step }}</strong>
              <span class="muted"> — {{ step.detail }}</span>
            </li>
          </ul>
        </section>
      </template>
    </main>
  </div>
</template>
