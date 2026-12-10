import { chromium } from 'playwright';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
const scenarioMode=process.argv[2]||'all';
const confirmationTimeoutMs=Number(process.env.AI_TEST_CONFIRM_TIMEOUT_MS||120000);
const out=process.argv[3]?`${resolve(process.argv[3])}/`:fileURLToPath(new URL('./',import.meta.url));
await mkdir(out,{recursive:true});
const source=await readFile(fileURLToPath(new URL('./source.html',import.meta.url)),'utf8');
const browser=await chromium.launch({headless:true});
const records=[];
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function setSource(page,html=source){
 await page.getByRole('button',{name:'HTML 源码',exact:true}).click();
 await page.getByLabel('HTML 源码编辑器').fill(html);
 await page.getByRole('button',{name:'可视化编辑',exact:true}).click();
}
async function openPage(){
 const page=await browser.newPage({viewport:{width:1920,height:1100}});
 let sessionId='';
 page.on('response',async res=>{
  if(res.url().endsWith('/api/sessions')&&res.request().method()==='POST'&&res.ok()){
   try{sessionId=(await res.json()).session_id}catch{}
  }
 });
 await page.goto('http://127.0.0.1:18761/');
 await setSource(page);
 await page.getByRole('button',{name:'AI 智能编辑',exact:true}).click();
 return {page,getSessionId:()=>sessionId};
}
async function readEditor(page){
 await page.getByRole('button',{name:'HTML 源码',exact:true}).click();
 return await page.getByLabel('HTML 源码编辑器').inputValue();
}
async function renderCandidate(html,id){
 if(!html)return null;
 const page=await browser.newPage({viewport:{width:1920,height:1100}});
 const metrics=[];
 for(const width of [1920,390]){
  await page.setViewportSize({width,height:1100}); await page.setContent(html,{waitUntil:'domcontentloaded'});
  await page.waitForTimeout(250);
  metrics.push(await page.evaluate(()=>({viewport:innerWidth,bodyWidth:document.body.clientWidth,scrollWidth:document.body.scrollWidth,
   images:[...document.images].map(i=>({src:i.getAttribute('src'),complete:i.complete,naturalWidth:i.naturalWidth})),
   tables:[...document.querySelectorAll('table')].map(t=>({width:Math.round(t.getBoundingClientRect().width),parentWidth:Math.round(t.parentElement.getBoundingClientRect().width),overflow:getComputedStyle(t.parentElement).overflowX}))})));
  await page.screenshot({path:`${out}${id}-${width}.png`,fullPage:true});
 }
 await page.close(); return metrics;
}
async function oneTurn(page,getSessionId,request,id){
 const rec={id,request,calls:{messages:0,confirms:0},started_at:new Date().toISOString()}; let jobId='';
 page.on('request',r=>{if(r.method()==='POST'&&r.url().includes('/messages'))rec.calls.messages++;if(r.method()==='POST'&&r.url().endsWith('/confirm'))rec.calls.confirms++});
 page.on('response',async r=>{if(r.url().endsWith('/confirm')&&r.ok()){try{jobId=(await r.json()).job_id}catch{}}});
 const started=Date.now(); await page.getByLabel('输入智能编辑要求').fill(request); await page.getByRole('button',{name:'发送消息'}).click();
 const confirm=page.getByRole('button',{name:'开始生成',exact:true}); await confirm.waitFor({state:'visible',timeout:confirmationTimeoutMs}).catch(()=>{});
 rec.confirmation=await confirm.isVisible().catch(()=>false);
 rec.plan=await page.locator('.chat-message.assistant').last().innerText().catch(()=> '');
 rec.before_confirm=(await page.locator('body').innerText()).slice(-1800);
 if(!rec.confirmation){rec.status='no_confirmation';rec.elapsed_ms=Date.now()-started;await page.screenshot({path:`${out}${id}-no-confirm.png`,fullPage:true});return rec;}
 await confirm.click();
 const sid=getSessionId(); rec.session_id=sid; rec.job_id=jobId;
 let job=null;
 for(let n=0;n<180;n++){
  if(!jobId){await sleep(500);continue;}
  try{const response=await fetch(`http://127.0.0.1:18762/api/sessions/${sid}/jobs/${jobId}`);if(response.ok)job=await response.json();}catch{}
  if(job&&job.status!=='running')break;
  await sleep(2000);
 }
 rec.job=job?{status:job.status,error:job.error,result_chars:job.result_html?.length||0,snapshot_version:job.snapshot?.version}:null;
 await page.waitForTimeout(3000);
 rec.ui=(await page.locator('body').innerText()).slice(-2200);
 rec.editor_html=await readEditor(page); rec.editor_html_chars=rec.editor_html.length;
 rec.applied=rec.editor_html!==source;
 rec.status=job?.status==='failed'?'job_failed':job?.status==='succeeded'?(rec.applied?'applied':'generated_not_applied'):'job_timeout_or_missing';
 rec.elapsed_ms=Date.now()-started;
 if(job?.result_html){await writeFile(`${out}${id}-candidate.html`,job.result_html);rec.render=await renderCandidate(job.result_html,id);}
 await writeFile(`${out}${id}-editor.html`,rec.editor_html); await page.screenshot({path:`${out}${id}-ui.png`,fullPage:true});
 return rec;
}
const scenarios=[
 ['01-full-relayout','请将这份工业泵详情整体重新排版为专业的 B2B 产品目录页面。请根据现有章节、卖点和规格表设计内容层级与图文构图，保留所有原文、图片、表格单元格和链接，不新增产品信息。'],
 ['02-preserve-composition-restyle','保持当前 Industrial Stainless Steel Centrifugal Pump 页面整体构图、模块顺序和图文位置，只优化整体配色、字体层级、规格表表头及信息重点。不要改写或删除任何文案、参数、图片、链接。'],
 ['03-title-style','把产品主标题文字颜色改成深蓝色，其他内容及样式保持不变。'],
 ['04-table-header-style','把 Technical Specifications 表格的表头改为深蓝背景、白色文字，表格数据和其他区域保持不变。'],
 ['05-local-cta-layout','只调整 Request a Quote 区域：标题和说明放在左侧，Contact Sales 按钮放在右侧，形成清晰的左右并列布局。其余模块、文字、表格和链接保持不变。'],
 ['06-copy-expansion-and-layout','请在“Request a Quote”模块的说明中扩写一段采购提示，内容只依据本文已经写明的询价信息；同时将该模块改为左侧说明、右侧采购要点的并列布局。可使用文中现有的 required flow rate、total head、liquid type、operating temperature、power supply、connection standard 和 estimated order quantity 信息，不增加新事实。其他文案、表格数据和链接原样保留。']
];
try{
 const selectedScenarios=scenarioMode==='failed-only'?scenarios.slice(1):scenarioMode==='combo-only'?[scenarios[5]]:scenarios;
 for(const [id,request] of selectedScenarios){
  console.log(`START ${id}`);const {page,getSessionId}=await openPage();const rec=await oneTurn(page,getSessionId,request,id);records.push(rec);await writeFile(`${out}results.json`,JSON.stringify(records,null,2));console.log(`DONE ${id}: ${rec.status} ${rec.elapsed_ms}ms`);await page.close();
 }
 if(scenarioMode!=='combo-only'){
 const {page,getSessionId}=await openPage();const turns=[];
 for(const [i,request] of [
  '把产品主标题文字改为深蓝色，只改标题。',
  '把规格表表头设为深蓝背景、白色文字，其他内容保持不变。',
  '将 Request a Quote 区域的说明与按钮改为左右并列，其他模块和文案保持不变。'
 ].entries()){
  const id=`07-multi-turn-${i+1}`;const rec=await oneTurn(page,getSessionId,request,id);turns.push(rec);records.push(rec);await writeFile(`${out}results.json`,JSON.stringify(records,null,2));console.log(`DONE ${id}: ${rec.status} ${rec.elapsed_ms}ms`);if(rec.status!=='applied')break;
 }
 const html=await readEditor(page);await writeFile(`${out}07-multi-turn-final.html`,html);await page.screenshot({path:`${out}07-multi-turn-final-ui.png`,fullPage:true});records.push({id:'07-multi-turn-sequence',turns,final_html_chars:html.length});await writeFile(`${out}results.json`,JSON.stringify(records,null,2));await page.close();
 }
}finally{await browser.close();}
