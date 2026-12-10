import fs from 'node:fs/promises';
import path from 'node:path';
import { chromium } from '@playwright/test';

const ROOT = process.cwd();
const OUT = path.join(ROOT, 'reports/full-function-test/run-20261029-110847');
const INPUT = path.join(OUT, 'current-editor-before.html');
const IMAGE = path.join(OUT, 'product-image-fixture.png');
const BASE = 'http://127.0.0.1:18763/';
const CURRENT = await fs.readFile(INPUT, 'utf8');
const EMPTY = '<!doctype html><html><head><meta charset="utf-8"></head><body></body></html>';
const WIDTHS = [1920, 390, 898];
const group = process.argv[2] || 'all';
const browser = await chromium.launch({headless:true});
const resultsPath = path.join(OUT, 'ui-results.json');
let report = {started:new Date().toISOString(), model:'qwen3.8-max', appBase:BASE, liveUeeshopTested:false, cases:[],not_tested:[{name:'describe-empty-form-full-text',reason:'真实后端/API固定注入示例泵资料，现有UI无法形成空资料表单；按要求未发送提示词、未调用模型。'},{name:'describe-empty-form-sparse-text',reason:'真实后端/API固定注入示例泵资料，现有UI无法形成空资料表单；按要求未发送提示词、未调用模型。'}]};
try { report = JSON.parse(await fs.readFile(resultsPath,'utf8')); } catch {}

