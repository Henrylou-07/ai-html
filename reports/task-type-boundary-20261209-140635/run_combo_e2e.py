import json, time, sqlite3, re
from pathlib import Path
import httpx
from bs4 import BeautifulSoup

root = Path.cwd()
report_dir = max((p for p in (root/'reports').glob('task-type-boundary-*') if p.is_dir()), key=lambda p: p.stat().st_mtime)
results_path = report_dir/'results.json'
results = json.loads(results_path.read_text(encoding='utf-8'))
results['cases'] = [x for x in results.get('cases', []) if x.get('name') != 'copy_modify_relayout']
source = (root/'src'/'sample.html').read_text(encoding='utf-8')
request = ('扩写 Product Overview 标题下第一段，让采购方更容易理解产品价值；'
           '把 Product Highlights 标题改为橙色；完成后重新排版整页，改善信息层级。'
           '其他文字、参数表数据、图片和链接保持不变。')
base = 'http://127.0.0.1:18762'
case = {'name':'copy_modify_relayout','actual_input':request,'source_file':'copy_modify_relayout-source.html',
        'model':None,'passed':False}
(report_dir/'copy_modify_relayout-source.html').write_text(source,encoding='utf-8')
start = time.monotonic()
with httpx.Client(base_url=base,timeout=360) as client:
    health = client.get('/api/health').json(); case['model']=health.get('model')
    sid = client.post('/api/sessions').json()['session_id']; case['session_id']=sid
    response = client.post(f'/api/sessions/{sid}/messages',json={'message':request,'html':source,'version':0,'viewport_width':1920,'responsive_widths':[390]})
    response.raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    case['recognition_seconds']=round(time.monotonic()-start,2)
    (report_dir/'copy_modify_relayout-events.json').write_text(json.dumps(events,ensure_ascii=False,indent=2),encoding='utf-8')
    operation = next((e.get('operation') for e in events if e.get('type')=='confirmation'),None)
    case['events_before_confirm']=[{'type':e.get('type'),'phase':e.get('phase'),'text':e.get('text'),
                                    'operation':e.get('operation')} for e in events]
    if not operation:
        case['error']=next((e.get('text') for e in events if e.get('type') in ('error','message')), '没有生成确认操作')
        case['elapsed_seconds']=round(time.monotonic()-start,2)
    else:
        case['operation']=operation
        scope_ok = operation.get('task_type')=='describe' and operation.get('content_scope')=='target'
        selector=operation.get('target_selector') or ''
        try: target_count=len(BeautifulSoup(source,'html.parser').select(selector)) if selector else 0
        except Exception: target_count=0
        operation_ok = scope_ok and target_count==1 and operation.get('relayout_after') is True and operation.get('layout_change_required') is True and bool(operation.get('style_rules'))
        case['proposal_contract_ok']=operation_ok
        case['target_selector_matches_once']=target_count==1
        if not operation_ok:
            case['error']='确认操作类型/范围/组合参数与用户要求不一致'
            case['elapsed_seconds']=round(time.monotonic()-start,2)
        else:
            confirm=client.post(f'/api/sessions/{sid}/confirm',json={'operation_id':operation['id'],'html':source,'version':0})
            confirm.raise_for_status(); job_id=confirm.json()['job_id']; case['job_id']=job_id
            deadline=time.monotonic()+480
            while time.monotonic()<deadline:
                job=client.get(f'/api/sessions/{sid}/jobs/{job_id}').json()
                if job.get('status')!='running': break
                time.sleep(1)
            case['job_status']=job.get('status'); case['job_error']=job.get('error')
            case['execution_seconds']=round(time.monotonic()-start-case['recognition_seconds'],2)
            if job.get('status')=='succeeded' and job.get('result_html'):
                candidate=job['result_html']; (report_dir/'copy_modify_relayout-result.html').write_text(candidate,encoding='utf-8')
                old=BeautifulSoup(source,'html.parser'); new=BeautifulSoup(candidate,'html.parser')
                texts=lambda soup:[re.sub(r'\s+',' ',x.get_text(' ',strip=True)) for x in soup.select('table tr')]
                links=lambda soup:[x.get('href') for x in soup.select('a[href]')]
                images=lambda soup:[x.get('src') for x in soup.select('img[src]')]
                changed_target=False
                try:
                    old_heading=next(x for x in old.select('h1,h2,h3,h4,h5,h6') if x.get_text(' ',strip=True)=='Product Overview')
                    new_heading=next(x for x in new.select('h1,h2,h3,h4,h5,h6') if x.get_text(' ',strip=True)=='Product Overview')
                    before=old_heading.find_next('p'); after=new_heading.find_next('p')
                    changed_target=bool(before and after and before.get_text(' ',strip=True)!=after.get_text(' ',strip=True))
                except Exception: pass
                style_results=[]
                for rule in operation.get('style_rules') or []:
                    sel=rule.get('selector','')
                    try:
                        old_target=old.select_one(sel)
                        text=old_target.get_text(' ',strip=True) if old_target else ''
                        node=next((x for x in new.find_all(old_target.name) if text and x.get_text(' ',strip=True)==text),None) if old_target else None
                    except Exception: node=None
                    style=(node.get('style') or '') if node else ''
                    desired=rule.get('style_changes') or {}
                    declarations={part.split(':',1)[0].strip().lower():part.split(':',1)[1].strip().lower() for part in style.split(';') if ':' in part}
                    styles_applied=all(declarations.get(k.lower(),'').replace(' ','')==str(v).strip().lower().replace(' ','') for k,v in desired.items())
                    style_results.append({'selector':sel,'requested':desired,'result_style':style,
                                          'target_text':text,'all_style_changes_applied':styles_applied})
                applied=client.get(f'/api/sessions/{sid}').json()
                case['protected_content']={'table_rows_unchanged':texts(old)==texts(new),'links_unchanged':links(old)==links(new),'images_unchanged':images(old)==images(new),'table_rows_before_after':[len(texts(old)),len(texts(new))]}
                case['target_text_changed']=changed_target
                case['style_results']=style_results
                case['applied_html_matches_job']=bool(job['result_html']==candidate)
                db=sqlite3.connect(root/'.runtime'/'smart-edit.sqlite'); row=db.execute('select data from sessions where id=?',(sid,)).fetchone(); db.close()
                state=json.loads(row[0]) if row else {}; agent=state.get('agent',{})
                case['actual_tool_trace']=agent.get('trace',[]); case['completed_task_types']=[x.get('task_type') for x in agent.get('completed',[])]
                case['applied_html_matches_session']=agent.get('html')==candidate
                (report_dir/'copy_modify_relayout-operation.json').write_text(json.dumps(operation,ensure_ascii=False,indent=2),encoding='utf-8')
                case['passed']=bool(case['proposal_contract_ok'] and all(case['protected_content'].values()) and changed_target and all(x['all_style_changes_applied'] for x in style_results) and case['applied_html_matches_session'] and job.get('status')=='succeeded')
            case['elapsed_seconds']=round(time.monotonic()-start,2)
results.setdefault('cases',[]).append(case)
results_path.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({k:v for k,v in case.items() if k not in ('events_before_confirm','operation')},ensure_ascii=False,indent=2))
