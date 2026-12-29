import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import assert from 'node:assert/strict'

// 所有认证响应为明确的模拟数据；此验收不访问生产服务或执行交易。
const probe = createServer()
await new Promise(resolve => probe.listen(0, '127.0.0.1', resolve))
const port = probe.address().port
await new Promise(resolve => probe.close(resolve))
const server = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', String(port), '--strictPort'], { windowsHide: true, stdio: 'ignore' })
const base = `http://127.0.0.1:${port}`
let browser
try {
  for (let attempt = 0; ; attempt++) {
    try { if ((await fetch(base)).ok) break } catch {}
    if (attempt >= 100) throw new Error('Vite 测试服务未启动')
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  browser = await chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE } : {}) })
  for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    const context = await browser.newContext({ viewport })
    const game = {id:'g', external_id:'L1', league_name:'葡超', starts_at:'2026-12-29T18:45:00Z',
      home_team:{name_zh:'卡萨皮亚',source_name:'Casa Pia AC'},away_team:{name_zh:'法马利康',source_name:'FC Famalicão'}}
    const percentages = [33.5,29.5,37.5,1.3,2.5,8.5,15.5,33.5,64,84.5,95,98,99.2,91,68.5,41.5,22,9.5]
    const markets = ['Casa Pia AC','Tie','FC Famalicão', ...Array.from({length:10},(_,i)=>'Casa Pia AC '+(i-4.5)),
      ...Array.from({length:5},(_,i)=>'Over '+(i+0.5))].map((label,i)=>({
      category:i<3?'1x2':i<13?'spreads':'totals',market_hash:'m'+i,line:i<13?i-7.5:i-12.5,
      outcomes:[{index:0,label,price:String(percentages[i]/100),decimal_odds:String(100/percentages[i]),filled:i===3},
        {index:1,label:i<3?'Not '+label:i<13?'FC Famalicão '+(7.5-i):'Under '+(i-12.5),price:i===5?null:String((100-percentages[i])/100)}]}))
    let refreshes = 0
    await context.route('**/*', route => {
      const url = new URL(route.request().url())
      if (url.origin !== base) return route.abort()
      if (!url.pathname.startsWith('/api/')) return route.continue()
      let data = {}
      if (url.pathname.endsWith('/session')) data = {username:'admin',csrf_token:'mock'}
      if (url.pathname.endsWith('/quick-parlay/games')) {
        assert.ok(url.searchParams.get('start_at'))
        refreshes++
        data = {games:[game]}
      }
      if (url.pathname.endsWith('/prices')) data = {markets,configured:true}
      if (url.pathname.endsWith('/prepare-selection')) {
        const body = route.request().postDataJSON()
        data = {market_hash:body.market_id,market_link_id:'link',outcome_id:String(body.outcome_index),outcome_label:body.outcome_label}
      }
      return route.fulfill({json:{data}})
    })
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    await page.clock.install({ time: new Date('2026-12-29T17:07:44Z') })
    await page.goto(base+'/quick-combo')
    const choices = page.locator('.quick-combo-outcome')
    await choices.first().waitFor()
    assert.equal(await choices.count(),36)
    const times = page.locator('input[type=datetime-local]')
    assert.equal(await times.first().inputValue(), '2026-12-30T02:00')
    assert.equal(await times.last().inputValue(), '2026-12-30T03:20')
    assert.equal(await page.locator('.is-filled').count(),1)
    assert.ok(await choices.nth(11).isDisabled())
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    if (process.env.QUICK_PREVIEW) await page.screenshot({path:process.env.QUICK_PREVIEW+viewport.width+'.png'})
    await choices.first().click()
    await page.locator('.slip').getByText(/已选 1/).waitFor()
    await page.locator('.is-selected').first().waitFor()
    if (process.env.QUICK_PREVIEW) await page.screenshot({path:process.env.QUICK_PREVIEW+'full-'+viewport.width+'.png',fullPage:true})
    assert.ok(await page.locator('.slip').evaluate(e=>e.getBoundingClientRect().bottom<=innerHeight))
    await choices.nth(1).click()
    await page.locator('.is-selected').filter({hasText:'否'}).waitFor()
    await page.getByText('刷新价格',{exact:true}).click()
    await page.getByText('刷新价格',{exact:true}).waitFor()
    assert.ok(refreshes>=2)
    const tick = page.waitForResponse(r => r.url().includes('/g/prices'))
    await page.clock.fastForward(60001)
    await tick
    await page.locator('.is-selected').filter({hasText:'否'}).waitFor()
    await page.locator('.slip a').click()
    await page.locator('.leg-list').getByText(/Not Casa Pia AC/).waitFor()
    const paused = refreshes
    await page.clock.fastForward(60001)
    assert.equal(refreshes,paused)
    await page.goBack()
    await page.locator('.is-selected').filter({hasText:'否'}).waitFor()
    await page.locator('.quick-combo-tab').getByText('NBA').click()
    await page.locator('.quick-combo-group h3').getByText('让分').waitFor()
    await page.locator('.quick-combo-tab').getByText('足球').click()
    await page.locator('.quick-combo-group h3').getByText('胜平负').waitFor()
    await choices.first().click()
    await page.locator('.is-selected').filter({hasText:'是'}).waitFor()
    await page.locator('.slip a').click()
    await page.locator('.leg-list').getByText(/Casa Pia AC/).waitFor()
    assert.ok(!(await page.locator('.leg-list').innerText()).includes('Not Casa Pia AC'))
    await page.goBack()
    await page.locator('.is-selected').filter({hasText:'是'}).waitFor()
    await page.locator('.slip').getByText(/已选 1/).click()
    await page.getByText('移除',{exact:true}).click()
    await page.locator('.slip').waitFor({state:'hidden'})
    console.log('Quick combo OK', viewport.width)
    await context.close()
  }
} finally {
  await browser?.close()
  server.kill()
}
