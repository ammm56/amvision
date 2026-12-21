/** 离线加载构建结果，检查每个注册点的弹窗、提交和撤销。 */
import { createRequire } from 'node:module'
import { join, resolve } from 'node:path'
import { readFileSync } from 'node:fs'
import assert from 'node:assert/strict'

const client = resolve(import.meta.dirname, '../../../frontend/web-ui')
const { chromium } = createRequire(join(client,'package.json'))('playwright')
const registry = JSON.parse(readFileSync(join(import.meta.dirname, 'editors.json'),'utf8'))
const bundle = (name) => readFileSync(join(process.argv[2],name),'utf8')
const browser = await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_BROWSER_CHANNEL||'chrome'})
try {
  const page = await browser.newPage({ viewport:{width:1440,height:900},offline:true })
  const errors=[]
  page.on('pageerror',e=>errors.push(e.stack))
  page.on('console',e=>{if(e.type()==='error')errors.push(e.text())})
  await page.setContent('<html lang="zh-CN"><body><section></section></body></html>')
  const counts=await page.evaluate(async ({registry,js,css})=>{
    const bundle=await import(URL.createObjectURL(new Blob([js],{type:'text/javascript'})))
    const shadow=document.querySelector('section').attachShadow({mode:'open'})
    const style=document.createElement('style')
    style.textContent=css
    const root=document.createElement('div')
    shadow.append(style,root)
    const tick=()=>new Promise(resolve=>setTimeout(resolve,15))
    const counts={mounted:0,commits:0,panels:0,closed:0}
    for(const [exportId,targets] of Object.entries(registry))for(const target of targets){
      const [node,parameter]=target.split(':')
      const controller=new AbortController()
      const snapshot={expected:'1',parameters:{},documentId:'test',nodeId:'test',nodeType:'custom.metrology3d.'+node,parameter,readonly:false,
        cloudInputs:['cloud'],cloudRunId:'run',upstream:{cloud:[{nodeId:'source',nodeTypeId:'source',outputPort:'cloud',parameters:{}}]},
        cloudDisplays:[{id:'one',label:'cloud',projectId:'project',sourceNodeId:'source',sourcePort:'cloud',payload:{state:'ready',spatial:{frame_id:'world',length_unit:'millimeter'}}}]}
      const host={
        async commit(expected,patch){
          if(expected!=='1'||!patch.set[parameter??'settings'])throw Error('invalid patch '+target)
          counts.commits++
          return {status:'applied'}
        },
        mountCloudPreview(slot,id){
          if(id!=='one')throw Error('unknown display')
          counts.panels++
          return {update(){},dispose(){counts.closed++}}
        },
      }
      const view=bundle.views[exportId](root,{snapshot,signal:controller.signal,host,kind:parameter?'parameterEditor':'inspector'})
      await view.update(snapshot)
      await tick()
      const button=root.querySelector('button')
      if(!button)throw Error('missing button '+target)
      button.click()
      await tick()
      if(!root.querySelector('dialog[open]'))throw Error('missing dialog '+target)
      if(node==='crop-roi'){
        const select=root.querySelector('dialog select')
        if(!counts.panels)throw Error('no cloud viewer')
        if(root.querySelector('.apply').disabled&&select){
          select.selectedIndex=Array.from(select.options).findIndex(o=>o.textContent.includes('输入'))
          select.dispatchEvent(new Event('change',{bubbles:true}))
          await tick()
        }
        root.querySelector('.apply').click()
        await tick()
      }
      await view.update({...snapshot,readonly:true})
      await tick()
      if(!button.disabled)throw Error('writable '+target)
      controller.abort()
      view.dispose()
      if(root.children.length)throw Error('leaked editor '+target)
      counts.mounted++
    }
    return counts
  },{registry,js:bundle('index.mjs'),css:bundle('style.css')})
  console.log(counts)
  assert.deepEqual(errors,[])
  assert.equal(counts.commits,1)
  assert.equal(counts.panels,counts.closed)
} finally {
  await browser.close()
}
