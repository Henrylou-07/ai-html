import { chromium } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { resolve, sep } from 'node:path';
let input = '';
for await (const chunk of process.stdin) input += chunk;
const { source, candidate, width, scopeSelector = '', uploadDir = '' } = JSON.parse(input);
const browser = await chromium.launch({headless:true});
try {
  const context = await browser.newContext({viewport:{width,height:1000}, javaScriptEnabled:false});
  await context.route('**/*', async route => {
    const pathname = new URL(route.request().url()).pathname;
    const localAssets = new Set(['/product-pump.svg', '/industrial-controller.svg']);
    if (route.request().url().startsWith('http://layout.local/') && localAssets.has(pathname)) {
      await route.fulfill({contentType:'image/svg+xml',body:await readFile(new URL(`../public/${pathname.slice(1)}`, import.meta.url))});
    } else if (route.request().url().startsWith('http://layout.local/uploads/')) {
      const filename = pathname.slice('/uploads/'.length);
      if (!/^[a-f0-9]{32}\.(?:png|jpg|webp)$/.test(filename) || !uploadDir) {
        await route.abort();
        return;
      }
      const root = resolve(uploadDir), file = resolve(root, filename);
      if (!file.startsWith(root + sep)) {
        await route.abort();
        return;
      }
      try {
        const body = await readFile(file);
        const contentType = filename.endsWith('.png') ? 'image/png' : filename.endsWith('.jpg') ? 'image/jpeg' : 'image/webp';
        await route.fulfill({contentType, body});
      } catch {
        await route.abort();
      }
    } else await route.abort();
  });
  async function measure(html, selector = '') {
    const page = await context.newPage();
    // Disable all active content and network in untrusted generated HTML.
    await page.setContent(html.replace(/<head\b[^>]*>/i, '$&<base href="http://layout.local/">'), {waitUntil:'load',timeout:10000});
    const result = await page.evaluate(({selector}) => {
      const seen = new Map();
      const anchors = [...document.querySelectorAll('h1,h2,img,table')].map(el => {
        // IDs are implementation details and can be introduced by a valid
        // redesign. Match content-bearing anchors by their stable content so
        // adding an id does not make the same heading appear to be missing.
        const identity = el.tagName === 'IMG'
          ? (el.getAttribute('src') || el.getAttribute('alt') || el.id || '')
          : (el.textContent || '').replace(/\s+/g,'').slice(0,160) || el.id || '';
        const base = el.tagName + ':' + identity;
        const count = seen.get(base) || 0;seen.set(base,count+1);
        const r = el.getBoundingClientRect();
        return {key:base+':'+count,x:r.x,y:r.y,w:r.width,h:r.height};
      }).filter(r=>r.w>0 && r.h>0);
      const groups = {
        layout:['display','flexDirection','gridTemplateColumns','listStyleType'],
        surface:['backgroundColor','backgroundImage','color','borderTopWidth','borderTopColor','borderLeftWidth','borderLeftColor','borderRadius'],
        typography:['fontFamily','fontSize','fontWeight','lineHeight','letterSpacing'],
      };
      function region(node, items) {
        if (!node) return null;
        const root = node.matches('#features,#specifications') ? node : node.closest('section') || node.parentElement;
        const nodes = [...new Set([root,root?.querySelector('h2'),node,...node.querySelectorAll(items)])].filter(Boolean).slice(0,9);
        const result = {};
        for (const [group, props] of Object.entries(groups)) {
          result[group] = nodes.map(n=>{const s=getComputedStyle(n);return props.map(p=>s[p]);});
        }
        return result;
      }
      const regions = {features:region(document.querySelector('#features') || document.querySelector('ul,ol'),'ul,ol,li,p'),specifications:region(document.querySelector('table'),'th,td')};
      const scope = selector ? document.querySelector(selector) : null;
      let scopedLayout = null;
      if (selector) {
        if (!scope) {
          scopedLayout = {found:false, anchors:[], layoutNodes:[]};
        } else {
          const rootRect = scope.getBoundingClientRect();
          const normalizedText = el => (el.tagName === 'IMG'
            ? (el.getAttribute('src') || el.getAttribute('alt') || '')
            : el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120);
          const anchorSeen = new Map();
          const layoutSeen = new Map();
          const relativeBox = el => {
            const r = el.getBoundingClientRect();
            return {x:Math.round(r.left-rootRect.left),y:Math.round(r.top-rootRect.top),w:Math.round(r.width),h:Math.round(r.height)};
          };
          const anchorNodes = [scope, ...scope.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,dt,dd,table,th,td,img,ul,ol,blockquote,figure,summary')]
            .filter(el => {const r=el.getBoundingClientRect();return r.width>0&&r.height>0;}).slice(0,400);
          const scopedAnchors = anchorNodes.map(el => {
            const base = `${el.tagName}:${normalizedText(el) || el.id || ''}`;
            const count = anchorSeen.get(base) || 0; anchorSeen.set(base,count+1);
            return {key:`${base}:${count}`, ...relativeBox(el)};
          });
          const layoutProps = ['display','flexDirection','flexWrap','gridTemplateColumns','gridTemplateRows','columnCount','justifyContent','alignItems','alignContent','gap','rowGap','columnGap','order','position'];
          const layoutNodes = [scope, ...scope.querySelectorAll('*')].slice(0,500).map(el => {
            const text = normalizedText(el);
            const base = `${el.tagName}:${text || el.id || (el.getAttribute('class') || '').trim().split(/\s+/).slice(0,2).join('.')}`;
            const count = layoutSeen.get(base) || 0; layoutSeen.set(base,count+1);
            const style = getComputedStyle(el), props = {};
            for (const prop of layoutProps) props[prop] = style[prop];
            return {key:`${base}:${count}`, props, ...relativeBox(el)};
          });
          scopedLayout = {found:true, anchors:scopedAnchors, layoutNodes:layoutNodes.filter(node=>node.w>0&&node.h>0)};
        }
      }
      const brokenWords = new Set(), brokenWordDetails = new Map(), hiddenText = new Set(), clippedText = new Map();
      const nodeLabel = el => {
        const tag = el.tagName.toLowerCase();
        if (el.id) return `${tag}#${el.id}`;
        const classes = typeof el.className === 'string'
          ? el.className.trim().split(/\s+/).filter(Boolean).slice(0,2).map(name=>`.${name}`).join('')
          : '';
        return `${tag}${classes}`;
      };
      const nodePath = el => {
        const parts=[];
        for(let node=el;node&&node!==document.body&&parts.length<5;node=node.parentElement) parts.push(nodeLabel(node));
        return parts.reverse().join(' > ');
      };
      const canRevealThroughScroll = (parent, clippingAncestor, axis, rects) => {
        const property = axis === 'x' ? 'overflowX' : 'overflowY';
        const scrollSize = axis === 'x' ? 'scrollWidth' : 'scrollHeight';
        const clientSize = axis === 'x' ? 'clientWidth' : 'clientHeight';
        const start = axis === 'x' ? 'left' : 'top';
        const end = axis === 'x' ? 'right' : 'bottom';
        for (let inner = parent; inner && inner !== clippingAncestor; inner = inner.parentElement) {
          const style = getComputedStyle(inner);
          if (!['auto','scroll','overlay'].includes(style[property])) continue;
          const range = Math.max(0, inner[scrollSize] - inner[clientSize]);
          if (range < 2) continue;
          const box = inner.getBoundingClientRect();
          if (rects.some(rect => {
            const beyondEnd = rect[end] - box[end];
            const beyondStart = box[start] - rect[start];
            return (beyondEnd > 2 && range + 2 >= beyondEnd)
              || (beyondStart > 2 && range + 2 >= beyondStart);
          })) return true;
        }
        return false;
      };
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let textNode;
      while ((textNode = walker.nextNode())) {
        const text = textNode.textContent;
        if (!text.trim()) continue;
        const parent = textNode.parentElement;
        if (!parent) continue;
        const range = document.createRange();
        range.selectNodeContents(textNode);
        const rects = [...range.getClientRects()].filter(r=>r.width && r.height);
        let hidden = !rects.length;
        for (let node = parent; node; node = node.parentElement) {
          const css = getComputedStyle(node), box = node.getBoundingClientRect();
          if (css.display==='none' || css.visibility==='hidden' || Number(css.opacity)===0 || parseFloat(css.fontSize)<1) hidden = true;
          const clipX=['hidden','clip'].includes(css.overflowX)
            && rects.some(r=>r.left<box.left-2 || r.right>box.right+2)
            && !canRevealThroughScroll(parent, node, 'x', rects);
          const clipY=['hidden','clip'].includes(css.overflowY)
            && rects.some(r=>r.top<box.top-2 || r.bottom>box.bottom+2)
            && !canRevealThroughScroll(parent, node, 'y', rects);
          if (clipX || clipY) {
            const key=`${nodePath(parent)}|${text.trim().slice(0,60)}`;
            if(!clippedText.has(key)) {
              const textBounds=rects.map(r=>({left:Math.round(r.left),right:Math.round(r.right),top:Math.round(r.top),bottom:Math.round(r.bottom)}));
              clippedText.set(key,{
                text:text.trim().slice(0,60),node:nodePath(parent),clippingAncestor:nodeLabel(node),
                overflow:`x:${css.overflowX}, y:${css.overflowY}`,
                container:{left:Math.round(box.left),right:Math.round(box.right),top:Math.round(box.top),bottom:Math.round(box.bottom),width:Math.round(box.width),height:Math.round(box.height)},
                textBounds,
              });
            }
          }
        }
        if (hidden) { hiddenText.add(text.trim().slice(0,60)); continue; }
        // URLs and explicitly hyphenated words may legitimately wrap. Check
        // ordinary Latin words using their actual rendered line fragments.
        if (text.includes('://') || getComputedStyle(parent).hyphens==='auto') continue;
        for (const match of text.matchAll(/[A-Za-z]{4,}/g)) {
          range.setStart(textNode,match.index); range.setEnd(textNode,match.index+match[0].length);
          const wordRects = [...range.getClientRects()].filter(r=>r.width && r.height);
          const lines = new Set(wordRects.map(r=>Math.round(r.top)));
          if (lines.size>1) {
            const word = match[0];
            brokenWords.add(word);
            if (!brokenWordDetails.has(word)) {
              const style = getComputedStyle(parent), box = parent.getBoundingClientRect();
              const ancestors = [];
              for (let node=parent,depth=0;node&&node!==document.body&&depth<4;node=node.parentElement,depth++) {
                const rect=node.getBoundingClientRect(), css=getComputedStyle(node);
                ancestors.push(`${nodeLabel(node)} ${Math.round(rect.width)}px/${css.display} pad:${css.padding}`);
              }
              brokenWordDetails.set(word, {
                word, node:nodePath(parent), width:Math.round(box.width),
                style:{fontSize:style.fontSize,letterSpacing:style.letterSpacing,
                  wordBreak:style.wordBreak,overflowWrap:style.overflowWrap},
                ancestors,
              });
            }
          }
        }
      }
      const contentBlocks = [...document.querySelectorAll('h1,h2,h3,p,img,ul,ol,table')]
        .map(el=>({tag:el.tagName,rect:el.getBoundingClientRect()}))
        .filter(item=>item.rect.width>0 && item.rect.height>0)
        .sort((a,b)=>a.rect.top-b.rect.top);
      const largeGaps=[];
      for(let i=1;i<contentBlocks.length;i++) {
        const gap=contentBlocks[i].rect.top-contentBlocks[i-1].rect.bottom;
        if(gap>innerWidth*0.25) largeGaps.push({after:contentBlocks[i-1].tag,before:contentBlocks[i].tag,pixels:Math.round(gap)});
      }
      const unevenLists=[];
      for(const list of document.querySelectorAll('ul,ol')) {
        const items=[...list.children].filter(child=>child.tagName==='LI').map(li=>li.getBoundingClientRect()).filter(rect=>rect.width>0&&rect.height>0);
        const columns=[...new Set(items.map(rect=>Math.round(rect.left/8)*8))];
        const rows=new Map();
        for(const rect of items){const y=Math.round(rect.top/8)*8;rows.set(y,(rows.get(y)||0)+1);}
        const lastRowCount=rows.size?[...rows.values()].at(-1):0;
        if(columns.length>1&&items.length>columns.length&&lastRowCount<columns.length) unevenLists.push({items:items.length,columns:columns.length,lastRowItems:lastRowCount});
      }
      const distortedImages=[...document.images].filter(img=>img.complete&&img.naturalWidth&&img.naturalHeight)
        .filter(img=>getComputedStyle(img).objectFit==='fill'&&Math.abs((img.getBoundingClientRect().width/img.getBoundingClientRect().height)/(img.naturalWidth/img.naturalHeight)-1)>0.05)
        .map(img=>img.getAttribute('alt')||img.getAttribute('src')||'image');
      const narrowTables=[...document.querySelectorAll('table')].map(table=>({width:Math.round(table.getBoundingClientRect().width),ratio:table.getBoundingClientRect().width/innerWidth})).filter(item=>item.ratio<0.68);
      const feature=document.querySelector('#features'), mainImage=document.querySelector('#product-image img, img');
      const featureRect=feature?.getBoundingClientRect(), imageRect=mainImage?.getBoundingClientRect();
      const orphanedNarrowSections=featureRect&&imageRect&&featureRect.width<innerWidth*0.68&&featureRect.top>imageRect.bottom+innerWidth*0.1
        ? [{id:feature.id||feature.tagName,width:Math.round(featureRect.width),viewport:innerWidth}]:[];
      const cssGeometry=el=>{const s=getComputedStyle(el),r=el.getBoundingClientRect();return {node:nodeLabel(el),left:Math.round(r.left),right:Math.round(r.right),width:Math.round(r.width),display:s.display,boxSizing:s.boxSizing,padding:`${s.paddingLeft} ${s.paddingRight}`,gap:s.gap,minWidth:s.minWidth,flexBasis:s.flexBasis,gridColumns:s.gridTemplateColumns,tableLayout:s.tableLayout,whiteSpace:s.whiteSpace}};
      const ancestorGeometry=el=>{const items=[];for(let p=el.parentElement,i=0;p&&p!==document.body&&i<4;i++,p=p.parentElement)items.push(cssGeometry(p));return items};
      const outside=[...document.body.querySelectorAll('*')].filter(el=>{const r=el.getBoundingClientRect();return r.right>innerWidth+2||r.left<-2;});
      const overflowingElements=outside.filter(el=>!outside.includes(el.parentElement)).map(el=>({
        ...cssGeometry(el),ancestors:ancestorGeometry(el)
      })).sort((a,b)=>b.right-a.right).slice(0,5);
      return {anchors,regions,scopedLayout,brokenWords:[...brokenWords],brokenWordDetails:[...brokenWordDetails.values()],hiddenText:[...hiddenText],clippedText:[...clippedText.values()],largeGaps,unevenLists,distortedImages,narrowTables,orphanedNarrowSections,overflow:document.documentElement.scrollWidth > innerWidth+2,scrollWidth:document.documentElement.scrollWidth,overflowingElements,width:innerWidth};
    }, {selector});
    await page.close();return result;
  }
  const before = await measure(source, scopeSelector), after = await measure(candidate, scopeSelector);
  function relation(a,b) {
    const overlapY = Math.min(a.y+a.h,b.y+b.h)-Math.max(a.y,b.y);
    if (overlapY>Math.min(a.h,b.h)*0.25 && a.x+a.w<=b.x+3) return 'left';
    if (overlapY>Math.min(a.h,b.h)*0.25 && b.x+b.w<=a.x+3) return 'right';
    return a.y < b.y ? 'above' : 'below';
  }
  const matched = before.anchors.map(a=>[a,after.anchors.find(b=>b.key===a.key)]).filter(pair=>pair[1]);
  const changes=[];
  for(let i=0;i<matched.length;i++) for(let j=i+1;j<matched.length;j++) {
    const previous=relation(matched[i][0],matched[j][0]);
    const next=relation(matched[i][1],matched[j][1]);
    if(previous!==next) changes.push({a:matched[i][0].key,b:matched[j][0].key,previous,next});
  }
const horizontalGeometryChanges=matched.filter(([a,b])=>
  Math.abs(a.x-b.x)>Math.max(24,width*0.05)||Math.abs(a.w-b.w)>Math.max(24,width*0.05)
).map(([a,b])=>({key:a.key,dx:Math.round(b.x-a.x),dw:Math.round(b.w-a.w)}));
const beforeKeys=new Set(before.anchors.map(anchor=>anchor.key));
const addedVisualAnchors=after.anchors.filter(anchor=>anchor.key.startsWith('IMG:')&&!beforeKeys.has(anchor.key)).map(anchor=>anchor.key);
const title = after.anchors.find(anchor=>anchor.key.startsWith('H1:'));
const mainImage = after.anchors.find(anchor=>anchor.key.startsWith('IMG:'));
const heroRelation = title&&mainImage ? relation(title,mainImage) : null;
const narrowStackedHero = Boolean(title&&mainImage&&heroRelation!=='left'&&heroRelation!=='right'&&title.w<width*0.68&&mainImage.w<width*0.68);
  const errors=[], warnings=[];
  const regionalChanges = {};
  for (const name of ['features','specifications']) {
    const a = before.regions[name], b = after.regions[name];
    if (!a) continue;
    regionalChanges[name] = b ? Object.keys(a).filter(k=>JSON.stringify(a[k])!==JSON.stringify(b[k])) : [];
  }
const regionalLayoutChanges = Object.entries(regionalChanges)
  .filter(([, changedGroups]) => changedGroups.includes('layout'))
  .map(([name]) => name);
const meaningfulCompositionChange = changes.length > 0 || regionalLayoutChanges.length > 0
  || horizontalGeometryChanges.length >= 2 || addedVisualAnchors.length > 0;
let scopedMeaningfulCompositionChange = false;
let scopedLayoutChanges = [];
let scopedRelationshipChanges = [];
if (scopeSelector && before.scopedLayout?.found && after.scopedLayout?.found) {
  const beforeNodes = new Map(before.scopedLayout.layoutNodes.map(node=>[node.key,node]));
  const afterNodes = new Map(after.scopedLayout.layoutNodes.map(node=>[node.key,node]));
  const layoutKeys = ['display','flexDirection','flexWrap','gridTemplateColumns','gridTemplateRows','columnCount','justifyContent','alignItems','alignContent','gap','rowGap','columnGap','order','position'];
  for (const [key,a] of beforeNodes) {
    const b=afterNodes.get(key); if(!b) continue;
    const changed=layoutKeys.filter(prop=>a.props[prop]!==b.props[prop]);
    const boxChanged=Math.abs(a.x-b.x)>8||Math.abs(a.y-b.y)>8||Math.abs(a.w-b.w)>12||Math.abs(a.h-b.h)>12;
    if(changed.length||boxChanged) scopedLayoutChanges.push({key,properties:changed,boxChanged});
  }
  const beforeAnchors = new Map(before.scopedLayout.anchors.map(anchor=>[anchor.key,anchor]));
  const afterAnchors = new Map(after.scopedLayout.anchors.map(anchor=>[anchor.key,anchor]));
  const scopedMatched=[...beforeAnchors].map(([key,a])=>[a,afterAnchors.get(key)]).filter(([,b])=>b);
  for(let i=0;i<scopedMatched.length;i++) for(let j=i+1;j<scopedMatched.length;j++) {
    const [a1,b1]=scopedMatched[i], [a2,b2]=scopedMatched[j];
    const previous=relation(a1,a2), next=relation(b1,b2);
    if(previous!==next) scopedRelationshipChanges.push({a:a1.key,b:a2.key,previous,next});
  }
  scopedMeaningfulCompositionChange=scopedLayoutChanges.length>0||scopedRelationshipChanges.length>0;
}
if(after.overflow) {
  const overflowDetails=after.overflowingElements.length
    ? after.overflowingElements.map(el=>`${el.node} left=${el.left}px/right=${el.right}px/width=${el.width}px，CSS=${JSON.stringify({display:el.display,boxSizing:el.boxSizing,padding:el.padding,gap:el.gap,minWidth:el.minWidth,flexBasis:el.flexBasis,gridColumns:el.gridColumns,tableLayout:el.tableLayout,whiteSpace:el.whiteSpace})}；祖先=${el.ancestors.map(a=>`${a.node}(width:${a.width}px,left:${a.left}px,display:${a.display},box-sizing:${a.boxSizing},padding:${a.padding},gap:${a.gap},min-width:${a.minWidth},flex-basis:${a.flexBasis},grid-columns:${a.gridColumns})`).join(' → ')}`).join('；')
    : '未定位到元素边界，可能是伪元素或固有最小内容宽度造成';
  errors.push(`实际 ${width}px 宽度下页面宽 ${after.scrollWidth}px，出现横向溢出。首个越界区域及祖先的实测布局：${overflowDetails}。根据实测祖先尺寸和布局属性修复具体溢出根因；保持内容完整，不要隐藏、裁切或仅凭标签类型套用固定修复。`);
}
if(after.brokenWords.length) {
  const details=(after.brokenWordDetails||[]).slice(0,3).map(item=>
    `${item.word} 位于 ${item.node}（实测宽度 ${item.width}px，字号 ${item.style.fontSize}，字间距 ${item.style.letterSpacing}，word-break:${item.style.wordBreak}，overflow-wrap:${item.style.overflowWrap}；祖先 ${item.ancestors.join(' → ')}）`
  ).join('；');
  errors.push(`英文单词被异常拆行：${after.brokenWords.slice(0,8).join('、')}。${details ? `浏览器实测位置：${details}。` : ''}请调整该元素及祖先容器的可用宽度、字号、字间距或表格布局；优先让单词在空格处换行，不能用强制断词掩盖空间不足。`);
}
  if(after.hiddenText.length) errors.push(`存在隐藏的原文：${after.hiddenText.slice(0,3).join('；')}。请完整展示内容。`);
  if(after.clippedText.length) errors.push(`检测到文字被容器裁切：${after.clippedText.slice(0,3).map(item=>`“${item.text}”位于 ${item.node}，被 ${item.clippingAncestor} 裁切（${item.overflow}；容器 ${item.container.width}×${item.container.height}px；文字边界 ${item.textBounds.map(r=>`${r.left}–${r.right}`).join(',')}px）`).join('；')}。请修复对应容器；宽表格可放入可横向滚动的容器，不能隐藏或删除文字。`);
if(after.largeGaps.length) warnings.push(`内容区块之间留有较大的空白：${after.largeGaps.slice(0,2).map(g=>`${g.after} 与 ${g.before} 相隔 ${g.pixels}px`).join('；')}。`);
if(after.unevenLists.length) warnings.push('卖点列表末行项目孤立，可检查列数是否适合内容。');
if(after.distortedImages.length) errors.push(`图片比例发生变形：${after.distortedImages.slice(0,3).join('、')}。请保留原图比例。`);
if(after.narrowTables.length) warnings.push('参数表占容器宽度较小，可检查参数是否易于阅读。');
if(after.orphanedNarrowSections.length) warnings.push('卖点区位于主图下方且较窄，可检查区域比例。');
if(narrowStackedHero) warnings.push('标题与主图上下堆叠且较窄，可检查主视觉比例。');
if(!meaningfulCompositionChange) warnings.push('整体构图与原页面相同，可检查是否满足重新排版的要求。');
process.stdout.write(JSON.stringify({valid:!errors.length,errors,warnings,width,matched:matched.length,changes,horizontalGeometryChanges,addedVisualAnchors,regionalLayoutChanges,meaningfulCompositionChange,scopedMeaningfulCompositionChange,scopedLayoutChanges,scopedRelationshipChanges,heroRelation,narrowStackedHero,regionalChanges,before,after}));
} finally {await browser.close();}
