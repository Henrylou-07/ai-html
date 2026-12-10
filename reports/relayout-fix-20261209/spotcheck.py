import asyncio
import json
import sqlite3
import time
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parents[2]
BASE = 'http://127.0.0.1:18762'
REPORT_DIR = Path(__file__).resolve().parent / 'after-fixes'
PRODUCT_FIELDS = {
    'product_name': 'Industrial Stainless Steel Centrifugal Pump',
    'product_code': 'SSCP-150',
    'short_description': 'A centrifugal pump for clean water and compatible low-viscosity liquids.',
    'core_information': 'Wetted components: stainless steel\nVoltage: configurable\n'
                       'Options: OEM branding and customized specifications',
}

CASES = [
    {
        'name': '01_relayout_semantic_blocks',
        'message': ('Reformat this full product page for US B2B buyers. Create clearer visual hierarchy '
                    'and section relationships while preserving every sentence, heading, table value, '
                    'FAQ, link, and image. Do not rewrite the copy.'),
        'html': ('''<!doctype html><html><head></head><body><main>
<h1>Industrial Stainless Steel Centrifugal Pump</h1>
<p>Designed for reliable fluid transfer in demanding industrial environments.</p>
<h2>Key Features &amp; Benefits</h2>
<section><h3>1. Corrosion-Resistant Construction</h3><p>Stainless steel wetted components support compatible applications.</p></section>
<section><h3>2. Stable Operation</h3><p>Designed for continuous-duty fluid transfer where the application is suitable.</p></section>
<section><h3>3. Flexible Configuration</h3><p>Voltage and OEM branding options can be configured for project needs.</p></section>
<h2>Technical Specifications</h2><table><thead><tr><th>Item</th><th>Details</th></tr></thead><tbody>
<tr><td>Wetted components</td><td>Stainless steel</td></tr><tr><td>Voltage</td><td>Configurable</td></tr>
</tbody></table><h2>Frequently Asked Questions</h2>
<details><summary>Which liquids are suitable?</summary><p>Clean water and compatible low-viscosity liquids.</p></details>
</main></body></html>'''),
        'fields': PRODUCT_FIELDS,
    },
    {
        'name': '02_generate_description_from_fields',
        'message': ('Write a complete, detailed English product description for this pump using the product '
                    'fields. Organize it clearly for international B2B buyers and make it ready to edit. '
                    'Use the known information without inventing exact performance figures.'),
        'html': '<!doctype html><html><head></head><body></body></html>',
        'fields': PRODUCT_FIELDS,
    },
    {
        'name': '03_combined_rewrite_and_relayout',
        'message': ('Rewrite the full page copy to be clearer and more persuasive for US B2B buyers, '
                    'add a useful application paragraph, and reorganize the whole page into a more '
                    'scannable layout. Preserve the existing specifications and all media.'),
        'html': ('''<!doctype html><html><head></head><body><main>
<h1>Industrial Pump</h1><section id="overview"><h2>Product Overview</h2>
<p>This pump moves liquid. It is made for factories.</p></section>
<section id="features"><h2>Features</h2><ul><li>Stainless steel wetted parts</li>
<li>Voltage configurable</li><li>OEM branding supported</li></ul></section>
<section id="specs"><h2>Specifications</h2><table><thead><tr><th>Item</th><th>Value</th></tr></thead>
<tbody><tr><td>Wetted components</td><td>Stainless steel</td></tr>
<tr><td>Voltage</td><td>Configurable</td></tr></tbody></table></section>
</main></body></html>'''),
        'fields': PRODUCT_FIELDS,
    },
]


def parse_sse_line(line):
    if not line.startswith('data: '):
        return None
    try:
        return json.loads(line[6:])
    except json.JSONDecodeError:
        return None


async def stream_message(client, session_id, case, clarification_id=None, message=None):
    payload = {
        'html': case['html'], 'version': 0, 'message': message or case['message'],
        'viewport_width': 1920, 'responsive_widths': [390],
        'product_fields': case['fields'],
    }
    if clarification_id:
        payload['clarification_id'] = clarification_id
    events = []
    started = time.monotonic()
    async with client.stream('POST', f'{BASE}/api/sessions/{session_id}/messages', json=payload) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            event = parse_sse_line(line)
            if event:
                events.append(event)
    return events, time.monotonic() - started


