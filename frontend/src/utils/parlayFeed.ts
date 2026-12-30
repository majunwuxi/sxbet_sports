import { api } from '../api'

interface Ticket {
  wallet_id: string
  base_token: string
  stake_amount: string
  legs: { market_hash: string; is_outcome_one: boolean }[]
}

const channel = 'parlay_markets:global'

export function matches(ticket: Ticket, data: any): boolean {
  if (!/^0x[\da-f]{64}$/i.test(data?.marketHash) ||
      !ticket.base_token || ticket.base_token.toLowerCase() !== data.baseToken?.toLowerCase() ||
      !Array.isArray(data.legs) || data.legs.length !== ticket.legs.length ||
      !/^\d+(\.\d{1,6})?$/.test(ticket.stake_amount)) return false
  const [whole, fraction = ''] = ticket.stake_amount.split('.')
  const hasSize = data.requestSize != null && data.requestSize !== ''
  if (hasSize && data.requestSize !== BigInt(whole + fraction.padEnd(6, '0')).toString()) return false
  const remaining = new Map(ticket.legs.map(l => [l.market_hash.toLowerCase(), l.is_outcome_one]))
  for (const leg of data.legs) {
    const key = leg?.marketHash?.toLowerCase()
    if (typeof leg?.bettingOutcomeOne !== 'boolean' || remaining.get(key) !== leg.bettingOutcomeOne) return false
    remaining.delete(key)
  }
  return remaining.size === 0
}

export function listenParlay(ticket: Ticket, ready: () => void, finish: (hash?: string, sizeVerified?: boolean) => void) {
  let socket: WebSocket | undefined
  let closed = false
  let subscribed = false
  let timer = window.setTimeout(() => end(), 12000)
  function stop() {
    closed = true
    clearTimeout(timer)
    socket?.close()
  }
  function end(hash?: string, sizeVerified = false) {
    if (closed) return
    stop()
    finish(hash, sizeVerified)
  }
  async function connect() {
    const { token, ws_url } = await api('/ws-token?wallet_id_param=' + encodeURIComponent(ticket.wallet_id))
    if (closed) return
    const ws = socket = new WebSocket(ws_url)
    ws.onopen = () => ws.send(JSON.stringify({ id: 1, connect: { token } }))
    ws.onclose = ws.onerror = () => end()
    ws.onmessage = event => {
      for (const line of String(event.data).split('\n')) {
        if (closed || !line.trim()) continue
        try {
          const msg = JSON.parse(line)
          if (msg.error || msg.push?.disconnect || msg.push?.unsubscribe) return end()
          if (!Object.keys(msg).length) ws.send('{}')
          if (msg.id === 1 && msg.connect) ws.send(JSON.stringify({ id: 2, subscribe: { channel } }))
          if (msg.id === 2 && msg.subscribe) {
            subscribed = true
            clearTimeout(timer)
            timer = window.setTimeout(() => end(), 120000)
            ready()
          }
          const data = msg.push?.pub?.data
          const hasSize = data?.requestSize != null && data.requestSize !== ''
          if (subscribed && msg.push?.channel === channel && matches(ticket, data)) return end(data.marketHash, hasSize)
        } catch { continue }
      }
    }
  }
  void connect().catch(() => end())
  return stop
}
