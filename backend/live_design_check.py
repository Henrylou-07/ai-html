import asyncio,json,time
from pathlib import Path
from backend.service import DemoService
from backend.layout_check import check_layout

async def main(output='reports/live-design-redesign'):
    out=Path(output);out.mkdir(exist_ok=True)
    source=Path('reports/live-visual-layout/after-2.html').read_text(encoding='utf-8')
    (out/'before.html').write_text(source,encoding='utf-8')
    from backend.config import Settings, make_model
    from backend.generator import QwenGenerator
    from backend.layout_check import LayoutValidationError
    model = make_model(Settings())
    class RecordingModel:
        count = 0
        async def ainvoke(self, messages, **kwargs):
            response = await model.ainvoke(messages, **kwargs)
            payload = json.loads(messages[1].content)
            if 'design_plan' not in payload:
                self.count += 1
                (out / f'design-{self.count}.json').write_text(response.content, encoding='utf-8')
            return response
    real = QwenGenerator(RecordingModel())
    attempts = []
    async def capture(source, args, repair):
        attempts.append({'repair_errors': repair.get('previous_errors', [])})
        try:
            result = await real(source, args, repair)
        except LayoutValidationError as exc:
            (out / f'attempt-{len(attempts)}.html').write_text(exc.candidate, encoding='utf-8')
            raise
        (out / f'attempt-{len(attempts)}.html').write_text(result, encoding='utf-8')
        return result
    svc=DemoService(generator=capture);sid=svc.create_session();rows=[];version=0
    for request in ['重新排版，杂志风一些','重新排版']:
        start=time.monotonic()
        es=[e async for e in svc.message(sid,request,source,version,595)]
        op=next((e['operation'] for e in es if e['type']=='confirmation'),None)
        row={'request':request,'width':595,'confirmation':bool(op)};rows.append(row)
        if op:
            es=[e async for e in svc.confirm(sid,op['id'],source,version)]
            applied=next((e for e in es if e['type']=='applied'),None)
            row.update(applied=bool(applied),errors=[e['text'] for e in es if e['type']=='error'],seconds=round(time.monotonic()-start,2))
            if applied:
                row['layout']=await check_layout(source,applied['html'],595)
                row['validation']=applied['validation']
                source=applied['html'];version=applied['version']
                (out/f'after-{version}.html').write_text(source,encoding='utf-8')
        (out/'results.json').write_text(json.dumps({'real_qwen':True,'model':svc.settings.model,'cases':rows,'attempts':attempts},ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({k:v for k,v in row.items() if k!='layout'},ensure_ascii=True),flush=True)
        if not row.get('applied'):break
    assert len(rows)==2 and all(r.get('applied') and r['layout']['valid'] for r in rows)
if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', default='reports/live-design-redesign')
    asyncio.run(main(parser.parse_args().output))
