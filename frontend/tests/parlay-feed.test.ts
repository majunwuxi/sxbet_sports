import { describe, expect, it } from 'vitest'
import { matches } from '../src/utils/parlayFeed'

const marketHash = '0x' + 'a'.repeat(64)
const legA = '0x' + 'b'.repeat(64)
const legB = '0x' + 'c'.repeat(64)
const token = '0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b'

const ticket = {
  wallet_id: 'w1',
  base_token: token,
  stake_amount: '5',
  legs: [
    { market_hash: legA, is_outcome_one: true },
    { market_hash: legB, is_outcome_one: false },
  ],
}

const basePayload = {
  marketHash,
  baseToken: token.toUpperCase(),
  legs: [
    { marketHash: legB.toUpperCase(), bettingOutcomeOne: false },
    { marketHash: legA.toUpperCase(), bettingOutcomeOne: true },
  ],
}

describe('parlayFeed matches', () => {
  it('allows missing, null, or empty requestSize', () => {
    expect(matches(ticket, { ...basePayload })).toBe(true)
    expect(matches(ticket, { ...basePayload, requestSize: undefined })).toBe(true)
    expect(matches(ticket, { ...basePayload, requestSize: null })).toBe(true)
    expect(matches(ticket, { ...basePayload, requestSize: '' })).toBe(true)
  })

  it('matches exact requestSize and reordered legs', () => {
    expect(matches(ticket, { ...basePayload, requestSize: '5000000' })).toBe(true)
  })

  it('rejects mismatched requestSize', () => {
    expect(matches(ticket, { ...basePayload, requestSize: '1000000' })).toBe(false)
  })

  it('rejects mismatched bettingOutcomeOne or duplicate legs', () => {
    expect(
      matches(ticket, {
        ...basePayload,
        legs: [
          { marketHash: legB, bettingOutcomeOne: true },
          { marketHash: legA, bettingOutcomeOne: true },
        ],
      }),
    ).toBe(false)
    expect(
      matches(ticket, {
        ...basePayload,
        legs: [
          { marketHash: legA, bettingOutcomeOne: true },
          { marketHash: legA, bettingOutcomeOne: true },
        ],
      }),
    ).toBe(false)
  })
})
