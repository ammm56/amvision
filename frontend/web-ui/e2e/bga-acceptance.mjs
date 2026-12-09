// 仅由隔离发布测试调用；前端与真实 API 都使用该测试创建的本机端口。
import {chromium} from 'playwright'
import {createServer} from 'vite'
import assert from 'node:assert/strict'
import path from 'node:path'
const [api,runtime,input]=process.argv.slice(2)
const url=new URL(api)
assert.equal(url.hostname,'127.0.0.1')
assert.ok(!['5600','5601',''].includes(url.port))
process.env.VITE_AMVISION_API_BASE_URL=api+'/api/v1'
process.env.VITE_AMVISION_WS_BASE_URL=api.replace('http:','ws:')+'/ws/v1'
const root=path.resolve(import.meta.dirname,'..')
const vite=await createServer({root,configFile:path.join(root,'vite.config.ts'),server:{host:'127.0.0.1',port:0},logLevel:'warn',
  plugins:[{name:'isolated-runtime-config',configureServer(server){
    server.middlewares.use('/runtime-config.local.json',(_req,res)=>{res.setHeader('Content-Type','application/json')
      res.end(JSON.stringify({apiBaseUrl:process.env.VITE_AMVISION_API_BASE_URL,wsBaseUrl:process.env.VITE_AMVISION_WS_BASE_URL}))})
  }}]})
