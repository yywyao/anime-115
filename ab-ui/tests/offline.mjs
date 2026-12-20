// Run against a local static build only. No authentication, production access or external I/O.
import {chromium} from '@playwright/test'
import {createServer} from 'node:http'
import {readFileSync,writeFileSync,mkdirSync,existsSync} from 'node:fs'
import {resolve,extname,sep} from 'node:path'
import {strict as assert} from 'node:assert'
import {once} from 'node:events'
import {gzipSync} from 'node:zlib'
const root=resolve(process.argv[2]||'dist'), out=resolve(process.argv[3]||'test-results/offline')
const runs=Number(process.argv[4]||1)
mkdirSync(out,{recursive:true})
const titles=['深空列车','白昼航线','风的邮局','游星奇谈','群岛信使','小满旅行社','山间夜话','观测者与来自另一个世界的蓝色信号','浮光之城','未完待续']
const cards=Array.from({length:36},(_,i)=>({bgm:400602+i,name:'Orbit '+(i+1),name_cn:titles[i%10]+(i>=10?' '+(1+Math.floor(i/10)):''),
 date:'2026-04-01',poster:'/test'+i+'.jpg',backdrop:'/sky'+i+'.jpg',score:7+i%10/10,eps:12,summary:'列车沿着极夜的边界驶向北方。见习观测员小夏，接到了一封来自三十年前的信。',tags:['冒险','科幻']}))
