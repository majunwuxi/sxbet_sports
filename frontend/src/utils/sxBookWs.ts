export interface SxBookLevel {
  percentageOdds: string
  impliedProb: string
  decimalOdds: string
  size: string
}

export interface SxBookSnapshotPatch {
  outcomeOne: SxBookLevel[]
  outcomeTwo: SxBookLevel[]
  version?: string
}

export type BookWsState = 'connecting' | 'connected' | 'reconnecting' | 'disconnected'

const THROTTLE_MS = 250
const MAX_RECONNECT_ATTEMPTS = 8

function toLevel(item: unknown): SxBookLevel | null {
  if (!item || typeof item !== 'object') return null
  const rec = item as Record<string, unknown>
  const percentageOdds = String(rec.percentageOdds ?? rec.percentage_odds ?? '')
  const size = String(rec.size ?? rec.totalBetSize ?? '')
  if (!/^\d{1,20}$/.test(percentageOdds) || !/^\d{1,78}$/.test(size)) return null
  const maker = BigInt(percentageOdds)
  const taker = 10n ** 20n - maker
  if (maker <= 0n || taker <= 0n) return null
  const stake = BigInt(size) * taker / maker
  if (!stake) return null
  const raw = Number(taker) / 1e20
  return {
    percentageOdds: String(taker),
    impliedProb: raw.toFixed(6),
    decimalOdds: (1 / raw).toFixed(4),
    size: String(stake),
  }
}

function normalizeSide(rows: unknown): SxBookLevel[] {
  if (!Array.isArray(rows)) return []
  const out: SxBookLevel[] = []
  for (const row of rows) {
    const lv = toLevel(row)
    if (lv) out.push(lv)
  }
  return out
}

/**
 * 通过后端签发的短效 token 连接 SX Bet Centrifugo WebSocket，
 * 订阅 `orderbook_v3:{marketHash}` 实时盘口并节流回调。
 */
export function subscribeSxBook(
  marketHash: string,
  fetchToken: () => Promise<{ token: string; ws_url: string }>,
  onUpdate: (patch: SxBookSnapshotPatch) => void,
  onDisconnect?: () => void,
  onStateChange?: (state: BookWsState) => void,
): () => void {
  if (!marketHash || typeof WebSocket === 'undefined') {
    return () => {}
  }

  let closed = false
  let ws: WebSocket | null = null
  let flushTimer: ReturnType<typeof setTimeout> | null = null
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let reconnectAttempts = 0
  let pending: SxBookSnapshotPatch | null = null
  let latestVersion = ''
  let lastEmit = 0
  const channel = `orderbook_v3:${marketHash.toLowerCase()}`

  const clearTimers = () => {
    if (flushTimer !== null) {
      clearTimeout(flushTimer)
      flushTimer = null
    }
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
  }

  const flush = () => {
    flushTimer = null
    if (closed || !pending) return
    const next = pending
    pending = null
    lastEmit = Date.now()
    onUpdate(next)
  }

  const scheduleEmit = (patch: SxBookSnapshotPatch) => {
    pending = patch
    const elapsed = Date.now() - lastEmit
    if (elapsed >= THROTTLE_MS) {
      if (flushTimer !== null) {
        clearTimeout(flushTimer)
        flushTimer = null
      }
      flush()
    } else if (flushTimer === null) {
      flushTimer = setTimeout(flush, THROTTLE_MS - elapsed)
    }
  }

  const scheduleReconnect = () => {
    if (closed) return
    if (reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
      onStateChange?.('disconnected')
      onDisconnect?.()
      return
    }
    reconnectAttempts += 1
    onStateChange?.('reconnecting')
    const delay = Math.min(30_000, 1000 * 2 ** (reconnectAttempts - 1))
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null
      void connect()
    }, delay)
  }

  const connect = async () => {
    if (closed) return
    onStateChange?.(reconnectAttempts === 0 ? 'connecting' : 'reconnecting')
    let token: string
    let wsUrl: string
    try {
      const creds = await fetchToken()
      token = creds.token
      wsUrl = creds.ws_url
    } catch {
      scheduleReconnect()
      return
    }
    if (closed) return

    let socket: WebSocket
    try {
      socket = new WebSocket(wsUrl)
    } catch {
      scheduleReconnect()
      return
    }
    ws = socket

    socket.onopen = () => {
      if (closed || ws !== socket) return
      socket.send(JSON.stringify({ id: 1, connect: { token } }))
    }

    socket.onmessage = (event: MessageEvent) => {
      if (closed || ws !== socket || typeof event.data !== 'string') return
      const lines = event.data.split('\n').filter(Boolean)
      for (const line of lines) {
        let msg: Record<string, unknown>
        try {
          msg = JSON.parse(line) as Record<string, unknown>
        } catch {
          continue
        }
        // Empty JSON ping from Centrifugo expects empty JSON pong
        if (Object.keys(msg).length === 0) {
          try {
            socket.send('{}')
          } catch {
            // ignore
          }
          continue
        }
        if (msg.id === 1 && msg.connect) {
          reconnectAttempts = 0
          onStateChange?.('connected')
          socket.send(JSON.stringify({ id: 2, subscribe: { channel } }))
          continue
        }
        const push = msg.push as Record<string, unknown> | undefined
        const pub = push?.pub as Record<string, unknown> | undefined
        const data = pub?.data as Record<string, unknown> | undefined
        if (msg.error) {
          socket.close()
          return
        }
        if (data && Array.isArray(data.outcomeOne) && Array.isArray(data.outcomeTwo)) {
          if (push?.channel && push.channel !== channel) continue
          if (data.marketHash && String(data.marketHash).toLowerCase() !== marketHash.toLowerCase()) continue
          if (typeof data.version !== 'string' || data.version <= latestVersion) continue
          latestVersion = data.version
          scheduleEmit({
            outcomeOne: normalizeSide(data.outcomeTwo),
            outcomeTwo: normalizeSide(data.outcomeOne),
            version: latestVersion,
          })
        }
      }
    }

    socket.onerror = () => {
      // handled by onclose
    }

    socket.onclose = () => {
      if (ws !== socket) return
      if (flushTimer !== null) {
        clearTimeout(flushTimer)
        flushTimer = null
      }
      ws = null
      scheduleReconnect()
    }
  }

  void connect()

  return () => {
    closed = true
    clearTimers()
    if (ws) {
      const current = ws
      ws = null
      try {
        current.close()
      } catch {
        // ignore
      }
    }
  }
}
