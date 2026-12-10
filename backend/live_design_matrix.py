"""Real-Qwen layout comparison across B2B product categories.

Runs through the normal intent, confirmation, generation and validation flow.
No mock model is used. Artifacts and measurements are written under reports/.
"""
import asyncio
import json
import sys
from pathlib import Path
from time import perf_counter
from datetime import datetime

from .config import ROOT, Settings, make_model
from .service import DemoService
from .generator import QwenGenerator
from .layout_check import check_layout, LayoutValidationError
from .validation import validate_document, validate_description


def controller_source(pump):
    replacements = {
        'Industrial Centrifugal Pump': 'Industrial Servo Drive Controller',
        'Industrial Stainless Steel Centrifugal Pump': 'Industrial Servo Drive Controller',
        'Designed for reliable fluid transfer in demanding industrial environments, this stainless steel centrifugal pump combines stable performance, corrosion resistance, and straightforward maintenance. It is suitable for manufacturers, system integrators, distributors, and engineering contractors looking for a dependable solution for continuous-duty applications.': 'The SDC-450 coordinates multi-axis motion with fast response and stable torque control. Its compact cabinet supports integration into automated production systems requiring synchronized positioning.',
        'Corrosion-resistant stainless steel wetted components': 'High-speed fieldbus supports synchronized multi-axis control',
        'Stable flow performance for continuous operation': 'Encoder feedback maintains positioning accuracy under load',
        'Compact structure for easier installation': 'Compact cabinet footprint simplifies system integration',
        'Multiple motor power and connection options available': '200–480 V input supports common industrial power systems',
        'OEM branding and customized specifications supported': 'Communication and I/O configurations can be specified by project',
        'The pump is engineered to move clean water and compatible low-viscosity liquids in commercial and industrial systems. Its precision-machined impeller and robust motor assembly help maintain consistent operation while reducing routine maintenance requirements.': 'The controller coordinates multi-axis motion and provides responsive positioning with stable torque control. Its cabinet format is intended for integration with compatible automation equipment.',
        'The standard configuration is available in stainless steel construction. Depending on the project requirements, customers can request alternative seal materials, motor voltages, inlet and outlet connections, and surface finishes.': 'Input voltage, fieldbus, encoder feedback, and I/O configuration can be specified according to the control system requirements.',
        '1. Durable Stainless Steel Construction': '1. Multi-axis Motion Control',
        'Stainless steel wetted parts provide enhanced resistance to corrosion and help extend service life in suitable operating conditions. Material options can be reviewed according to the liquid composition and project environment.': 'The SDC-450 coordinates multi-axis motion for automation systems. Fieldbus and encoder details should be matched to the project control architecture.',
        'The motor is designed for stable operation and can be configured for different regional power supplies. Protection class, insulation class, and frequency options can be confirmed before order placement.': 'The controller supports 200–480 V AC input. Confirm the required supply and control configuration against the project specification before ordering.',
        'A range of connection sizes, seal materials, and motor specifications is available to support different equipment layouts and system requirements. Please provide your operating conditions when requesting a quotation.': 'Fieldbus, encoder feedback, and I/O options can be reviewed for compatibility with the intended multi-axis system. Provide the control architecture when requesting a quotation.',
        'Pump Type': 'Controller Type',
        'Centrifugal pump': 'Multi-axis servo controller',
        'Main Material': 'Input Voltage',
        'Stainless steel': '200–480 V AC',
        'Material grade options': 'Project-specific configuration',
        '50 / 60 Hz options': 'Fieldbus communication',
        'Voltage configurable': 'Protocol options',
        'Threaded or flanged': 'Encoder feedback',
        'Size and standard options': 'Feedback configuration',
        'Mechanical seal': 'Peak current: 12 A',
        'Seal material options': 'I/O options',
        'Horizontal mounting': '23-bit absolute encoder',
        'Confirm before production': 'Confirm control interface before ordering',
        'Water supply and pressure boosting systems': 'Automated production lines',
        'Industrial circulation and cooling systems': 'Multi-axis machine systems',
        'Commercial building services': 'Synchronized positioning equipment',
        'Water treatment and filtration equipment': 'Industrial motion-control equipment',
        'General-purpose fluid transfer installations': 'Automation systems requiring coordinated motion',
        'PRECISION ENGINEERED · BUILT TO PERFORM': 'PRECISION MOTION CONTROL · BUILT FOR PRODUCTION',
        'Reliable fluid transfer for demanding industrial applications. Engineered for continuous operation, energy efficiency, and long service life.': 'Coordinate precise motion across automated production lines. Designed for responsive positioning, stable torque, and dependable operation in demanding industrial environments.',
        '/product-pump.svg': '/industrial-controller.svg',
        'CP-750 stainless steel industrial centrifugal pump': 'SDC-450 industrial servo controller cabinet',
        'Built for your production line': 'Precise motion across every axis',
        'The CP-750 combines a corrosion-resistant stainless steel housing with a high-efficiency motor. Its compact footprint makes installation and routine maintenance simple.': 'The SDC-450 coordinates multi-axis motion with fast response and stable torque control. A compact cabinet footprint simplifies integration into existing automation cells.',
        'CP-750': 'SDC-450',
        '304 stainless steel construction for reliable corrosion resistance': '200–480 V input supports common industrial power systems',
        'Low-noise operation with precision-balanced impeller': 'High-speed fieldbus supports synchronized multi-axis control',
        'Mechanical seal designed for continuous-duty performance': 'Encoder feedback maintains positioning accuracy under load',
        'Technical specifications': 'Controller specifications',
        'Rated power': 'Continuous output',
        '750 W': '4.5 kW',
        'Maximum flow rate': 'Peak current',
        '120 L/min': '12 A',
        'Maximum head': 'Position feedback',
        '28 m': '23-bit absolute encoder',
        'Voltage': 'Supply voltage',
        '220 V / 50 Hz': '200–480 V AC',
        'Housing material': 'Enclosure rating',
        '304 stainless steel': 'IP20',
        'Need a solution for your application?': 'Need a motion-control solution for your application?',
    }
    for old, new in replacements.items():
        pump = pump.replace(old, new)
    return pump


