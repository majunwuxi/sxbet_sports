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

it('orders SX football cards by home, draw and away and keeps every line selectable', async () => {
  const make = (category:string, label:string, line:number|null = null) => ({
    category, line, id:category + label, closed:false, accepting_orders:true,
    outcomes:[{label, price:'0.4'}, {label:'Not '+label, price:'0.6'}],
  })
  const markets = [
    ...['Tie', 'Famalicão', 'Casa Pia'].map(label => make('1x2',label)),
    ...[2,4,2.5,1.5,1,3.5,3].map(n => make('totals','Over '+n,n)),
    ...[0.25,-0.25,0,0.75,0.5,-0.5,1].map(n => make('spreads','Casa Pia '+n,n)),
  ]
  const event = {id:'L21353505', home:'Casa Pia', away:'Famalicão', markets}
  vi.mocked(api).mockImplementation(async path => path.endsWith('/live-markets') ?
    {events:[event],match_status:'source_identity',observed_at:new Date().toISOString()} :
    path.endsWith('/result-binding') ? null : {items:[]})
  const wrapper = mount(GameDetailDialog,{props:{sport:'football'},global:{stubs:{RouterLink:true}}})
  ;(wrapper.get('dialog').element as HTMLDialogElement).showModal = vi.fn()
  await wrapper.vm.open({id:'g',provider:'sxbet',external_id:event.id, sport:'football',
    starts_at:new Date().toISOString(),home_team:{source_name:event.home,name_zh:'卡萨皮亚'},
    away_team:{source_name:event.away,name_zh:'法马利康'}})
  const [result,totals,spreads] = wrapper.findAll('.classified-markets')
  expect(result.findAll('.market-tile h4').map(x=>x.text())).toEqual(['主胜 · 卡萨皮亚','平局','客胜 · 法马利康'])
  expect(totals.findAll('.market-tile h4').map(x=>x.text())).toEqual([1,1.5,2,2.5,3,3.5,4].map(n=>'全场大小 '+n))
  expect(spreads.findAll('.market-tile h4').map(x=>x.text().split(' / ')[0])).toEqual(
    [-0.5,-0.25,0,0.25,0.5,0.75,1].map(n=>'Casa Pia '+n))
  expect(wrapper.findAll('.outcome-button:enabled')).toHaveLength(34)
  vi.mocked(api).mockRejectedValueOnce(new Error('stop after checking the request'))
  await result.get('.outcome-button').trigger('click')
  expect(vi.mocked(api).mock.calls.some(([path,options])=> path.endsWith('/prepare-selection')
    && JSON.parse(String(options?.body)).market_id === '1x2Casa Pia')).toBe(true)
  wrapper.unmount()
})