let browser
try {
  await vite.listen()
  const base='http://127.0.0.1:'+vite.httpServer.address().port
  browser=await chromium.launch({channel:'msedge',headless:true})
  const page=await browser.newPage({viewport:{width:1440,height:1000}})
  page.setDefaultTimeout(30000)
  const errors=[]
  let onDraftFinish
  page.on('websocket',s=>s.on('framereceived',({payload})=>{
    if(typeof payload!=='string'||!payload.startsWith('{'))return
    try{const f=JSON.parse(payload);if(f.display_error)console.error('Runtime display:',JSON.stringify(f.display_error))
      if(f.type==='run.finished')onDraftFinish?.(f.payload)
      if(f.type==='display.unavailable')console.error('Display unavailable:',f.payload.node_id,f.payload.reason)
    }catch{}
  }))
  page.on('pageerror',error=>{errors.push(error.message);console.error('Page error:',error.message)})
  page.on('requestfailed',r=>{if(!r.url().includes('fonts/'))console.error('Request failed:',new URL(r.url()).pathname,r.failure()?.errorText)})
  await page.addInitScript(()=>localStorage.setItem('amvision.web-ui.locale','zh-CN'))
  const publish=runtime.startsWith('publish:')
  const target=base+(publish?'/workflows/graph/apps/'+runtime.slice(8):'/workflows/runtime/'+runtime+'/app-mode')
  await page.goto(target)
  await page.locator('.workflow-graph-toolbar, .app-mode-inputs, .auth-form').first().waitFor({timeout:45000}).catch(async e=>{
    console.error('Current route:',new URL(page.url()).pathname,'Page:',(await page.locator('body').innerText()).slice(0,650));throw e})
  if(await page.locator('.auth-form').count()){
    await page.locator('[autocomplete=username]').fill(process.env.AMVISION_BGA_TEST_USER)
    await page.locator('[autocomplete=current-password]').fill(process.env.AMVISION_BGA_TEST_PASSWORD)
    await page.locator('.auth-form button[type=submit]').click()
    await page.waitForURL(u=>!u.pathname.includes('login'))
    await page.goto(target)
  }
  if(publish){
    const teach=page.getByRole('button',{name:'阵列示教',exact:true}).first()
    if(process.env.AMVISION_BGA_TEACH==='1'){
      await teach.waitFor()
      const inputs=page.locator('.workflow-graph-preview-inputs input[type=file]')
      if(!await inputs.count())await page.locator('.workflow-graph-toolbar__inspector-action').click()
      await inputs.setInputFiles(input)
      await teach.click()
      const settings=page.getByRole('dialog').last()
      await settings.getByRole('button',{name:'检查本次文件',exact:true}).click()
      const teachSvg=settings.locator('svg.teach')
      await teachSvg.waitFor({timeout:120000})
      assert.equal(await teachSvg.locator('circle').count(),961)
      // 仅试取参，不把演示点击的整数像素覆盖样本的亚像素搜索格。
      for(const [name,index] of [['原点',0],['同行参照',30],['同列参照',930]]){
        await settings.getByRole('button',{name,exact:true}).click()
        await teachSvg.locator('circle').nth(index).click({force:true})
      }
      await settings.locator('[data-confirm-cancel]').click()
      await page.getByRole('button',{name:'局部凸起',exact:true}).first().click()
      const ball=page.getByRole('dialog').last()
      const percentile=ball.getByRole('spinbutton',{name:'高度分位数',exact:true})
      assert.equal(await percentile.inputValue(),'99.5')
      await percentile.fill('95')
      await ball.getByRole('alert').filter({hasText:'有无分位数不能超过高度分位数'}).waitFor()
      assert.ok(await percentile.evaluate(e=>e===document.activeElement),'editing must not lose keyboard focus')
      await percentile.fill('99.5')
      assert.ok(await ball.getByRole('button',{name:'应用',exact:true}).isEnabled())
      await ball.getByRole('button',{name:'检查本次文件',exact:true}).click()
      await ball.locator('figure.ring-detail').waitFor({timeout:120000})
      await ball.locator('svg.teach').first().locator('circle').nth(1).click({force:true})
      await ball.locator('figure.ring-detail figcaption').filter({hasText:'R01C02'}).waitFor()
      await ball.getByRole('button',{name:'板环外半径 (px)',exact:true}).click()
      await ball.locator('figure.ring-detail svg').click({position:{x:65,y:65}})
      await ball.locator('[data-confirm-cancel]').click()
    }
    await teach.click()
    const dialog=page.getByRole('dialog').last()
    await dialog.getByRole('button',{name:'应用',exact:true}).click()
    const save=page.waitForResponse(r=>r.request().method()==='PUT'&&r.url().includes('/applications/'))
    await page.locator('.workflow-graph-toolbar').getByRole('button',{name:'保存',exact:true}).click()
    assert.ok((await save).ok())
    await page.reload()
    await teach.waitFor()
    if(process.env.AMVISION_BGA_FULL==='1'){
      await page.getByRole('button',{name:'高度积分估计',exact:true}).first().click()
      const settings=page.getByRole('dialog').last()
      await settings.getByText('栅格面积估计',{exact:true}).first().waitFor()
      assert.equal(await settings.getByRole('spinbutton',{name:'最大支持距离（标定长度单位）'}).inputValue(),'0.15')
      assert.equal(await settings.getByRole('spinbutton',{name:'支持方窗半宽 (px)'}).count(),0)
      await settings.locator('[data-confirm-cancel]').click()
    }
    if(process.env.AMVISION_BGA_DRAFT_PREVIEW==='1'){
      const inputs=page.locator('.workflow-graph-preview-inputs input[type=file]')
      if(!await inputs.count())await page.locator('.workflow-graph-toolbar__inspector-action').click()
      await inputs.setInputFiles(input)
      const finished=new Promise((resolve,reject)=>{
        const timer=setTimeout(()=>reject(new Error('Draft preview timed out')),360000)
        onDraftFinish=value=>{clearTimeout(timer);resolve(value)}
      })
      await page.locator('.workflow-graph-toolbar').getByRole('button',{name:'预览',exact:true}).click()
      const done=await finished
      assert.equal(done.status,'succeeded',JSON.stringify(done.error))
      await page.locator('.surface-result').filter({hasText:'R02C30'}).first().waitFor({state:'attached',timeout:60000})
    }
    await page.locator('.workflow-graph-toolbar').getByRole('button',{name:'发布',exact:true}).click()
    await page.getByRole('dialog').locator('textarea').fill('Isolated board acceptance')
    const version=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/versions'))
    await page.getByRole('dialog').getByRole('button',{name:'发布',exact:true}).click()
    const response=await version
    assert.ok(response.ok(),await response.text())
    console.log('PUBLISHED='+(await response.json()).workflow_app_version_id)
  } else {
  await page.locator('.app-mode-inputs input[type=file]').setInputFiles(input)
  const start=performance.now()
  const [request]=await Promise.all([
    page.waitForRequest(r=>r.method()==='POST'&&r.url().includes('/invoke/upload')),
    page.locator('.runtime-app-mode').getByRole('button',{name:'运行',exact:true}).click(),
  ])
  const response=await request.response()
  assert.ok(response,request.failure()?.errorText??'Upload did not return a response')
  const run=await response.json()
  console.log('Browser upload-to-result seconds: '+((performance.now()-start)/1000).toFixed(3))
  assert.equal(run.state,'succeeded',JSON.stringify(run.error))
  const show=page.locator('.app-mode-displays__slot').first().locator('header button')
  await show.click()
  const panel=page.locator('.workflow-preview-table-viewer')
  await panel.locator('.site-results').waitFor()
  assert.equal(await panel.locator('.site-results figure').first().locator('circle').count(),792)
  assert.equal(await panel.locator('tbody tr').first().locator('td').nth(3).innerText(),'0.468')
  await panel.locator('.workflow-preview-table tbody tr').nth(1).click()
  assert.match(await panel.locator('.site-results figure').nth(1).textContent(),/R01C02/)
  if(process.env.AMVISION_BGA_FULL==='1'){
    await panel.locator('.workflow-preview-table-viewer__toolbar button').click()
    await page.locator('.app-mode-displays__slot').nth(1).locator('header button').click()
    await panel.locator('.site-results figure').nth(2).waitFor()
    assert.match(await panel.locator('.site-results figure').nth(1).textContent(),/栅格面积估计/)
    await panel.locator('.workflow-preview-table-viewer__toolbar button').click()
    const surfaces=await page.locator('.surface-result').allTextContents().then(x=>x.join(' '))
    assert.match(surfaces,/R02C30/)
    assert.match(surfaces,/F = 0\.349 mm/)
    assert.match(surfaces,/y = 0\.382 mm/)
    assert.equal(await page.locator('.surface-result figcaption').count(),4)
  }
  assert.deepEqual(errors,[])
  console.log('Browser: uploaded original TIFF, 792 sites, R01C02 geometry selected')
  }
} finally { await browser?.close();await vite.close() }