def sample_product_source(title, summary, facts):
    rows = ''.join(f'<tr><th>{name}</th><td>{value}</td></tr>' for name, value in facts)
    return f'''<!doctype html><html><head><meta charset="utf-8"></head><body>
<article id="product-details" style="max-width:960px;margin:0 auto;font-family:Arial,sans-serif;color:#20303c">
<section id="intro"><h1>{title}</h1><p>{summary}</p></section>
<section id="features"><h2>Key Information</h2><ul>
<li>{facts[0][0]}: {facts[0][1]}</li><li>{facts[1][0]}: {facts[1][1]}</li></ul></section>
<section id="specifications"><h2>Specifications</h2><table><tbody>{rows}</tbody></table></section>
<section id="procurement"><h2>Order Information</h2><p>Contact: sales@example.com</p></section>
</article></body></html>'''


async def run_case(name, source, output, settings, user_request):
    target = output / name
    target.mkdir(parents=True, exist_ok=True)
    (target / 'before.html').write_text(source, encoding='utf-8')

    class RecordingModel:
        def __init__(self):
            self.inner = make_model(settings)
            self.calls = 0

        async def ainvoke(self, messages, **kwargs):
            self.calls += 1
            payload = json.loads(messages[1].content)
            response = await self.inner.ainvoke(messages, **kwargs)
            if payload.get('task', {}).get('task_type') == 'relayout':
                prefix = 'html-plan' if 'design_plan' in payload else 'design-plan'
                index = len(list(target.glob(prefix + '-*.json'))) + 1
                value = payload['design_plan'] if prefix == 'html-plan' else response.content
                (target / f'{prefix}-{index}.json').write_text(json.dumps(value, ensure_ascii=False, indent=2) if isinstance(value, dict) else str(value), encoding='utf-8')
            return response

    real = QwenGenerator(RecordingModel())

    async def capture(current, args, repair):
        try:
            html = await real(current, args, repair)
        except LayoutValidationError as exc:
            attempt = len(list(target.glob('attempt-*.html'))) + 1
            (target / f'attempt-{attempt}.html').write_text(exc.candidate, encoding='utf-8')
            raise
        attempt = len(list(target.glob('attempt-*.html'))) + 1
        (target / f'attempt-{attempt}.html').write_text(html, encoding='utf-8')
        return html

    service = DemoService(generator=capture, settings=settings)
    sid = service.create_session()
    start = perf_counter()
    messages = [event async for event in service.message(
        sid, user_request, source, 0, 1920, responsive_widths=[390, 1920])]
    operation = next((event['operation'] for event in messages if event['type'] == 'confirmation'), None)
    (target / 'preflight-events.json').write_text(
        json.dumps({'events': messages, 'tool_trace': service.sessions[sid].trace},
                   ensure_ascii=False, indent=2), encoding='utf-8')
    if not operation or service.sessions[sid].trace:
        raise AssertionError('确认前未正确识别重新排版，或提前执行了工具：' +
                             json.dumps(messages, ensure_ascii=False))
    events = [event async for event in service.confirm(sid, operation['id'], source, 0)]
    applied = next((event for event in events if event['type'] == 'applied'), None)
    if not applied:
        errors = [event['text'] for event in events if event['type'] == 'error']
        raise AssertionError('生成未应用：' + '；'.join(errors))
    result = applied['html']
    (target / 'after.html').write_text(result, encoding='utf-8')
    layout_by_width = {str(width): await check_layout(source, result, width)
                       for width in [1920, 390, 640]}
    validation = validate_document(source, result, 'relayout')
    render = await asyncio.create_subprocess_exec(
        'node', str(ROOT / 'backend' / 'render_design_previews.mjs'),
        str(target / 'before.html'), str(target / 'after.html'),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    render_stdout, render_stderr = await render.communicate()
    if render.returncode:
        raise RuntimeError('Could not render comparison previews: ' + render_stderr.decode(errors='replace'))
    record = {
        'real_qwen': True,
        'model': settings.model,
        'model_generation_calls': real.model.calls,
        'actual_container_width': 1920,
        'responsive_widths': [1920, 640, 390],
        'request': user_request,
        'intent': operation['task_type'],
        'confirmed_before_generate': True,
        'tool_trace': applied['tool_trace'],
        'seconds': round(perf_counter() - start, 2),
        'validation': validation,
        'layout_by_width': layout_by_width,
        'previews': render_stdout.decode(errors='replace').splitlines(),
        'content_preserved': validation['valid'],
        'attempts': len(list(target.glob('attempt-*.html'))),
    }
    (target / 'results.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    return record


async def run_description_case(name, product_info, output, settings):
    target = output / f'description-{name}'
    target.mkdir(parents=True, exist_ok=True)
    source = '<!doctype html><html><head><meta charset="utf-8"></head><body></body></html>'
    (target / 'before.html').write_text(source, encoding='utf-8')
    inner = make_model(settings)

    class CountingModel:
        calls = 0

        async def ainvoke(self, messages, **kwargs):
            self.calls += 1
            return await inner.ainvoke(messages, **kwargs)

    model = CountingModel()
    start = perf_counter()
    html = await QwenGenerator(model)(source, {
        'task_type': 'describe',
        'requirements': '生成适合 B2B 产品详情页的英文产品描述和完整排版 HTML。',
        'product_info': product_info,
        'user_context': [],
    }, {'viewport_width': 1920, 'responsive_widths': [390, 1920]})
    validation = validate_description(source, html)
    if not validation['valid']:
        raise AssertionError('新建描述未通过校验：' + '；'.join(validation['errors']))
    (target / 'after.html').write_text(html, encoding='utf-8')
    layouts = {str(width): await check_layout(html, html, width) for width in [1920, 640, 390]}
    render = await asyncio.create_subprocess_exec(
        'node', str(ROOT / 'backend' / 'render_design_previews.mjs'),
        str(target / 'after.html'), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await render.communicate()
    if render.returncode:
        raise RuntimeError('描述预览渲染失败：' + stderr.decode(errors='replace'))
    result = {
        'real_qwen': True, 'model': settings.model, 'model_calls': model.calls,
        'actual_container_width': 1920, 'responsive_widths': [1920, 640, 390],
        'seconds': round(perf_counter() - start, 2), 'validation': validation,
        'layout_by_width': layouts,
        'previews': stdout.decode(errors='replace').splitlines(),
        'output_html': str((target / 'after.html').relative_to(ROOT)),
    }
    (target / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


async def main():
    settings = Settings()
    if not settings.api_key:
        raise SystemExit('DASHSCOPE_API_KEY 未配置；本次没有调用 API。')
    output = ROOT / 'reports/live-design-matrix-verified' / datetime.now().strftime('run-%Y%m%d-%H%M%S')
    output.mkdir(parents=True, exist_ok=True)
    pump = (ROOT / 'src/sample.html').read_text(encoding='utf-8')
    controller = controller_source(pump)
    cases = {}
    case_specs = [
        ('centrifugal-pump-editorial', pump,
         '重新排版，采用编辑式产品画册布局，让产品图片与标题形成清楚的主视觉。'),
        ('centrifugal-pump-catalogue', pump,
         '重新排版为克制的技术型录，优先突出参数信息的扫读层级。'),
        ('centrifugal-pump-module-recomposition', pump,
         '请重新设计整页构图并调整模块关系：将 Technical specifications 移到产品概述之后，'
         '把 Product Highlights 放到 FAQ 之前。保留原有文案、图片、链接和表格数据，不增加内容。'),
        ('centrifugal-pump-style-only', pump,
         '保留当前模块顺序、图文位置和整体构图，只将视觉风格调整为法式产品杂志风；'
         '改善字体、色彩和层级，保留全部原文、图片、链接和表格数据。'),
        ('servo-controller-catalogue', controller,
         '重新排版，按伺服控制器的技术资料特点设计清晰的图文与参数层级。'),
        ('flexible-packaging-film', sample_product_source(
            'PET/PE Flexible Packaging Film',
            'Flexible packaging film supplied in roll form with two-color printing.',
            [('Material', 'PET/PE'), ('Web width', '600 mm'), ('Roll length', '500 m'), ('Printing', '2 colors')]),
         '重新排版，优先让采购者快速比较卷材规格，采用清楚、克制且适合包装材料的视觉层级。'),
        ('proximity-sensor', sample_product_source(
            'PX-18 Proximity Sensor',
            'M18 proximity sensor with NPN normally-open output.',
            [('Model', 'PX-18'), ('Supply voltage', '10–30 V DC'), ('Sensing distance', '8 mm'),
             ('Output', 'NPN normally open'), ('Thread size', 'M18'), ('Ingress protection', 'IP67')]),
         '重新排版，按传感器规格的阅读优先级组织页面，突出型号与关键电气参数，保持原文不变。'),
    ]
    descriptions_only = '--descriptions-only' in sys.argv
    layout_only = '--layout-only' in sys.argv
    requested_case = next((argument.split('=', 1)[1] for argument in sys.argv
                           if argument.startswith('--case=')), None)
    if requested_case:
        case_specs = [item for item in case_specs if item[0] == requested_case]
        if not case_specs:
            raise SystemExit(f'Unknown live design case: {requested_case}')
    if not descriptions_only:
        for name, source, user_request in case_specs:
            cases[name] = await run_case(name, source, output, settings, user_request)
            layout_status = {width: result['valid'] for width, result in cases[name]['layout_by_width'].items()}
            print(json.dumps({'product': name, 'request': user_request, 'model': settings.model,
                              'seconds': cases[name]['seconds'], 'layout_valid_by_width': layout_status,
                              'preview_count': len(cases[name]['previews'])}, ensure_ascii=False), flush=True)
    description_specs = {
        'industrial-pump': {
            'name': 'Industrial Centrifugal Pump', 'category': 'Industrial centrifugal pump', 'model': 'CP-750',
            'material': '304 stainless steel', 'flow_rate': '120 L/min', 'maximum_head': '28 m',
            'motor_power': '750 W', 'voltage': '220 V / 50 Hz',
            'features': ['High-efficiency motor', 'Precision-balanced impeller', 'Mechanical seal'],
        },
        'flexible-packaging-film': {
            'name': 'PET/PE Flexible Packaging Film', 'category': 'Flexible packaging film',
            'material': 'PET/PE', 'web_width': '600 mm', 'roll_length': '500 m', 'printing': '2 colors',
        },
        'proximity-sensor': {
            'name': 'PX-18 Proximity Sensor', 'category': 'Proximity sensor', 'model': 'PX-18',
            'supply_voltage': '10–30 V DC', 'sensing_distance': '8 mm',
            'output': 'NPN normally open', 'thread_size': 'M18', 'ingress_protection': 'IP67',
        },
    }
    descriptions = {}
    if not layout_only and not requested_case:
        for name, product_info in description_specs.items():
            descriptions[name] = await run_description_case(name, product_info, output, settings)
            print(json.dumps({'description_product': name, 'model': settings.model,
                              'model_calls': descriptions[name]['model_calls'],
                              'seconds': descriptions[name]['seconds'],
                              'layout_valid_by_width': {width: item['valid'] for width, item in
                                                        descriptions[name]['layout_by_width'].items()}}, ensure_ascii=False), flush=True)
    report = {'real_qwen': True, 'model': settings.model, 'output_dir': str(output.relative_to(ROOT)), 'cases': cases,
              'description_cases': descriptions,
              'comparison_baseline': 'Historical reference only: reports/live-design-matrix-verified/run-20261028-155851 used a different product HTML sample and a 640px editor width. The previous prompt snapshot is unavailable, so screenshots are directional and not a controlled same-input A/B.'}
    (output / 'results.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if not all(case['validation']['valid'] and all(item['valid'] for item in case['layout_by_width'].values())
               for case in cases.values()):
        raise SystemExit('至少一个产品案例未通过完整性或版面校验。')
    if any(case['model_generation_calls'] != 1 for case in cases.values()):
        raise SystemExit('生成器调用次数不符合单次调用要求。')


if __name__ == '__main__':
    asyncio.run(main())
