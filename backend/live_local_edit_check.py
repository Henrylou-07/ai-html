"""Real Qwen/local execution smoke test; requires running backend and API key."""
import json
import time
from pathlib import Path

import httpx

from .validation import parse, validate_description, validate_document

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / 'reports' / 'live-local-edit'
REPORT.mkdir(parents=True, exist_ok=True)


def main():
    records = []
    source = (ROOT / 'src' / 'sample.html').read_text(encoding='utf-8')
    version = 0
    with httpx.Client(base_url='http://127.0.0.1:18762', timeout=180) as client:
        session = client.post('/api/sessions').json()['session_id']

        def task(name, text, expected_type, expected_style_only):
            nonlocal source, version
            started = time.monotonic()
            response = client.post(f'/api/sessions/{session}/messages', json={
                'message': text, 'html': source, 'version': version, 'viewport_width': 640})
            response.raise_for_status()
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
            op = next((item['operation'] for item in events if item['type'] == 'confirmation'), None)
            record = {'name': name, 'recognition_seconds': round(time.monotonic() - started, 2), 'operation': op,
                      'error': next((e.get('text') for e in events if e['type'] == 'error'), None), 'passed': False}
            records.append(record)
            if not op:
                print(name, 'NO CONFIRMATION', record['error'], flush=True)
                return
            if op['task_type'] != expected_type or op.get('style_only') != expected_style_only:
                print(name, 'WRONG ROUTE', op['task_type'], op.get('style_only'), flush=True)
                return
            started = time.monotonic()
            confirm = client.post(f'/api/sessions/{session}/confirm', json={'operation_id': op['id'], 'html': source, 'version': version})
            confirm.raise_for_status()
            job_id = confirm.json()['job_id']
            for _ in range(1200):
                job = client.get(f'/api/sessions/{session}/jobs/{job_id}').json()
                if job['status'] != 'running':
                    break
                time.sleep(.25)
            record['execution_seconds'] = round(time.monotonic() - started, 2)
            record['status'] = job['status']
            record['error'] = job.get('error')
            if job['status'] != 'succeeded':
                print(name, job['status'], job.get('error'), flush=True)
                return
            candidate = job['result_html']
            if expected_type == 'modify':
                checked = validate_document(source, candidate, 'modify', op['target_selector'], op['text_edits'], op['style_changes'])
                if expected_style_only:
                    node = parse(candidate).select_one(op['target_selector'])
                    record['style'] = node.get('style', '')
                    checked['valid'] = checked['valid'] and ('blue' in record['style'].lower() or '#00' in record['style'].lower())
                else:
                    node = parse(candidate).select_one(op['target_selector'])
                    record['style'] = node.get('style', '') if node else ''
                    checked['valid'] = checked['valid'] and 'border' in record['style'].lower()
            else:
                checked = validate_description(source, candidate, op['target_selector'])
            record['validation'] = checked
            record['passed'] = bool(checked['valid'])
            if record['passed']:
                (REPORT / f'{name}.html').write_text(candidate, encoding='utf-8')
                source = candidate
                version += 1
            print(name, 'PASS' if record['passed'] else 'FAIL', record['recognition_seconds'], record['execution_seconds'], flush=True)

        task('title-blue', '把产品主标题文字改成蓝色，其他内容保持不变。', 'modify', True)
        task('title-border', '给产品主标题四周加 2px 蓝色实线边框，其他部分不变。', 'modify', False)
        task('expand-intro', '扩写产品介绍段落，补充现有资料里的 304 不锈钢外壳材质，其他内容不变。', 'describe', False)
    (REPORT / 'results.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    if not all(record['passed'] for record in records):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
