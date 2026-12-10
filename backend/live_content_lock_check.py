"""Real Qwen regression: consecutive protected relayouts and a local edit."""
import asyncio,json,time
from pathlib import Path
from backend.service import DemoService
from backend.generator import QwenGenerator
from backend.config import Settings,make_model

async def main():
    output=Path('reports/live-content-lock');output.mkdir(exist_ok=True)
    settings=Settings(); real=QwenGenerator(make_model(settings)); attempts=[]
    async def capture(source,args,repair):
        candidate=await real(source,args,repair)
        attempts.append({'task':args['task_type'],'repair_errors':repair.get('previous_errors',[])})
        (output/f'candidate-{len(attempts)}.html').write_text(candidate,encoding='utf-8')
        return candidate
    svc=DemoService(generator=capture,settings=settings);sid=svc.create_session()
    html=Path('src/sample.html').read_text(encoding='utf-8');version=0;rows=[]
    for request in ['重新排版','重新排版','标题改成蓝色']:
        start=time.monotonic()
        events=[e async for e in svc.message(sid,request,html,version)]
        op=next((e['operation'] for e in events if e['type']=='confirmation'),None)
        row={'request':request,'confirmation':bool(op)};rows.append(row)
        if op:
            events=[e async for e in svc.confirm(sid,op['id'],html,version)]
            applied=next((e for e in events if e['type']=='applied'),None)
            row.update(applied=bool(applied),errors=[e['text'] for e in events if e['type']=='error'],seconds=round(time.monotonic()-start,2))
            if applied:
                html=applied['html'];version=applied['version'];row['validation']=applied['validation'];row['trace']=applied['tool_trace']
                (output/f'version-{version}.html').write_text(html,encoding='utf-8')
        (output/'results.json').write_text(json.dumps({'real_qwen':True,'model':settings.model,'cases':rows,'attempts':attempts},ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(row,ensure_ascii=True),flush=True)
        if not row.get('applied'): break
    assert len(rows)==3 and all(r.get('applied') for r in rows)
if __name__=='__main__': asyncio.run(main())
