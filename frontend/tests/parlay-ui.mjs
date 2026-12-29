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
  for (const width of [1440, 960, 390]) {
    const context = await browser.newContext({viewport:{width,height:960}})
    const legs = ['Not Casa Pia','Under 3.5'].map((outcome_label,i)=>({
      id:String(i),game_id:'g',market_hash:'m'+i,is_outcome_one:!!i,market_link_id:'l'+i,outcome_id:'o'+i,
      home:'卡萨皮亚',away:'法马利康',outcome_label,starts_at:'2026-12-29T18:45:00Z',
      market_question:'Casa Pia vs Famalicão: '+(i?'全场大小 3.5':'胜平负 · Casa Pia'),
      reference_decimal_odds:i?'1.25':undefined,reference_price:i?undefined:'0.706'
    }))
    await context.addInitScript(items=>localStorage.setItem('sxbet_parlay_legs',JSON.stringify(items)),legs)
    const marketHash='0x'+'a'.repeat(64)
    const record={wallet_id:'w',base_token:'usdc',id:'r',legs,leg_count:2,created_at:'2026-12-29T12:00:00Z',base_token_symbol:'USDC',stake_amount:'5',state:'requesting'}
    let writes=0
    await context.route('**/*',route=>{
      const req=route.request(), url=new URL(req.url())
      if (url.origin!==base) return route.abort()
      if (!url.pathname.startsWith('/api/')) return route.continue()
      let data={}
      if(url.pathname.endsWith('/ws-token')) data={token:'test',ws_url:'wss://mock.invalid/ws'}
      if (url.pathname.endsWith('/session')) data={username:'admin',csrf_token:'test'}
      if (url.pathname.endsWith('/wallets')) data=[{id:'w',label:"wellmax's SX Bet"}]
      if (url.pathname.endsWith('/parlays')) data={items:[],execution_enabled:true}
      if(req.method()==='POST'){
        writes++
        if(url.pathname.endsWith('/parlays')) {
          assert.equal(req.postDataJSON().legs.length,2)
          data={parlay:record}
        } else if(url.pathname.endsWith('/rfq')) {
          if(width!==1440) return route.fulfill({status:400,json:{error:{message:'SX 直接询价访问被拒绝（HTTP 403）'}}})
          data={...record,parlay_market_hash:marketHash,quote_expires_at:new Date(Date.now()+30000).toISOString(),
            state:'quoted',quoted_percentage_odds:'100',quoted_decimal_odds:'1.78',expected_payout:'8.9'}
        } else if(url.pathname.endsWith('/quote')) {
          assert.equal(req.postDataJSON().parlay_market_hash,marketHash)
          assert.ok(req.postDataJSON().remaining_seconds<=55)
          data={...record,parlay_market_hash:marketHash,quote_expires_at:new Date(Date.now()+30000).toISOString(),state:'quoted',quoted_percentage_odds:'100',quoted_decimal_odds:'1.78',expected_payout:'8.9'}
        }
        else throw Error('Unexpected submission')
      }
      return route.fulfill({json:{data}})
    })
    const page=await context.newPage()
    page.setDefaultTimeout(4500)
    await page.goto(base+'/combos')
    await page.getByText('实盘已启用').waitFor()
    assert.equal(await page.locator('.leg-list li').count(),2)
    assert.equal(await page.locator('.odds').count(),2)
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    if(process.env.PARLAY_PREVIEW)await page.screenshot({path:process.env.PARLAY_PREVIEW+width+'.png',fullPage:true})
    const create=page.getByRole('button',{name:'创建并获取报价'})
    await page.locator('.amount input').fill('0')
    assert.ok(await create.isDisabled())
    await page.locator('.presets button').nth(1).click()
    await create.click()
    if(width===1440) {
      await page.getByRole('button',{name:'确认提交串关'}).waitFor()
      assert.equal(writes,2)
      await context.close()
      console.log('Direct quote OK',width)
      continue
    }
    await page.getByRole('alert').filter({hasText:'SX 直接询价访问被拒绝（HTTP 403）'}).waitFor()
    await page.routeWebSocket('wss://mock.invalid/ws',ws=>ws.onMessage(raw=>{
      const msg=JSON.parse(raw.toString())
      if(msg.connect) return ws.send(JSON.stringify({id:1,connect:{}}))
      const channel='parlay_markets:global'
      assert.equal(msg.subscribe.channel,channel)
      ws.send(JSON.stringify({id:2,subscribe:{}}))
      const data={marketHash,baseToken:'USDC',requestSize:'5000000',
        legs:legs.map(l=>({marketHash:l.market_hash,bettingOutcomeOne:l.is_outcome_one})).reverse()}
      if(width===390) delete data.requestSize
      for(const variant of [{requestSize:'1'},{baseToken:'other'},{legs:[data.legs[0],data.legs[0]]},{legs:data.legs.map(l=>({...l,bettingOutcomeOne:false}))},null]){
        const payload=variant?{...data,marketHash:'0x'+'b'.repeat(64),...variant}:data
        ws.send(JSON.stringify({push:{channel,pub:{data:payload}}}))
      }
    }))
    await page.getByRole('button',{name:'开启询价监听'}).click()
    await page.getByText(width===390?'无法核对金额':'本金一致',{exact:false}).waitFor()
    assert.equal(writes,2)
    await page.getByRole('button',{name:'确认匹配并获取报价'}).click()
    await page.getByRole('button',{name:'确认提交串关'}).waitFor()
    assert.equal(writes,3)
    console.log('Parlay UI OK',width)
    await context.close()
  }
} finally {
  await browser?.close()
  server.kill()
}
