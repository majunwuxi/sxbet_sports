import { mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import GameCard from '../src/components/GameCard.vue'
import GameDetailDialog from '../src/components/GameDetailDialog.vue'
import { api } from '../src/api'

vi.mock('../src/api', () => ({ api: vi.fn() }))
vi.mock('../src/auth', () => ({ session: { csrf: 'test' } }))

it.each([
  ['nba', 226, 'moneyline', '胜负'],
  ['football', 1, '1x2', '全场胜平负'],
] as const)('renders numeric SX types for %s using categories', async (sport, type, category, label) => {
  const markets = [[type, category], [28, 'totals'], [342, 'spreads']].map(([type, category]) => ({
    id: String(type), type, category, question: String(category), closed: false, accepting_orders: true,
    outcomes: [{label: 'A', price: '0.4'}, {label: 'B', price: null}],
  }))
  vi.mocked(api).mockImplementation(async path => path.endsWith('/live-markets') ?
    {events: [{id: 'L21371850', markets}], match_status: 'source_identity', observed_at: new Date().toISOString()} :
    path.endsWith('/result-binding') ? null : {items: []})
  const wrapper = mount(GameDetailDialog, {props: {sport}, global: {stubs: {RouterLink: true}}})
  const dialog = wrapper.get('dialog').element as HTMLDialogElement
  dialog.showModal = vi.fn()
  const url = 'https://sx.bet/basketball/nba/event/L21371850/game-lines'
  const game = {id: 'g', provider: 'sxbet', sport, starts_at: new Date().toISOString(),
    external_id: 'L21371850', sx_event_url: url,
    home_team: {source_name: 'Home'}, away_team: {source_name: 'Away'}}
  const card = mount(GameCard, {props: {game, sport}})
  expect(card.get('a[href^="https://sx.bet/"]').attributes('href')).toBe(url)
  card.unmount()
  await wrapper.vm.open(game)
  expect(wrapper.get('.market-group-heading a').attributes('href')).toBe(url)
  expect(wrapper.findAll('.market-tile')).toHaveLength(3)
  expect(wrapper.get('.market-category-heading').text()).toContain(label)
  expect(wrapper.get('.outcome-button').text()).toContain('40.0%')
  expect(wrapper.text()).toContain('暂无报价')
  wrapper.unmount()
})
