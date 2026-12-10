"""Paid real-Qwen API smoke test; no scripted model or mocked responses."""
import json
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / 'reports' / 'live-smart-edit'
REPORT.mkdir(parents=True, exist_ok=True)


def events(response):
    response.raise_for_status()
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


def main():
    records = []
    with httpx.Client(base_url='http://127.0.0.1:18762', timeout=180) as client:
        sid = client.post('/api/sessions').json()['session_id']

        def message(text, html, version):
            return events(client.post(f'/api/sessions/{sid}/messages', json={
                'message': text, 'html': html, 'version': version, 'viewport_width': 640,
            }))

        def save():
            (REPORT / 'results.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')

        def chat(name, text, html, version):
            result = message(text, html, version)
            entry = {'name': name, 'events': result, 'passed': not any(e['type'] in {'confirmation', 'error'} for e in result)}
            records.append(entry)
            save()
            print(name, 'PASS' if entry['passed'] else 'FAIL', flush=True)

        def task(name, text, html, version, expected):
            started = time.monotonic()
            result = message(text, html, version)
            operations = [e['operation'] for e in result if e['type'] == 'confirmation']
            entry = {'name': name, 'events': result, 'passed': False}
            records.append(entry)
            if not operations:
                save()
                print(name, 'NO CONFIRMATION', flush=True)
                return None
            op = operations[0]
            if op['task_type'] != expected:
                entry['error'] = 'unexpected task_type'
                save()
                print(name, 'WRONG INTENT', op['task_type'], flush=True)
                return None
            if name == 'mixed' and not op.get('relayout_after'):
                entry['error'] = 'mixed task omitted the requested relayout'
                save()
                print(name, 'MISSING RELAYOUT', flush=True)
                return None
            response = client.post(f'/api/sessions/{sid}/confirm', json={'operation_id': op['id'], 'html': html, 'version': version})
            if response.status_code != 200:
                entry['error'] = response.text
                save()
                print(name, 'CONFIRM FAILED', response.status_code, flush=True)
                return None
            job_id = response.json()['job_id']
            while True:
                job = client.get(f'/api/sessions/{sid}/jobs/{job_id}').json()
                if job['status'] != 'running':
                    break
                if time.monotonic() - started > 500:
                    raise TimeoutError(name)
                time.sleep(2)
            entry.update({'status': job['status'], 'error': job.get('error'), 'elapsed_seconds': round(time.monotonic()-started, 2), 'job_id': job_id})
            if job['status'] == 'succeeded':
                output = job['result_html']
                (REPORT / f'{name}.html').write_text(output, encoding='utf-8')
                entry['passed'] = True
            else:
                output = None
            save()
            print(name, job['status'], entry['elapsed_seconds'], job.get('error') or '', flush=True)
            return output

        blank = '<html><head></head><body></body></html>'
        chat('question', '这个示例产品是什么？', blank, 0)
        chat('clarify', '优化一下', blank, 0)
        generated = task('create', '请根据示例产品资料生成英文产品描述，包含产品标题和简短介绍。', blank, 0, 'describe')
        if generated:
            expanded = task('expand', '请扩写产品介绍段落，围绕已知的产品材质补充说明，其他内容不要修改。', generated, 1, 'describe')
            current = expanded or generated
            blue = task('title-blue', '把产品主标题文字改成蓝色。', current, 2, 'modify')
            current = blue or current
            task('relayout', '请重新排版整篇产品详情。', current, 3, 'relayout')
        sample = (ROOT / 'src' / 'sample.html').read_text(encoding='utf-8')
        task('mixed', '请扩写产品介绍段落，补充现有资料中的材质信息，同时重新设计整体排版。', sample, 10, 'describe')
        restored = client.get(f'/api/sessions/{sid}').json()
        records.append({'name': 'restore', 'passed': len(restored.get('jobs', [])) >= 1 and len(restored.get('messages', [])) >= 1,
                        'job_count': len(restored.get('jobs', [])), 'message_count': len(restored.get('messages', []))})
        save()
    print('report:', REPORT / 'results.json', flush=True)
    if not all(record.get('passed') for record in records):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