async function pageWaitRetry(page,sessionId,jobId){return page.waitForResponse(r=>r.url().includes(`/api/sessions/${sessionId}/jobs/${jobId}/retry`)&&r.request().method()==='POST',{timeout:30000});}
function parseEvents(raw) {
  const out=[];
  for (const part of raw.split(/\r?\n\r?\n/)) {
    for (const line of part.split(/\r?\n/)) if (line.startsWith('data: ')) {
      try { out.push(JSON.parse(line.slice(6))); } catch {}
    }
  }
  return out;
}
async function persist(){ await fs.writeFile(resultsPath, JSON.stringify(report,null,2)); }
async function openCase(name, html=CURRENT, reuseSessionId=null) {
  const context=await browser.newContext({viewport:{width:1415,height:1050},deviceScaleFactor:1});
  const page=await context.newPage();
  await context.addInitScript((value)=>localStorage.setItem('ueeshop-layout-document-v1', JSON.stringify({html:value,version:0,history:[]})), html);
  if(reuseSessionId) await context.route('**/api/sessions', route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({session_id:reuseSessionId})}));
  const sessionResponse=page.waitForResponse(r=>r.url().includes('/api/sessions') && !r.url().includes('/jobs') && r.request().method()==='POST',{timeout:30000});
  await page.goto(BASE);
  const sessionId=(await (await sessionResponse).json()).session_id;
  await page.locator('iframe[title="产品详情可视化编辑器"]').waitFor({timeout:30000});
  await page.getByRole('button',{name:'AI 智能编辑'}).click();
  await fs.writeFile(path.join(OUT,`${name}-before.html`),html,'utf8');
  return {context,page,sessionId,name};
}
async function userTurn(test,text,{image=false, confirm=true, screenshot=true, artifactName=null}={}) {
  const {page,sessionId,name}=test;
  const outputName=artifactName||name;
  if(image) await page.getByLabel('选择本地图片').setInputFiles(IMAGE);
  await page.getByLabel('输入智能编辑要求').fill(text);
  const messageResponse=page.waitForResponse(r=>r.url().includes('/api/sessions/') && r.url().endsWith('/messages') && r.request().method()==='POST',{timeout:300000});
  const start=Date.now();
  await page.getByLabel('发送消息').click();
  const response=await messageResponse;
  const events=parseEvents(await response.text());
  const operation=events.find(e=>e.type==='confirmation')?.operation||null;
  const reply=events.filter(e=>e.type==='message'||e.type==='message_delta').map(e=>e.text||'').join('');
  const row={name:outputName,request:text,session_id:sessionId,recognition_seconds:Number(((Date.now()-start)/1000).toFixed(2)),events,operation,assistant_reply:reply,confirmed:false,execution_seconds:null,job:null,applied:false,html_file:null,screenshots:[],render_metrics:[]};
  if(!operation || !confirm){
    row.applied=false;
    row.transcript=(await page.locator('.chat-body').innerText().catch(()=>''));
    return row;
  }
  const beforeVersion=await page.evaluate(()=>JSON.parse(localStorage.getItem('ueeshop-layout-document-v1')||'{}').version||0);
  const confirmResponse=page.waitForResponse(r=>r.url().includes(`/api/sessions/${sessionId}/confirm`) && r.request().method()==='POST',{timeout:30000});
  const execStart=Date.now();
  row.confirmed=true;
  await page.getByRole('button',{name:'开始生成',exact:true}).click();
  const jobId=(await (await confirmResponse).json()).job_id;
  row.job_id=jobId;
  let job=null; const pollStart=Date.now();
  while(Date.now()-pollStart<600000){const r=await fetch(`${BASE}api/sessions/${sessionId}/jobs/${jobId}`);if(r.ok){const value=await r.json();if(['succeeded','failed','cancelled'].includes(value.status)){job=value;break;}} await new Promise(resolve=>setTimeout(resolve,1000));}
  if(!job) job={status:'wait_timeout',error:'Timed out waiting for terminal job status'};
  row.job=job;
  row.execution_seconds=Number(((Date.now()-execStart)/1000).toFixed(2));
  let saved={}; for(let attempt=0;attempt<50;attempt++){saved=await page.evaluate(()=>JSON.parse(localStorage.getItem('ueeshop-layout-document-v1')||'{}'));if(saved.version>beforeVersion)break;await new Promise(resolve=>setTimeout(resolve,100));}
  row.result_version=saved.version;
  row.applied=saved.version>beforeVersion && (job.status==='succeeded');
  row.notice=await page.locator('.notice').innerText().catch(()=>null);
  row.transcript=(await page.locator('.chat-body').innerText().catch(()=>''));
  if(row.applied && screenshot){
    row.html_file=`${outputName}-after.html`;
    await fs.writeFile(path.join(OUT,row.html_file),saved.html,'utf8');
    await page.getByRole('button',{name:'收起助手'}).click().catch(()=>{});
    for(const width of WIDTHS){
      await page.setViewportSize({width,height:1100});
      await page.locator('iframe[title="产品详情可视化编辑器"]').waitFor();
      const metrics=await page.frameLocator('iframe[title="产品详情可视化编辑器"]').locator('body').evaluate(body=>({
        viewportWidth:document.documentElement.clientWidth,
        bodyScrollWidth:body.scrollWidth,
        bodyClientWidth:body.clientWidth,
        textLength:body.innerText.length,
        imageCount:body.querySelectorAll('img').length,
        brokenImages:[...body.querySelectorAll('img')].filter(i=>!i.complete||i.naturalWidth===0).map(i=>i.getAttribute('src')),
        tableCount:body.querySelectorAll('table').length,
        linkCount:body.querySelectorAll('a[href]').length,
        horizontalOverflow:body.scrollWidth>document.documentElement.clientWidth+2,
        h1Color:body.querySelector('h1')?getComputedStyle(body.querySelector('h1')).color:null,
        bodyBg:getComputedStyle(body).backgroundColor
      })).catch(e=>({error:String(e)}));
      row.render_metrics.push({viewport:width,...metrics});
      const screenshot=`${outputName}-${width}.png`;
      await page.screenshot({path:path.join(OUT,screenshot),fullPage:true,animations:'disabled'});
      row.screenshots.push(screenshot);
    }
    await page.getByRole('button',{name:'AI 智能编辑'}).click().catch(()=>{});
  }
  return row;
}
async function finish(test){await test.context.close();}
async function standalone(name,html,request,{image=false,expectNoConfirmation=false,expectedType=null,screenshot=true,expandProductInfo=false}={}){
  const test=await openCase(name,html);
  try{
    const row=await userTurn(test,request,{image,confirm:!expectNoConfirmation,screenshot});
    row.expected_type=expectedType;
    row.expected_no_confirmation=expectNoConfirmation;
    row.passed=expectNoConfirmation ? !row.operation : !!row.operation && (!expectedType||row.operation.task_type===expectedType) && row.confirmed && row.job?.status==='succeeded' && row.applied;
    report.cases.push(row); await persist(); console.log(JSON.stringify({case:name,status:row.passed?'PASS':row.operation?'RESULT':'NO_CONFIRM',seconds:row.execution_seconds,operation:row.operation?.task_type,error:row.job?.error||null}));
    return row;
  }catch(error){const row={name,request,session_id:test.sessionId,status:'error',error:String(error),passed:false};report.cases.push(row);await persist();console.log(JSON.stringify({case:name,status:'ERROR',error:String(error)}));return row;}
  finally{await finish(test);}
}
async function runGroup(){
  if(group==='multi-continue'){const previous=report.cases.filter(c=>c.name==='multi-round-continuous-precise').at(-1);const sid=previous?.session_id;if(!sid)throw new Error('No prior multi-turn Agent session');const latest=await fs.readFile(path.join(OUT,'multi-round-turn-2-current.html'),'utf8');const test=await openCase('multi-round-continuation',latest,sid);const turns=[];try{const clarification='请扩写唯一包含以下完整原文的段落：“Our industrial stainless steel centrifugal pumps are engineered to deliver reliable performance in demanding fluid handling applications. Manufactured with corrosion-resistant stainless steel components, these pumps provide excellent durability, energy efficiency, and long-term operational stability.”只扩写此段，不改其他段落；仅使用原句已明确的事实，不添加新事实。';const a=await userTurn(test,clarification,{confirm:true,screenshot:false});turns.push(a);if(a.operation&&a.job?.status==='succeeded'&&a.applied){const b=await userTurn(test,'接下来只把 Product Construction 区域内的文字与 Pump Structure and Components 图片改为左右并排，保留前面所有修改。',{confirm:true,screenshot:true});turns.push(b);}const row={name:'multi-round-continuation',session_id:sid,requests:[clarification,'接下来只把 Product Construction 区域内的文字与 Pump Structure and Components 图片改为左右并排，保留前面所有修改。'],turns,passed:turns.length===2&&turns.every(t=>t.operation&&t.job?.status==='succeeded'&&t.applied)};report.cases.push(row);await persist();console.log(JSON.stringify({case:row.name,status:row.passed?'PASS':'FAIL',turns:turns.length,types:turns.map(t=>t.operation?.task_type),statuses:turns.map(t=>t.job?.status)}));}catch(e){const row={name:'multi-round-continuation',session_id:sid,turns,error:String(e),passed:false};report.cases.push(row);await persist();console.log(JSON.stringify({case:row.name,status:'ERROR',error:String(e)}));}finally{await finish(test);}}
  if(group==='expansion-retry'){const test=await openCase('describe-expand-overview-retry',CURRENT);try{const first=await userTurn(test,'请扩写 Product Overview 下第一段，补充技术规格表明确列出的 SS304 / SS316L 材料信息；只复述资料，不推断材质对应的部件，其他内容不改。',{confirm:true,screenshot:false});let retry=null;if(first.job?.status==='failed'){const response=pageWaitRetry(test.page,test.sessionId,first.job.id);await test.page.getByRole('button',{name:'重新生成',exact:true}).click();const retryResponse=await response;const retryJobId=(await retryResponse.json()).job_id;await test.page.getByRole('button',{name:'开始生成',exact:true}).click();const opStart=Date.now();const retryPollStart=Date.now();while(Date.now()-retryPollStart<600000){const r=await fetch(`${BASE}api/sessions/${test.sessionId}/jobs/${retryJobId}`);const j=r.ok?await r.json():null;if(j&&['succeeded','failed','cancelled'].includes(j.status)){retry=j;break;}await new Promise(resolve=>setTimeout(resolve,1000));}retry=retry||{status:'wait_timeout'};const row={name:'describe-expand-overview-retry',session_id:test.sessionId,request:first.request,first_job:first.job,first_operation:first.operation,retry_job:retry,retry_seconds:Number(((Date.now()-opStart)/1000).toFixed(2)),first_applied:first.applied,final_version:await test.page.evaluate(()=>JSON.parse(localStorage.getItem('ueeshop-layout-document-v1')||'{}').version||0),passed:first.job.status==='failed'&&retry.status==='failed'&&first.applied===false};report.cases.push(row);await persist();console.log(JSON.stringify({case:row.name,status:row.passed?'RESULT':'FAIL',retry:retry.status,version:row.final_version}));}else{const row={name:'describe-expand-overview-retry',session_id:test.sessionId,request:first.request,first_job:first.job,first_applied:first.applied,passed:false};report.cases.push(row);await persist();console.log(JSON.stringify({case:row.name,status:'NOT_RETRYABLE'}));}}catch(e){report.cases.push({name:'describe-expand-overview-retry',session_id:test.sessionId,error:String(e),passed:false});await persist();console.log(JSON.stringify({case:'describe-expand-overview-retry',status:'ERROR',error:String(e)}));}finally{await finish(test);}}
  if(group==='image-retest'){await standalone('describe-image-plus-text-explicit',EMPTY,'请根据当前产品资料生成完整英文 B2B 产品详情 HTML，并把刚上传的产品图片作为页面中的产品图片展示。图片只用于描述可直接观察到的外观；产品名称、型号、材质、性能和参数仅以产品资料为准，不从图片推断。此任务是生成新描述并使用该图片，不是替换现有图片。',{image:true,expectedType:'describe'});}
  if(group==='generation'||group==='all'){
    await standalone('describe-form-product-info',EMPTY,'请根据当前产品资料为 Industrial Centrifugal Pump 生成英文 B2B 产品详情描述，重点整合已提供的型号、流量、扬程、电机功率、电压和材质，并输出完整 HTML。',{expectedType:'describe'});
    await standalone('describe-image-plus-text',EMPTY,'请结合当前产品资料和我上传的产品图片，生成英文 B2B 产品详情描述。图片仅供理解可直接观察到的外观，不要据图推断材质、性能、型号或参数；参数以产品资料为准。',{image:true,expectedType:'describe'});
  }
  if(group==='intent'||group==='all'){
    await standalone('intent-normal-question',CURRENT,'当前示例产品资料里的产品型号是什么？',{expectNoConfirmation:true});
    await standalone('intent-ambiguous-request',CURRENT,'优化一下',{expectNoConfirmation:true});
    await standalone('intent-insufficient-product-info',EMPTY,'请为我们新款工业光纤激光切割机生成英文 B2B 产品详情页。',{expectNoConfirmation:true});
    const test=await openCase('intent-clarification-follow-up',CURRENT);
    try{
      const first=await userTurn(test,'我想修改一下。',{confirm:false,screenshot:false});
      const second=await userTurn(test,'把产品主标题文字改为红色，其他内容和样式不动。',{confirm:true,screenshot:true});
      const row={name:'intent-clarification-follow-up',request:['我想修改一下。','把产品主标题文字改为红色，其他内容和样式不动。'],session_id:test.sessionId,turns:[first,second],operation:second.operation,job:second.job,applied:second.applied,html_file:second.html_file,screenshots:second.screenshots,render_metrics:second.render_metrics,passed:!first.operation&&!!second.operation&&second.operation.task_type==='modify'&&second.job?.status==='succeeded'&&second.applied};report.cases.push(row);await persist();console.log(JSON.stringify({case:row.name,status:row.passed?'PASS':'FAIL',operation:row.operation?.task_type,error:row.job?.error||null}));
    }catch(e){report.cases.push({name:'intent-clarification-follow-up',session_id:test.sessionId,error:String(e),passed:false});await persist();console.log(JSON.stringify({case:'intent-clarification-follow-up',status:'ERROR',error:String(e)}));}
    finally{await finish(test);}
  }
  if(group==='relayout'||group==='all'){
    await standalone('relayout-full-redesign',CURRENT,'请重新设计整页排版，根据现有内容重组主视觉、内容分区与阅读顺序；严格保留所有现有文字、图片、链接、表格数据和参数对应关系。',{expectedType:'relayout'});
    await standalone('relayout-specified-visual-style',CURRENT,'请把整页重新排版为克制的工业技术型录风格，层级清晰、整体协调，依据现有素材自由设计；不得新增、删改任何文字、图片、链接和表格数据。',{expectedType:'relayout'});
    await standalone('relayout-preserve-composition',CURRENT,'请保留当前构图、模块顺序和图文位置，仅优化字体层级、配色与视觉重点。不能改变各模块的位置关系，不得改写或删减任何现有内容。',{expectedType:'relayout'});
  }
  if(group==='local'||group==='all'){
    await standalone('modify-main-title-color',CURRENT,'把产品主标题文字改为蓝色，其他内容和样式保持不变。',{expectedType:'modify'});
    await standalone('modify-construction-layout',CURRENT,'只调整“Product Construction”标题所属的内容区域，把该区域文字与 Pump Structure and Components 图片改为左右并排；不要移动或改动其他模块、内容或样式。',{expectedType:'modify'});
    await standalone('describe-expand-overview',CURRENT,'请扩写“Product Overview”下第一段，补充资料表已有的材料标记 SS304 / SS316L；只复述表格明确列出的材料，不推断某个部件对应材质或写成可选配置，其他段落不改。',{expectedType:'describe'});
    await standalone('describe-expand-and-local-layout',CURRENT,'请扩写“Product Construction”下的介绍段落，补充现有资料明确提到的机械密封信息，不推断额外性能；同时只把该区域的文字与 Pump Structure and Components 图片调整为左右并排，其他模块不动。',{expectedType:'describe'});
  }
  if(group==='multi'||group==='multi-retest'||group==='multi-precise'||group==='all'){
    const multiName=group==='multi-retest'?'multi-round-continuous-explicit':group==='multi-precise'?'multi-round-continuous-precise':'multi-round-continuous';
    const test=await openCase(multiName,CURRENT);
    const turns=[]; let failure=null;
    try{
      const requests=(group==='multi-retest'||group==='multi-precise')?[
        '请把首屏从标题与产品图片左右并排改为纵向布局：标题、副标题在上，产品图片在下方；其他模块按现有内容重新组织。完整保留现有文案、图片、链接和表格数据。',
        '把产品主标题文字改成蓝色，其他现有内容不变。',
        group==='multi-precise'?'请扩写 Product Overview 下这段内容：“Our industrial stainless steel centrifugal pumps are engineered to deliver reliable performance in demanding fluid handling applications. Manufactured with corrosion-resistant stainless steel components, these pumps provide excellent durability, energy efficiency, and long-term operational stability.”只把这些现有事实展开得更具体易读，不添加原文和资料未明确的新事实，其他段落不动。':'扩写 Product Overview 下第一段，只围绕该段现有文字提到的可靠性能、耐腐蚀组件、耐久性、能效和长期运行稳定性组织表达，不增加任何新事实。',
        '将 Product Construction 区域的文字与 Pump Structure and Components 图片改为左右并排；只改这个区域，保留前三轮的排版、蓝色标题和扩写内容。'
      ]:[
        '整体重新排版这份产品详情，保留所有文案、图片、链接和表格数据，并重新设计主视觉和各内容分区。',
        '把产品主标题文字改成蓝色，其他现有内容不变。',
        '请扩写 Product Overview 中涉及不锈钢材质的段落，只补充技术表已列出的 SS304 / SS316L，不把材质归属于未明确的部件。',
        '将 Product Construction 区域的文字与 Pump Structure and Components 图片改为左右并排；只改这个区域，保留前三轮的排版、蓝色标题和扩写内容。'
      ];
      for(let i=0;i<requests.length;i++){
        const row=await userTurn(test,requests[i],{confirm:true,screenshot:i===0||i===3,artifactName:'multi-round-turn-'+(i+1)}); turns.push(row);
        if(!row.operation||row.job?.status!=='succeeded'||!row.applied){failure=`turn ${i+1} not applied`;break;}
      }
      const row={name:multiName,session_id:test.sessionId,requests,turns,passed:turns.length===4&&turns.every(t=>t.operation&&t.job?.status==='succeeded'&&t.applied)};
      report.cases.push(row); await persist(); console.log(JSON.stringify({case:row.name,status:row.passed?'PASS':'FAIL',turns:turns.length,failure,types:turns.map(t=>t.operation?.task_type)}));
    }catch(e){report.cases.push({name:multiName,session_id:test.sessionId,turns,error:String(e),passed:false});await persist();console.log(JSON.stringify({case:multiName,status:'ERROR',error:String(e)}));}
    finally{await finish(test);}
  }
}
await runGroup();
report.finished=new Date().toISOString(); await persist();
await browser.close();


