import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { COMBO_DRAFT_KEY, readComboDraft, readComboDraftCount, saveComboDraft } from '../src/utils/comboDraft'
import { subscribeSxBook } from '../src/utils/sxBookWs'

describe('comboDraft utilities', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('persists and counts parlay draft legs under sxbet key', () => {
    expect(readComboDraftCount()).toBe(0)
    saveComboDraft([
      {
        game_id: 'g1',
        market_link_id: 'l1',
        outcome_id: 'o1',
        market_hash: '0x' + 'aa'.repeat(32),
        home: 'Arsenal',
        away: 'Chelsea',
        market_question: 'Total 2.5',
        outcome_label: 'Over',
        reference_decimal_odds: '1.90',
      },
    ])
    expect(localStorage.getItem(COMBO_DRAFT_KEY)).toBeTruthy()
    expect(readComboDraftCount()).toBe(1)
    expect(readComboDraft()[0].home).toBe('Arsenal')
  })
})

describe('subscribeSxBook Centrifugo WS', () => {
  const OriginalWebSocket = globalThis.WebSocket
  let lastSocket: MockSocket | null = null

  class MockSocket {
    static OPEN = 1
    sent: string[] = []
    readyState = 1
    onopen: (() => void) | null = null
    onmessage: ((ev: { data: string }) => void) | null = null
    onerror: (() => void) | null = null
    onclose: (() => void) | null = null
    constructor(public url: string) {
      lastSocket = this
    }
    send(data: string) {
      this.sent.push(data)
    }
    close() {
      this.readyState = 3
    }
  }

  beforeEach(() => {
    lastSocket = null
    globalThis.WebSocket = MockSocket as unknown as typeof WebSocket
  })

  afterEach(() => {
    globalThis.WebSocket = OriginalWebSocket
  })

  it('authenticates, answers pings, subscribes to orderbook_v3, and parses levels', async () => {
    const updates: any[] = []
    const states: string[] = []
    const marketHash = '0x' + 'bb'.repeat(32)

    const unsub = subscribeSxBook(
      marketHash,
      async () => ({ token: 'short-token', ws_url: 'wss://realtime.sx.bet/connection/websocket' }),
      (patch) => updates.push(patch),
      undefined,
      (st) => states.push(st),
    )

    await vi.waitFor(() => expect(lastSocket).not.toBeNull())
    expect(lastSocket!.url).toBe('wss://realtime.sx.bet/connection/websocket')

    lastSocket!.onopen?.()
    expect(JSON.parse(lastSocket!.sent[0])).toEqual({ id: 1, connect: { token: 'short-token' } })

    lastSocket!.onmessage?.({ data: '{}' })
    expect(lastSocket!.sent[1]).toBe('{}')

    lastSocket!.onmessage?.({ data: JSON.stringify({ id: 1, connect: { client: 'abc' } }) })
    expect(JSON.parse(lastSocket!.sent[2])).toEqual({ id: 2, subscribe: { channel: `orderbook_v3:${marketHash}` } })
    expect(states).toContain('connected')

    lastSocket!.onmessage?.({
      data: JSON.stringify({
        push: {
          pub: {
            data: {
              version: '7',
              outcomeOne: [{ percentageOdds: '40000000000000000000', size: '25000000' }],
              outcomeTwo: [],
            },
          },
        },
      }),
    })

    expect(updates).toHaveLength(1)
    expect(updates[0].version).toBe('7')
    expect(updates[0].outcomeTwo[0].decimalOdds).toBe('1.6667')
    expect(updates[0].outcomeTwo[0].impliedProb).toBe('0.600000')
    expect(updates[0].outcomeTwo[0].size).toBe('37500000')
    expect(updates[0].outcomeOne).toEqual([])
    for (const version of ['6', '7']) {
      lastSocket!.onmessage?.({data: JSON.stringify({push: {pub: {data: {
        version, outcomeOne: [], outcomeTwo: []
      }}}})})
    }
    await new Promise(resolve => setTimeout(resolve, 300))
    expect(updates).toHaveLength(1)

    unsub()
  })
})
