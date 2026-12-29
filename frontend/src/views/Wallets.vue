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
const busy = ref(false)
const signOut = useSignOut(message)

async function loadWallets() {
  try {
    const res = await api('/wallets')
    wallets.value = Array.isArray(res) ? res : (res?.items || [])
    if (wallets.value.length && !selected.value) {
      await inspectWallet(wallets.value[0].id)
    }
  } catch (e) {
    message.value = e instanceof Error ? e.message : '加载钱包列表失败'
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
  <div class="workspace-shell">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace-main">
      <AppTopbar breadcrumb="系统管理 / 钱包状态" :username="session.username" @sign-out="signOut" />
      <section class="content-card">
        <header class="section-head">
          <h2>SX Rollup 钱包诊断（Chain ID 4162）</h2>
        </header>
        <p v-if="message" class="form-message" role="alert">{{ message }}</p>
        <p v-if="!wallets.length" class="muted">尚未配置 SX Bet 钱包（请在环境变量 SXBET_WALLETS / SXBET_WALLET_CREDENTIALS 中配置）。</p>

        <div class="wallet-list">
          <button
            v-for="w in wallets"
            :key="w.id"
            class="secondary"
            :class="{ active: selected?.id === w.id }"
            @click="inspectWallet(w.id)"
          >
            {{ w.label }} ({{ w.wallet_type }})
          </button>
        </div>

        <section v-if="selected" class="wallet-detail">
          <h3>{{ selected.label }}</h3>
          <p class="muted">钱包地址：{{ selected.wallet_address }}</p>
          <p class="muted">签名地址：{{ selected.signer_address }}</p>
          <p>
            可用余额：<strong>{{ selected.balance ?? '—' }} {{ selected.symbol || 'USDC' }}</strong> ·
            Escrow 授权：<strong>{{ selected.allowance ?? '—' }} {{ selected.symbol || 'USDC' }}</strong>
          </p>
          <p class="muted" v-if="selected.escrow_address">OBv3 Escrow 合约：{{ selected.escrow_address }}</p>
          <ul class="diag-steps">
            <li v-for="step in selected.steps || []" :key="step.step">
              <strong>{{ step.ok ? '✓' : '✗' }} {{ step.step }}</strong>：{{ step.detail }}
            </li>
          </ul>
        </section>
      </section>
    </main>
  </div>
</template>
