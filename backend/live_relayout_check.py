"""Real Qwen relayout regression; records artifacts for visual review."""
import asyncio
import json
from time import perf_counter
from .config import ROOT
from .service import DemoService
from .config import Settings, make_model
from .generator import QwenGenerator
from .validation import parse, validate_document

async def main():
    output = ROOT / 'reports/live-relayout-fix'
    output.mkdir(exist_ok=True)
    source = (ROOT / 'src/sample.html').read_text(encoding='utf-8')
    (output / 'before.html').write_text(source, encoding='utf-8')
    settings = Settings()
    real_generator = QwenGenerator(make_model(settings))
    attempts = []
    async def capture(source, args, repair):
        result = await real_generator(source, args, repair)
        attempts.append({'repair_errors': repair.get('previous_errors', [])})
        (output / f'attempt-{len(attempts)}.html').write_text(result, encoding='utf-8')
        return result
    svc = DemoService(generator=capture, settings=settings)
    sid = svc.create_session()
    start = perf_counter()
    first = [e async for e in svc.message(sid, '重新排版', source, 0)]
    op = next((e['operation'] for e in first if e['type'] == 'confirmation'), None)
    assert op and op['task_type'] == 'relayout', first
    assert not svc.sessions[sid].trace
    events = [e async for e in svc.confirm(sid, op['id'], source, 0)]
    applied = next((e for e in events if e['type'] == 'applied'), None)
    report = {'real_qwen': True, 'model': svc.settings.model, 'seconds': round(perf_counter()-start, 2), 'operation': op, 'status': 'failed', 'attempts': attempts}
    if applied:
        candidate = applied['html']
        (output / 'after.html').write_text(candidate, encoding='utf-8')
        old, new = parse(source), parse(candidate)
        def ancestors(doc, selector):
            return [(p.name, p.get('id', ''), p.get('style', '')) for p in doc.select_one(selector).parents if p.name not in ['[document]', 'html']]
        report.update(status='passed', validation=validate_document(source, candidate, 'relayout'), tool_trace=applied['tool_trace'],
                      title_ancestors_changed=ancestors(old, '#product-title') != ancestors(new, '#product-title'),
                      image_ancestors_changed=ancestors(old, '#product-image') != ancestors(new, '#product-image'))
        assert report['validation']['valid']
        assert report['title_ancestors_changed'] and report['image_ancestors_changed']
    else:
        report['errors'] = [e for e in events if e['type'] == 'error']
    (output / 'results.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
    assert applied, 'Real Qwen did not apply a valid relayout'

if __name__ == '__main__':
    asyncio.run(main())
