import { chromium } from 'playwright';
import { readFile, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
const dir = fileURLToPath(new URL('./', import.meta.url));
const names = ['pump-relayout', 'packaging-relayout', 'packaging-expansion-plus-layout'];
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage();
await page.goto('http://127.0.0.1:18761/');
const report = [];
for (const name of names) {
  const source = await readFile(`${dir}${name}-source.html`, 'utf8');
  const result = await readFile(`${dir}${name}-generated.html`, 'utf8');
  const comparison = await page.evaluate(({ source, result }) => {
    const block = new Set(['address','article','aside','blockquote','dd','div','dl','dt','fieldset','figcaption','footer','form','h1','h2','h3','h4','h5','h6','header','hr','li','main','ol','p','pre','section','table','ul']);
    function text(html) {
      const body = new DOMParser().parseFromString(html, 'text/html').body;
      const parts=[];
      const visit=node=>{
        if(node.nodeType===3){parts.push(node.nodeValue||'');return;}
        if(node.nodeType!==1)return;
        const tag=node.tagName.toLowerCase();
        if(['script','style','template','noscript'].includes(tag))return;
        if(tag==='br'||tag==='hr'){parts.push('\n');return;}
        const isBlock=block.has(tag); if(isBlock&&parts.length)parts.push('\n');
        for(const child of node.childNodes)visit(child);
        if(isBlock)parts.push('\n');
      };
      visit(body);
      return parts.join('').replace(/[\t\f\v ]*\n[\t\f\v ]*/g,'\n').replace(/\n{2,}/g,'\n').trim();
    }
    const a=text(source).replace(/\s+/g,' ').trim(), b=text(result).replace(/\s+/g,' ').trim();
    const tokens=s=>(s.normalize('NFC').match(/\S+/gu)||[]).sort();
    const aa=tokens(a), bb=tokens(b);
    const missing=aa.filter((w,i)=>w!==bb[i]);
    const doc=s=>new DOMParser().parseFromString(s,'text/html').body;
    const sig=d=>({images:[...d.querySelectorAll('img')].map(x=>[x.getAttribute('src')||'',x.getAttribute('alt')||'']),links:[...d.querySelectorAll('a')].map(x=>[x.getAttribute('href')||'',x.textContent.trim()]),tables:[...d.querySelectorAll('table')].map(t=>[...t.querySelectorAll('tr')].map(r=>[...r.children].filter(c=>c.matches('th,td')).map(c=>c.textContent.trim()))) });
    const x=sig(doc(source)), y=sig(doc(result));
    return {sourceText:a,resultText:b,tokenArraysEqual:JSON.stringify(aa)===JSON.stringify(bb),firstTokenMismatches:missing.slice(0,12),imagesEqual:JSON.stringify(x.images)===JSON.stringify(y.images),linksEqual:JSON.stringify(x.links)===JSON.stringify(y.links),tablesEqual:JSON.stringify(x.tables)===JSON.stringify(y.tables)};
  }, { source, result });
  report.push({ name, ...comparison });
}
await writeFile(`${dir}rich-text-signatures.json`, JSON.stringify(report, null, 2));
console.log(JSON.stringify(report.map(({name,tokenArraysEqual,firstTokenMismatches,imagesEqual,linksEqual,tablesEqual})=>({name,tokenArraysEqual,firstTokenMismatches,imagesEqual,linksEqual,tablesEqual})),null,2));
await browser.close();