async def run_case(client, case):
    case_dir = REPORT_DIR / case['name']
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / 'source.html').write_text(case['html'], encoding='utf-8')
    created = await client.post(f'{BASE}/api/sessions')
    created.raise_for_status()
    session_id = created.json()['session_id']
    all_events = []
    route_seconds = 0.0
    events, elapsed = await stream_message(client, session_id, case)
    all_events.extend(events)
    route_seconds += elapsed

    clarification_count = 0
    while not any(event.get('type') == 'confirmation' for event in events):
        clarifications = [event for event in events if event.get('type') == 'clarification']
        if not clarifications or clarification_count >= 1:
            break
        clarification = clarifications[-1]['clarification']
        answer = {
            '01_relayout_semantic_blocks': '保留所有内容，只调整整页的分区和视觉层次。',
            '02_generate_description_from_fields': '请根据已填写的基本信息生成完整英文描述。',
            '03_combined_rewrite_and_relayout': '整页文案和布局都按原要求处理，参数与素材保留。',
        }[case['name']]
        events, elapsed = await stream_message(
            client, session_id, case, clarification['id'], answer,
        )
        all_events.extend(events)
        route_seconds += elapsed
        clarification_count += 1

    confirmations = [event for event in events if event.get('type') == 'confirmation']
    if not confirmations:
        return {
            'name': case['name'], 'session_id': session_id, 'status': 'no_confirmation',
            'clarification_count': clarification_count, 'route_seconds': round(route_seconds, 2),
            'events': all_events,
        }

    operation = confirmations[-1]['operation']
    (case_dir / 'operation.json').write_text(
        json.dumps(operation, ensure_ascii=False, indent=2), encoding='utf-8')
    confirmed = await client.post(
        f'{BASE}/api/sessions/{session_id}/confirm',
        json={'html': case['html'], 'version': 0, 'operation_id': operation['id']},
    )
    confirmed.raise_for_status()
    job_id = confirmed.json()['job_id']
    started = time.monotonic()
    job = None
    while time.monotonic() - started < 360:
        polled = await client.get(f'{BASE}/api/sessions/{session_id}/jobs/{job_id}')
        polled.raise_for_status()
        job = polled.json()
        if job['status'] in {'succeeded', 'failed'}:
            break
        await asyncio.sleep(2)
    if job is None or job['status'] not in {'succeeded', 'failed'}:
        status = 'timeout'
    else:
        status = job['status']
    result_html = job.get('result_html') or ''
    if result_html:
        (case_dir / 'result.html').write_text(result_html, encoding='utf-8')
    (case_dir / 'job.json').write_text(
        json.dumps({key: value for key, value in job.items() if key != 'result_html'},
                   ensure_ascii=False, indent=2), encoding='utf-8')
    (case_dir / 'events.json').write_text(
        json.dumps(all_events, ensure_ascii=False, indent=2), encoding='utf-8')

    with sqlite3.connect(ROOT / '.runtime' / 'smart-edit.sqlite') as db:
        row = db.execute('SELECT data FROM sessions WHERE id = ?', (session_id,)).fetchone()
    stored = json.loads(row[0]) if row else {}
    trace = (stored.get('agent') or {}).get('trace', [])
    result = {
        'name': case['name'], 'session_id': session_id, 'job_id': job_id,
        'status': status, 'error': job.get('error'),
        'task_type': operation.get('task_type'),
        'relayout_after': operation.get('relayout_after'),
        'tool_trace': trace, 'clarification_count': clarification_count,
        'route_seconds': round(route_seconds, 2),
        'execution_seconds': round(time.monotonic() - started, 2),
        'result_html_chars': len(result_html),
        'confirmed_operation': operation,
        'events': all_events,
    }
    (case_dir / 'result.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


async def main():
    async with httpx.AsyncClient(timeout=httpx.Timeout(620)) as client:
        health = (await client.get(f'{BASE}/api/health')).json()
        results = {'health': health, 'cases': []}
        for case in CASES:
            print(f"START {case['name']}", flush=True)
            result = await run_case(client, case)
            results['cases'].append(result)
            print(json.dumps({key: result.get(key) for key in (
                'name', 'status', 'error', 'task_type', 'relayout_after',
                'clarification_count', 'route_seconds', 'execution_seconds',
                'result_html_chars', 'tool_trace')}, ensure_ascii=False), flush=True)
    (REPORT_DIR / 'results.json').write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    asyncio.run(main())
