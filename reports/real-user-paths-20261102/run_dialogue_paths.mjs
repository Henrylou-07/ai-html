import { chromium } from 'playwright';
import { readFile, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
const dir=fileURLToPath(new URL('./',import.meta.url));
const records=[];
const browser=await chromium.launch({headless:true});
const pump=await readFile(`${dir}pump-relayout-source.html`,'utf8');
async function setDocument(page,html){
 await page.getByRole('button',{name:'HTML 源码',exact:true}).click();
 await page.getByLabel('HTML 源码编辑器').fill(html);
 await page.getByRole('button',{name:'可视化编辑',exact:true}).click();
}
async function startPage(html=''){
 const page=await browser.newPage({viewport:{width:1920,height:1100}});
 await page.goto('http://127.0.0.1:18761/');
 if(html!==null) await setDocument(page,html);
 await page.getByRole('button',{name:'AI 智能编辑',exact:true}).click();
 return page;
}
async function send(page,request,id){
 const began=Date.now();
 await page.getByLabel('输入智能编辑要求').fill(request);
 await page.getByRole('button',{name:'发送消息'}).click();
 const button=page.getByRole('button',{name:'开始生成',exact:true});
 await button.waitFor({state:'visible',timeout:60_000}).catch(()=>{});
 const assistant=await page.locator('.chat-message.assistant').allInnerTexts();
 const out={id,request,elapsed_ms:Date.now()-began,confirmation:await button.isVisible().catch(()=>false),assistant:assistant.slice(-2)};
 records.push(out); await writeFile(`${dir}dialogue-results.json`,JSON.stringify(records,null,2));
 return out;
}
async function confirmAndWait(page,id,sourceName=''){
 await page.getByRole('button',{name:'开始生成',exact:true}).click();
 await page.locator('.generation-card').last().getByText(/已应用到编辑器|生成成功|生成失败|未应用|HTML 校验失败/).waitFor({state:'visible',timeout:240_000}).catch(()=>{});
 const status=await page.locator('.generation-card').last().innerText().catch(()=>'(no job card)');
 const notice=await page.locator('.editor-footer').innerText().catch(()=>'' );
 const html=await (async()=>{await page.getByRole('button',{name:'HTML 源码',exact:true}).click();return page.getByLabel('HTML 源码编辑器').inputValue();})();
 if(sourceName) await writeFile(`${dir}${sourceName}-current.html`,html);
 return {status,notice,html_chars:html.length};
}
try {
 // Ordinary factual question: must answer from the current page without proposing a generation.
 {
  const page=await startPage(pump); const r=await send(page,'当前参数表里的最大流量是多少？只回答资料中写明的数值。','ordinary-factual-question');
  await page.screenshot({path:`${dir}ordinary-factual-question.png`,fullPage:true}); await page.close();
 }
 // Incomplete source: clarify first, then continue after the user supplies a different product's facts.
 {
  const page=await startPage('');
  const first=await send(page,'请为我的新产品写一篇完整详细的英文产品详情。','insufficient-info-first-turn');
  let second=null, completion=null;
  if(!first.confirmation){
   second=await send(page,'产品名称：RTD-T100 Industrial Temperature Sensor；型号：RTD-T100；感温元件：Pt100；精度等级：Class A；探头材质：316L stainless steel；探头长度：100 mm；直径：6 mm；测温范围：-50 to 250 °C；过程连接：1/2 inch NPT；线缆：2 m shielded cable；3-wire。请按这些信息生成，不使用示例泵资料。','clarification-followup');
   if(second.confirmation) completion=await confirmAndWait(page,'clarified-description','clarified-description');
  }
  await page.screenshot({path:`${dir}clarification-path.png`,fullPage:true});
  records.push({id:'clarification-path',first,second,completion}); await page.close();
 }
 // Actual file upload path with explicit product facts; the synthetic image is a schematic asset only.
 {
  const image=await browser.newPage({viewport:{width:400,height:400}});
  const svg='<svg xmlns="http://www.w3.org/2000/svg" width="500" height="500" viewBox="0 0 500 500"><rect width="500" height="500" fill="#edf1f2"/><rect x="185" y="45" width="130" height="145" rx="22" fill="#24394a"/><rect x="215" y="75" width="70" height="28" rx="6" fill="#7ec7bd"/><circle cx="250" cy="145" r="12" fill="#f6a94a"/><path d="M250 190v215" stroke="#aab4bb" stroke-width="28"/><path d="M238 405h24v43h-24z" fill="#73808a"/><text x="250" y="480" text-anchor="middle" font-family="Arial" font-size="18" fill="#24394a">RTD-T100</text></svg>';
  await image.setContent(svg); const imageBytes=await image.locator('svg').screenshot(); await writeFile(`${dir}rtd-t100-upload-test.png`,imageBytes); await image.close();
  const page=await startPage('');
  await page.getByLabel('选择本地图片').setInputFiles({name:'rtd-t100-product.png',mimeType:'image/png',buffer:imageBytes});
  const upload=await send(page,'这是一款 RTD-T100 工业温度传感器。请根据文字资料和我上传的图片生成英文 B2B 产品详情。型号 RTD-T100，Pt100，Class A，316L 不锈钢探头，长度 100 mm，直径 6 mm，测温范围 -50 至 250 °C，1/2 inch NPT，2 m 屏蔽线，3-wire。图片只作为产品视觉素材，不根据图像补充未提供的性能或认证。','uploaded-image-description');
  let completion=null; if(upload.confirmation) completion=await confirmAndWait(page,'uploaded-image-result','uploaded-image-description');
  const html=await page.getByLabel('HTML 源码编辑器').inputValue().catch(()=> '');
  await writeFile(`${dir}uploaded-image-result.html`,html);
  await page.screenshot({path:`${dir}uploaded-image-path.png`,fullPage:true});
  records.push({id:'uploaded-image-path',upload,completion}); await page.close();
 }
 // Continuous multi-turn editing in one session: style, table style, grounded copy addition, then layout.
 {
  const page=await startPage(pump); const turns=[];
  const requests=[
   '把产品主标题文字颜色改成深蓝色，其他内容保持不变。',
   '把技术参数表的表头改成深蓝背景、白色文字，表格数据保持不变。',
   '在 Product Overview 末尾增加一句：“For quotation requests, please confirm model CP-750 and power supply 220 V / 50 Hz.” 只新增这句，不改其他文案。',
   '把 Technical Data 和 Procurement Information 两个现有区域调整为左右并列，其他内容、顺序和数据关系保持原样。',
  ];
  for(let i=0;i<requests.length;i++){
   const outcome=await send(page,requests[i],`multi-turn-${i+1}`);
   let applied=null; if(outcome.confirmation) applied=await confirmAndWait(page,`multi-turn-${i+1}`,`multi-turn-${i+1}`);
   turns.push({outcome,applied});
   if(!outcome.confirmation||!applied?.status.includes('已应用到编辑器')) break;
  }
  await page.screenshot({path:`${dir}multi-turn-path.png`,fullPage:true});
  records.push({id:'multi-turn-path',turns}); await page.close();
 }
} finally {
 await writeFile(`${dir}dialogue-results.json`,JSON.stringify(records,null,2));
 await browser.close();
}