const releases=[5,4,3,2,1].flatMap(episode=>[
  {mikan:5,episode,title:'[晨星字幕组] 深空列车 - 0'+episode+' [1080p][简日]',torrent:'https://example.invalid/'+episode+'/jp',rss_url:'https://example.invalid/rss',group:'晨星字幕组',size:456000000,resolution:'1080p',season:1,subtitle:'CHS,JP',subtitle_tags:['简日'],pub:'2026-06-15T12:00:00Z'},
  {mikan:5,episode,title:'[晨星字幕组] 深空列车 - 0'+episode+' [1080p][繁日]',torrent:'https://example.invalid/'+episode+'/tc',rss_url:'https://example.invalid/rss',group:'晨星字幕组',size:454000000,resolution:'1080p',season:1,subtitle:'CHT,JP',subtitle_tags:['繁日'],pub:'2026-06-15T11:00:00Z'},
])
const subscriptions=[{id:'sub-tcn',title:'深空列车',series:'深空列车',season:1,rss_url:'https://example.invalid/rss',limit:3,enabled:true,group:'晨星字幕组',resolution:'1080p',subtitle_tags:['繁日'],subtitle_effect:'',total:1,created:'2026-06-15 12:00:00'}]
const preview={ok:true,token:'sample',folder:'/115/anime/深空列车',season:1,total:12,present:[1,2,4,6,7,8,9,11],pending:[10],missing:[3,5,12],unavailable:[],unknown:[],warnings:[],items:[3,5,12].map(n=>({id:String(n),title:'[晨星字幕组] 深空列车 '+(n===12?'01–12 合集':'E0'+n),episodes:n===12?Array.from({length:12},(_,i)=>i+1):[n],overlap:n===12?[1,2,4,6,7,8,9,11]:[],restore:n===5?[5]:[],selected:n===3,size:456000000,group:'晨星字幕组',resolution:'1080p'}))}
let writes=[],stale=false,nextJob=0
const jobs=new Map()
const collectionStatus=new Map([[400602,{type:3,rate:8}],[400622,{type:0,rate:0}]])
function api(path,body,method='GET'){
 const name=path.split('/').at(-1)
 if(name==='session')return {authenticated:true,user:'demo'}
 if(name==='account'&&path.includes('/bangumi/'))return {configured:true,bound:true,user:{user_id:1,username:'demo',nickname:'Demo'},token:{expires_at:'2027-01-01',needs_reauth:false,reauth_reason:''},settings:{auto_mode:'sync_only',auto_since:null,baseline_apply:false,actions:{wish:{action:'none'},doing:{action:'none'},done:{action:'none'},on_hold:{action:'none'},dropped:{action:'none'}}},sync:{last_pull_at:null,last_push_at:null,last_error:'',outbox:0,pulled_total:1},actions_log:[],pending_follow:[]}
 if(path.endsWith('/bangumi/collections/status-map'))return {bound:true,items:Object.fromEntries(collectionStatus)}
 if(path.endsWith('/bangumi/collections')&&method==='POST'){
   const p=JSON.parse(body||'{}'), bgm=Number(p.bgm), cur=collectionStatus.get(bgm)||{type:0,rate:0}
   const next={type:p.type!==undefined?Number(p.type):cur.type,rate:p.rate!==undefined?Number(p.rate):cur.rate}
   if(!next.type&&!next.rate) collectionStatus.delete(bgm); else collectionStatus.set(bgm,next)
   writes.push({name:'collect',body:p}); return {ok:true,item:next.type?next:null,action:{action:'none'}}
 }
 if(path.endsWith('/bangumi/collections'))return {bound:true,items:[{bgm:400602,type:3,rate:8,subject:cards[0]}],counts:{3:1},total:1}
 if(path.includes('/bangumi/collections/')&&method==='GET'){const bgm=Number(name);return {bound:true,item:collectionStatus.get(bgm)?{...collectionStatus.get(bgm),subject:cards[0]}:null}}
 if(path.endsWith('/bangumi/sync')&&method==='POST')return {ok:true,pulled:1,changed:0,pushed_now:0}
 if(path.endsWith('/subscriptions/check/async'))return {ok:true,id:'check-'+(++nextJob),kind:'subscription_check',state:'done',result:{ok:true,checked:1,submitted:0,failed:0,duplicates:0,uncertain:0,items:[{series:'深空列车',checked:true,submitted:0}]}}
 if(path.endsWith('/subscriptions/toggle')&&method==='POST'){const p=JSON.parse(body||'{}');const r=subscriptions.find(x=>x.id===p.id);if(r)r.enabled=!!p.enabled;return {ok:true,subscription:r||null}}
 if(path.endsWith('/subscriptions/remove')&&method==='POST'){const p=JSON.parse(body||'{}');const i=subscriptions.findIndex(x=>x.id===p.id);if(i>=0)subscriptions.splice(i,1);return {ok:i>=0,count:subscriptions.length}}
 if(path.endsWith('/subscriptions/seasons/check'))return {ok:true,created:[],pushed:[]}
 if(path.endsWith('/subscriptions/suggest'))return {ok:true,rule:{id:'r1',name:'晨星 1080p 简日'},group:'晨星字幕组',resolution:'1080p',subtitle_tags:['简日'],subtitle_effect:'',limit_mode:'new',recent_n:1,auto_subscribe:true}
 if(name==='status')return {ok:true,cookie_ok:true,root:{path:'anime'},active:'alist'}
 if(name==='discover')return {hero:cards.slice(0,3),today:cards.slice(0,8),season:cards.slice(8,15),top:cards.slice(16,25),related:[],week:Array.from({length:7},(_,i)=>({weekday:i+1,items:cards.slice(i,i+4)})),weekday:1,total:36,airing_total:28}
 if(name==='search2')return {items:cards}
 if(path.includes('/meta/')){const item=cards.find(x=>x.bgm===Number(name))||cards[0];return {...item,preferred_poster:item.poster,preferred_backdrop:item.backdrop,region:'jp',images:{},subject:{...item,total_episodes:12},subs:subscriptions,genres:['科幻','冒险'],characters:[],relations:[],persons:[],mikan:[5],tmdb:[{season:1,kind:'tv',id:3}]}}
 if(path.endsWith('/subscriptions'))return {items:subscriptions.map(x=>({...x}))}
 if(name==='releases')return {items:releases,groups:['晨星字幕组'],title:titles[0],mikan:[5]}
 if(path.includes('/refill/jobs/')){
   return jobs.get(decodeURIComponent(name))||{ok:false,id:name,kind:'refill_preview',state:'failed',error:'后台任务不存在'}
 }
 if(path.endsWith('/refill/preview')){
   const id='preview-'+(++nextJob)
   jobs.set(id,{ok:true,id,kind:'refill_preview',state:'done',result:preview})
   return {ok:false,id,kind:'refill_preview',state:'queued'}
 }
 if(path.endsWith('/refill/submit')){
   writes.push({name:'submit',body:JSON.parse(body)})
   if(stale)return {ok:false,id:'submit-'+(++nextJob),kind:'refill_submit',state:'failed',code:'recheck',error:'目录已变化'}
   return {ok:true,id:'submit-'+(++nextJob),kind:'refill_submit',state:'done',result:{ok:true,submitted:1,results:[{ok:true,tid:'test1',title:'深空列车'}]}}
 }
 if(path.endsWith('/subscribe/async')||path.endsWith('/transfer/async')){
   const name=path.endsWith('/subscribe/async')?'subscribe':'transfer'
   const payload=JSON.parse(body); writes.push({name,body:payload})
   let result
   if(name==='subscribe'){
     const rec={id:'sub-'+(++nextJob),title:payload.title,series:payload.title,season:payload.season||1,rss_url:payload.rss_url,limit:payload.limit||3,enabled:true,group:payload.group,resolution:payload.resolution,subtitle_tags:payload.subtitle_tags||[],subtitle_effect:payload.subtitle_effect||''}
     subscriptions.push(rec)
     result={ok:false,saved:true,created:true,subscription:rec,transfer:{ok:false,results:[],message:'模拟失败'}}
   } else {
     result={ok:true,submitted:1,results:[{ok:true,tid:'test1',title:'深空列车'}]}
   }
   return {ok:true,id:name+'-'+(++nextJob),kind:name==='subscribe'?'subscribe':'transfer',state:'done',result}
 }
 if(path.endsWith('/subscriptions/update')){
   const payload=JSON.parse(body); const rec=subscriptions.find(x=>x.id===payload.id)
   if(rec){ for(const k of ['limit','season','enabled','group','resolution','subtitle_tags','subtitle_effect']) if(k in payload) rec[k]=payload[k] }
   writes.push({name:'update-subscription',body:payload}); return {ok:true,subscription:rec||null}
 }
 if(name==='tasks')return {items:[],groups:[],tasks:[],counts:{},pending:[],history:[]}
 return {ok:true,items:[],counts:{},groups:[],subscriptions:[],rules:[],list:[],total:0,configured:false}
}
function poster(url){
 const i=Number(url.match(/(?:test|sky)(\d+)/)?.[1]||0), wide=url.includes('sky'),w=wide?960:360,h=wide?540:480
 const [a,b,c]=[['#131941','#667cbd','#feceae'],['#013148','#14918d','#dfffe2'],['#4c1840','#f68277','#ffdfab'],['#1a1931','#724486','#facabc'],['#132c32','#629384','#eddbaf']][i%5]
 return '<svg xmlns="http://www.w3.org/2000/svg" width="'+w+'" height="'+h+'"><defs><linearGradient id="s" x2="0" y2="1"><stop stop-color="'+a+'"/><stop offset="0.55" stop-color="'+b+'"/><stop offset="1" stop-color="'+c+'"/></linearGradient></defs><rect width="100%" height="100%" fill="url(#s)"/><circle fill="'+c+'" cx="'+w*(.68-i%3*.16)+'" cy="'+h*.34+'" r="'+(54+i%4*15)+'"/>'+Array.from({length:40},(_,j)=>'<circle fill="white" opacity=".6" r="1.2" cx="'+((j*237.8)%w)+'" cy="'+(j*j*67%200)+'"/>').join('')+'<path fill="'+a+'" opacity=".7" d="M0 360 L140 220 L220 330 L340 265 L580 450 L790 300 L960 390 V550 H0Z"/><path fill="'+a+'" d="M0 326 L180 400 L360 340 L510 470 L910 380 L960 360 V550 H0Z"/></svg>'
}
const cache=new Map()
const server=createServer(async(req,res)=>{
 const url=new URL(req.url,'http://localhost'),path=url.pathname
 const respond=(data,type,code=200,age=0)=>{res.writeHead(code,{'Content-Type':type,'Cache-Control':age?'max-age='+age:'no-store'});res.end(data)}
 if(path.endsWith('/poster'))return respond(poster(decodeURIComponent(req.url)),'image/svg+xml',200,3600)
 if(path.startsWith('/api/')){
  let b='';for await (const chunk of req)b+=chunk
  const response=api(path,b,req.method)
  return respond(JSON.stringify(response),'application/json',response.detail?409:200)
 }
 const file=resolve(root,'.'+(path==='/'?'/index.html':path))
 if(!file.startsWith(root+sep)||!existsSync(file))return respond('missing','text/plain',404)
 const mime={'.js':'text/javascript','.css':'text/css','.html':'text/html','.png':'image/png','.svg':'image/svg+xml','.webmanifest':'application/manifest+json'}[extname(file)]
 if(!mime)return respond('unsupported','text/plain',404)
 if(!cache.has(file))cache.set(file,readFileSync(file))
 respond(cache.get(file),mime,200,path.startsWith('/assets/')?3600:0)
})
server.listen(0,'127.0.0.1')
await once(server,'listening')
const base='http://127.0.0.1:'+server.address().port
const browser=await chromium.launch({executablePath:process.env.TEST_BROWSER||undefined,headless:true})
const rows=[],issues=[]
async function check(page,label){
 const info=await page.evaluate(()=>({overflow:['html','body','main'].some(s=>{const n=document.querySelector(s);return n&&n.scrollWidth-n.clientWidth>1}),bad:[...document.images].filter(i=>i.complete&&i.src&&!i.naturalWidth).length,text:document.body.innerText.length}))
 if(info.overflow||info.bad||info.text<10)issues.push([label,info])
 await page.screenshot({path:out+'/'+label+'.png',animations:'disabled'})
}
const auditRows=[], auditButtons=[]
async function runAudit(page,device){
 const act=async(name,fn)=>{try{await fn(); auditRows.push({device,name,ok:true})}catch(e){auditRows.push({device,name,ok:false,error:String(e?.message||e).slice(0,160)})}}
 const go=async route=>{if(await page.locator('dialog[open]').count()){await page.keyboard.press('Escape');await page.waitForTimeout(80)}await page.evaluate(r=>{location.hash='/'+r},route); await page.waitForTimeout(320)}
 const collect=async route=>{await go(route); const ls=await page.locator('button:visible').evaluateAll(els=>els.map(e=>(e.innerText||e.getAttribute('aria-label')||e.getAttribute('title')||'').trim()).filter(Boolean)); auditButtons.push({device,route,buttons:[...new Set(ls)]})}
 for(const r of ['discover','search?q=深空','calendar','meta/400602','rss','tasks','rules','collection','settings','status']) await act('collect:'+r,()=>collect(r))
 await act('discover-controls',async()=>{await go('discover'); for(const text of ['今日','本周','本季','高分','换一换']){const b=page.locator('main button:visible').filter({hasText:new RegExp('^'+text+'$')}).first(); if(await b.count()){await b.click(); await page.waitForTimeout(80)}}})
 await act('search-controls',async()=>{await go('search?q=深空'); const q=page.getByRole('textbox',{name:'搜索番剧'}); await q.fill('列车'); await q.press('Enter'); await page.waitForTimeout(180); await q.fill(''); await page.waitForTimeout(80)})
 await act('calendar-controls',async()=>{await go('calendar'); await page.locator('#calendar-tab-4').click(); await page.locator('#calendar-tab-4[aria-selected=true]').waitFor(); const back=page.getByRole('button',{name:'回到今天'}); if(await back.count()) await back.click()})
 await act('favorite-buttons',async()=>{await go('meta/400602'); const group=page.locator('[aria-label="Bangumi 收藏状态"]:visible').first(); await group.waitFor(); for(const label of ['想看','在看','看过','搁置','抛弃']){const b=group.getByRole('button',{name:label,exact:true}); await b.click(); await page.waitForTimeout(80); assert.equal(await b.getAttribute('aria-pressed'),'true')} const ab=group.getByRole('button',{name:'抛弃',exact:true}); await ab.click(); await page.waitForTimeout(80); assert.equal(await ab.getAttribute('aria-pressed'),'false'); const rate=page.getByRole('button',{name:/评分|\\d+ 分/}).first(); if(await rate.count()){await rate.click(); const n8=page.getByRole('button',{name:'8',exact:true}).first(); if(await n8.count()) await n8.click()} assert(writes.some(w=>w.name==='collect'))})
 await act('meta-sub-controls',async()=>{await go('meta/400602'); for(const text of ['暂停','恢复','检查']){const b=page.locator('main button:visible').filter({hasText:new RegExp('^'+text+'$')}).first(); if(await b.count()){await b.click(); await page.waitForTimeout(250)}} const edit=page.locator('main button:visible').filter({hasText:/^编辑$/}).first(); if(await edit.count()){await edit.click(); await page.waitForTimeout(150); const save=page.getByRole('button',{name:'保存',exact:true}).last(); if(await save.count()) await save.click(); await page.waitForTimeout(150)}})
 await act('rss-filters',async()=>{await go('rss'); for(const text of ['全部','追新中','已完结','已暂停']){const b=page.locator('main button:visible').filter({hasText:new RegExp('^'+text+'$')}).first(); if(await b.count()){await b.click(); await page.waitForTimeout(80)}}})
 await act('rss-actions',async()=>{await go('rss'); const edit=page.locator('main button:visible').filter({hasText:/^编辑$/}).first(); if(await edit.count()){await edit.click(); await page.locator('#rss-edit-version').waitFor(); await page.locator('#rss-edit-version').selectOption('简日'); await page.getByRole('button',{name:'保存',exact:true}).last().click(); await page.waitForTimeout(250); assert(writes.some(w=>w.name==='update-subscription'&&(w.body.subtitle_tags||[]).includes('简日')))} const check=page.locator('main button:visible').filter({hasText:/^检查$/}).first(); if(await check.count()){await check.click(); await page.waitForTimeout(200)} const pause=page.locator('main button:visible').filter({hasText:/^(暂停|恢复)$/}).first(); if(await pause.count()){await pause.click(); await page.waitForTimeout(150)}})
 await act('rules-modal',async()=>{await go('rules'); const b=page.locator('main button:visible').filter({hasText:/新建规则|新增规则/}).first(); if(await b.count()){await b.click(); await page.waitForTimeout(150); await page.keyboard.press('Escape')}})
 await act('help-tip',async()=>{await go('discover'); const b=page.locator('button[aria-label*="帮助"], button[title*="帮助"]').first(); if(await b.count()){await b.click(); await page.waitForTimeout(100); await page.keyboard.press('Escape')}})
 for(const route of ['settings','status','collection','rules','tasks']){
  await act('safe-click:'+route,async()=>{await go(route); const labels=await page.locator('main button:visible:not([disabled])').evaluateAll(els=>els.map(e=>(e.innerText||'').trim()).filter(Boolean)); const deny=/移除|删除|清空|清除|退出|重置|恢复默认|解绑|取消|取消订阅|停止|卸载|切换面板|立即同步|导入|下载|执行|应用|关闭全部|暂停全部/i; for(const label of [...new Set(labels)]){if(deny.test(label)||label.length>12)continue; const re=new RegExp('^'+label.replace(/[.*+?^${}()|[\\]\\\\]/g,'\\\\$&')+'$'); const b=page.locator('main button:visible').filter({hasText:re}).first(); if(!(await b.count()))continue; try{await b.click({timeout:800}); await page.waitForTimeout(80); if(await page.locator('dialog[open]').count()) await page.keyboard.press('Escape'); if(!page.url().includes('/'+route)) await go(route)}catch{}}})
 }
}
async function trial(device,width,height,i){
 const mobile=width<768
 const ctx=await browser.newContext({viewport:{width,height},hasTouch:mobile,isMobile:mobile,reducedMotion:'reduce',serviceWorkers:'block'})
 const page=await ctx.newPage()
 page.setDefaultTimeout(6000)
 page.on('pageerror',e=>issues.push([device,page.url(),e.message]))
 page.on('console',m=>{if(m.type()==='error' && !(stale && m.text().includes('409')))issues.push([device,page.url(),m.text().slice(0,160)])})
 const cdp=await ctx.newCDPSession(page)
 await cdp.send('Network.enable')
 await cdp.send('Network.setBlockedURLs',{urls:['https://*','http://localhost/*']})
 const shot=async name=>{if(!i){await page.waitForTimeout(280);await check(page,device+'-'+name)}}
 const press=async locator=>mobile?locator.tap():locator.click()
 const now=()=>performance.now()
 const measure=async selector=>{await page.waitForFunction(selector,undefined,{polling:'raf'});return Math.round(await page.evaluate(()=>performance.now()))}
 try{
  for(const kind of ['cold','warm']){
   if(kind==='warm')await page.reload({waitUntil:'commit'})
   else await page.goto(base+'/#/discover',{waitUntil:'commit'})
   const home=await measure(()=>document.querySelector('main h2'))
   const sizes=await page.evaluate(()=>performance.getEntriesByType('resource').filter(x=>x.name.includes('/assets/')).map(x=>[x.name.split('/').at(-1),x.transferSize]))
   if(kind==='cold')await shot('home')
   await page.evaluate(()=>{sessionStorage.clear();location.hash='/search'})
   const q=page.getByRole('textbox',{name:'搜索番剧'})
   await q.fill('深空')
   const t=now()
   await q.press('Enter')
   await page.waitForFunction(()=>document.querySelector('main [role=button]'))
   const search=Math.round(now()-t)
   if(kind==='cold')await shot('search')
   const m=now()
   await page.evaluate(()=>{location.hash='/meta/400602'})
   const open=page.locator('main button:visible').filter({hasText:/^(订阅|选择片源|选源与订阅|选源|选源与转存|选源与补齐)$/}).first()
   await open.waitFor()
   await open.evaluate(el=>el.click())
   await page.waitForFunction(()=>document.body.innerText.includes('订阅此版本')||document.body.innerText.includes('仅转此条'))
   const sheet=Math.round(now()-m)
   if(kind==='cold')await shot('sheet')
   rows.push({device,kind,home,search,sheet,requests:sizes.length,bytes:sizes.reduce((n,a)=>n+a[1],0),gzip:sizes.reduce((n,a)=>n+gzipSync(readFileSync(root+'/assets/'+a[0])).length,0)})
   await page.keyboard.press('Escape')
   await page.evaluate(()=>location.hash='/discover')
   await page.locator('main h2').first().waitFor()
  }
  if(!i){
   if(process.argv.includes('--flows')){
    writes=[]
    subscriptions.splice(1)
    await page.evaluate(()=>location.hash='/search?q=深空')
    const card=page.locator('main [data-card="400622"] [role=button]')
    await card.waitFor()
    await card.evaluate(el=>{el.scrollIntoView({block:'center'});el.focus({preventScroll:true})})
    await page.waitForTimeout(120)
    const pos=await page.locator('main').evaluate(el=>el.scrollTop)
    assert(pos>0)
    await card.press('Enter')
    await page.waitForURL('**/#/meta/400622')
    await page.goBack()
    await page.waitForFunction(p=>Math.abs(document.querySelector('main').scrollTop-p)<4,pos)
    assert.equal(await page.locator('main input').inputValue(),'深空')
    assert.equal(await page.evaluate(()=>document.activeElement.closest('[data-card]')?.dataset.card),'400622')
    await page.evaluate(()=>location.hash='/calendar')
    await press(page.locator('#calendar-tab-4'))
    await page.locator('#calendar-tab-4[aria-selected=true]').waitFor()
    const calCard=page.locator('main [data-card] [role=button]').first()
    await calCard.waitFor()
    await calCard.focus()
    await calCard.press('Enter')
    await page.waitForURL('**/#/meta/*')
    await page.goBack()
    await page.locator('#calendar-tab-4[aria-selected=true]').waitFor()
    await page.evaluate(()=>location.hash='/meta/400602')
    await press(page.locator('main button:visible').filter({hasText:'选源与订阅'}).first())
    const dialog=page.locator('dialog[open]')
    const button=(name)=>dialog.getByRole('button',{name,exact:true}).first()
    await press(button('仅转此条'))
    await shot('single')
    assert.equal(writes.length,0)
    await press(button('确认转存'))
    await press(button('返回片源'))
    assert.equal(writes[0].name,'transfer')
    assert(writes[0].body.torrent_url && !writes[0].body.rss_url)
    await press(button('补齐预览'))
    await button('提交 1 条').waitFor()
    await shot('preview')
    assert.equal(await dialog.locator('input[type=checkbox]:checked').count(),1)
    assert.equal(writes.length,1)
    stale=true
    await press(button('提交 1 条'))
    await button('重新预览').waitFor()
    stale=false
    await press(button('重新预览'))
    await press(button('提交 1 条'))
    await press(button('返回片源'))
    assert.deepEqual(writes[2].body.ids,['3'])
    await press(button('订阅此版本'))
    await press(button('确认订阅'))
    await dialog.getByText('订阅已保存',{exact:true}).waitFor()
    await dialog.getByText('模拟失败').first().waitFor()
    await shot('partial')
    assert.deepEqual(writes.map(w=>w.name),['transfer','submit','submit','subscribe'])
    assert.deepEqual(writes.at(-1).body.subtitle_tags,['简日'])
    assert.equal(writes.at(-1).body.subtitle_effect,'')
    await press(button('关闭'))
    if(mobile){
      await press(page.getByRole('button',{name:'更多',exact:true}))
      await shot('more')
      await press(page.getByRole('button',{name:'设置',exact:true}))
    }
   }
   for(const route of ['calendar','rss','tasks','rules','collection','meta/400602','settings','status']){
    await page.evaluate(route=>location.hash='/'+route,route)
    await shot(route.replace('/','-'))
   }
   if(process.argv.includes('--audit')) await runAudit(page,device)
  }
 }catch(e){console.log(device,page.url(),(await page.locator('body').innerText()).slice(0,480));await page.screenshot({path:out+'/failure.png'});throw e}
 finally{await ctx.close()}
}
try{
 for(let i=0;i<runs;i++)for(const d of [['mobile',390,844],['small',375,812],['desktop',1440,900]])await trial(...d,i)
 const summary=[]
 for(const device of ['mobile','small','desktop'])for(const kind of ['cold','warm']){
  const samples=rows.filter(r=>r.device===device&&r.kind===kind)
  summary.push({device,kind,...Object.fromEntries(['home','search','sheet','requests','bytes','gzip'].map(k=>[k,samples.map(r=>r[k]).sort((a,b)=>a-b)[Math.floor(samples.length/2)]]))})
 }
 console.table(summary); console.log(issues.slice(0,6))
 writeFileSync(out+'/metrics.json',JSON.stringify({summary,rows,issues,auditRows,auditButtons},null,2))
 console.log('audit',auditRows.length,'fail',auditRows.filter(x=>!x.ok).length,auditRows.filter(x=>!x.ok).slice(0,8))
 assert.equal(issues.length,0)
}finally{await browser.close();server.close()}
