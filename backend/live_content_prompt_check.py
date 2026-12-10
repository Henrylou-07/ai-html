"""Real-Qwen evaluation of one-call new product descriptions."""
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from time import perf_counter

from .config import ROOT, Settings, make_model
from .fact_check import QwenFactChecker
from .generator import QwenGenerator
from .layout_check import LayoutValidationError, check_layout
from .service import DemoService, GenerateArgs, RunContext
from .validation import parse


CASES = [
    {
        'name': 'pump_features',
        'requirements': 'Write an English B2B product description. Emphasize the supplied construction and features, then present exact specifications.',
        'product_info': {
            'name': 'Industrial Centrifugal Pump', 'category': 'Industrial centrifugal pump',
            'model': 'CP-750', 'material': '304 stainless steel', 'flow_rate': '120 L/min',
            'maximum_head': '28 m', 'motor_power': '750 W', 'voltage': '220 V / 50 Hz',
            'features': ['High-efficiency motor', 'Precision-balanced impeller', 'Mechanical seal'],
        },
    },
    {
        'name': 'pump_specs_first',
        'requirements': 'Write a short English B2B product detail for quick specification comparison. Put the specifications first and keep narrative brief.',
        'product_info': {
            'name': 'Industrial Centrifugal Pump', 'category': 'Industrial centrifugal pump',
            'model': 'CP-750', 'material': '304 stainless steel', 'flow_rate': '120 L/min',
            'maximum_head': '28 m', 'motor_power': '750 W', 'voltage': '220 V / 50 Hz',
            'features': ['High-efficiency motor', 'Precision-balanced impeller', 'Mechanical seal'],
        },
    },
    {
        'name': 'sensor_sparse',
        'requirements': 'Write a concise English B2B description for this sensor.',
        'product_info': {
            'name': 'Photoelectric Sensor PX-12', 'category': 'Diffuse-reflective photoelectric sensor',
            'model': 'PX-12', 'sensing_distance': '10–300 mm', 'supply': '12–24 V DC',
            'output': 'PNP normally open',
        },
    },
    {
        'name': 'film_dimensions',
        'requirements': 'Write an English B2B product detail emphasizing construction and dimensions.',
        'product_info': {
            'name': 'Laminated Packaging Film LF-08', 'category': 'Laminated packaging film',
            'model': 'LF-08', 'structure': 'PET/PE', 'thickness': '80 µm',
            'width': '500 mm', 'roll_length': '500 m', 'print': '2 colors',
        },
    },
    {
        'name': 'sensor_overrides_demo',
        'requirements': 'Write an English product detail for Photoelectric Sensor PX-12. It is a diffuse-reflective sensor with 10–300 mm sensing distance, 12–24 V DC supply and PNP normally open output.',
        'product_info': {
            'name': 'Industrial Centrifugal Pump', 'category': 'Industrial centrifugal pump',
            'model': 'CP-750', 'material': '304 stainless steel', 'flow_rate': '120 L/min',
        },
    },
]


class TimedModel:
    def __init__(self, inner, calls):
        self.inner, self.calls = inner, calls

    async def ainvoke(self, messages, **kwargs):
        start = perf_counter()
        response = await self.inner.ainvoke(messages, **kwargs)
        fact_check = '事实审查员' in messages[0].content
        call = {'seconds': round(perf_counter() - start, 2),
                'stage': 'fact_check' if fact_check else 'description'}
        if fact_check:
            call['feedback'] = response.content
        self.calls.append(call)
        return response


async def main():
    settings = Settings()
    if not settings.api_key:
        raise RuntimeError('DASHSCOPE_API_KEY is not configured')
    folder = ROOT / 'reports' / ('content-prompt-' + datetime.now().strftime('%Y%m%d-%H%M%S'))
    folder.mkdir(parents=True, exist_ok=True)
    source = '<!DOCTYPE html><html><head><meta charset="utf-8"></head><body></body></html>'
    records = []
    selected = set(sys.argv[1:])
    for case in CASES:
        if selected and case['name'] not in selected:
            continue
        calls, events = [], []
        model = TimedModel(make_model(settings, max_tokens=6000), calls)
        checker = TimedModel(make_model(settings, max_tokens=1200), calls)
        real_generator = QwenGenerator(model)
        attempts = []

        async def capture_generator(current, args, repair):
            try:
                candidate = await real_generator(current, args, repair)
            except LayoutValidationError as exc:
                attempts.append({'errors': exc.errors})
                (folder / f"{case['name']}-attempt-{len(attempts)}.html").write_text(exc.candidate, encoding='utf-8')
                raise
            attempts.append({'errors': []})
            (folder / f"{case['name']}-attempt-{len(attempts)}.html").write_text(candidate, encoding='utf-8')
            return candidate

        service = DemoService(generator=capture_generator, fact_checker=QwenFactChecker(checker))
        ctx = RunContext(source=source, emit=events.append, viewport_width=1920,
                         responsive_widths=[390, 640],
                         product_info=case['product_info'], user_context=[case['requirements']])
        args = GenerateArgs(task_type='describe', requirements=case['requirements']).model_dump()
        started = perf_counter()
        await service.execute(ctx, args)
        record = {'case': case['name'], 'real_qwen': True, 'model': settings.model,
                  'total_seconds': round(perf_counter() - started, 2), 'calls': calls,
                  'valid': bool(ctx.candidate), 'error': ctx.failure, 'validation': ctx.report,
                  'trace': ctx.trace, 'attempts': attempts}
        if ctx.candidate:
            html = ctx.candidate
            (folder / (case['name'] + '.html')).write_text(html, encoding='utf-8')
            doc = parse(html)
            layouts = {}
            for width in [1920, 390, 640]:
                layouts[str(width)] = await check_layout(source, html, width)
            record.update({'headings': [node.get_text(' ', strip=True) for node in doc.body.select('h1,h2,h3')],
                           'paragraphs': len(doc.body.select('p')), 'list_items': len(doc.body.select('li')),
                           'tables': len(doc.body.select('table')), 'sections': len(doc.body.select('section')),
                           'images': len(doc.body.select('img')), 'visible_chars': len(doc.body.get_text(' ', strip=True)),
                           'render_by_width': {width: {key: layout['after'].get(key) for key in
                               ('overflow', 'brokenWords', 'hiddenText', 'clippedText', 'distortedImages', 'scrollWidth', 'heroRelation')}
                               for width, layout in layouts.items()}})
        records.append(record)
        (folder / 'results.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
        print(case['name'], 'PASS' if record['valid'] else 'FAIL', record['total_seconds'], flush=True)
    print(folder)


if __name__ == '__main__':
    asyncio.run(main())
