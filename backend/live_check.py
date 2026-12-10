"""Opt-in REAL Qwen acceptance checks. No mocked model or fallback is used here."""
import asyncio
import json
import re
from datetime import datetime, timezone
from time import perf_counter

from .config import ROOT, Settings
from .service import DemoService
from .validation import canonical, parse


async def collect(iterator):
    result = [event async for event in iterator]
    error = next((event for event in result if event['type'] == 'error'), None)
    if error:
        raise AssertionError(error['text'])
    return result


def pending(events):
    return next(event['operation'] for event in events if event['type'] == 'confirmation')


def is_blue(html):
    style = parse(html).select_one('#product-title').get('style', '').lower()
    value = next((part.split(':', 1)[1].strip() for part in style.split(';') if part.strip().startswith('color:')), '')
    if value in {'blue', '#00f', '#0000ff'}:
        return True
    if re.fullmatch(r'#[0-9a-f]{6}', value):
        r, g, b = [int(value[i:i+2], 16) for i in [1, 3, 5]]
        return b > r and b > g
    if value.startswith('rgb'):
        channels = re.findall(r'\d+', value)
        if len(channels) >= 3:
            r, g, b = map(int, channels[:3])
            return b > r and b > g
    return False


async def main():
    settings = Settings()
    output = ROOT / 'reports/live'
    output.mkdir(parents=True, exist_ok=True)
    report = {'timestamp': datetime.now(timezone.utc).isoformat(), 'model': settings.model, 'real_qwen': True, 'status': 'not_run', 'cases': []}
    path = output / 'results.json'
    if not settings.api_key:
        report.update(real_qwen=False, reason='DASHSCOPE_API_KEY 未配置；没有发起 API 调用，没有使用 Mock 替代。')
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(report['reason'])
        return 2
    svc = DemoService(settings=settings)
    sid = svc.create_session()
    html = (ROOT / 'src/sample.html').read_text(encoding='utf-8')
    version = 0

    async def case(name, action):
        started = perf_counter()
        try:
            detail = await action()
            report['cases'].append({'name': name, 'status': 'passed', 'seconds': round(perf_counter() - started, 2), **(detail or {})})
        except Exception as exc:
            report['cases'].append({'name': name, 'status': 'failed', 'seconds': round(perf_counter() - started, 2), 'error': str(exc)})
            raise
        finally:
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')

    async def clarify(text):
        result = await collect(svc.message(sid, text, html, version))
        assert not any(event['type'] == 'confirmation' for event in result), '模糊需求不应进入生成确认'
        assert not svc.sessions[sid].trace, '确认前不得执行生成工具'
        return {'reply': next(event['text'] for event in result if event['type'] == 'message')}

    async def execute(text, task_type, filename, check):
        nonlocal html, version
        before_trace = len(svc.sessions[sid].trace)
        result = await collect(svc.message(sid, text, html, version))
        op = pending(result)
        assert op['task_type'] == task_type
        assert len(svc.sessions[sid].trace) == before_trace, '确认前发生了工具执行'
        result = await collect(svc.confirm(sid, op['id'], html, version))
        applied = next(event for event in result if event['type'] == 'applied')
        assert applied['validation']['valid']
        check(html, applied['html'])
        (output / filename).write_text(applied['html'], encoding='utf-8')
        html, version = applied['html'], applied['version']
        return {'task_type': op['task_type'], 'requirements': op['requirements'], 'selector': op['target_selector'], 'tool_trace': applied['tool_trace'], 'version': version, 'artifact': filename}

    try:
        await case('优化一下 → 澄清意图', lambda: clarify('优化一下'))
        await case('修改 → 追问具体要求', lambda: clarify('修改'))

        def blue(before, after):
            assert is_blue(after), '标题没有变为蓝色'

        await case('标题改成蓝色 → 局部修改、确认、应用', lambda: execute('标题改成蓝色', 'modify', 'title-blue.html', blue))

        def font_size(before, after):
            style = parse(after).select_one('#product-title').get('style', '')
            assert re.search(r'font-size\s*:\s*36px', style), '标题字号没有变成36px'
            assert is_blue(after), '连续修改丢失了上一轮蓝色'

        await case('连续修改 → 基于最新 HTML', lambda: execute('再把这个产品标题的字号改为36px，保留蓝色', 'modify', 'title-36px.html', font_size))

        def layout(before, after):
            assert canonical(parse(before).body) != canonical(parse(after).body), '正文布局未改变'

        await case('重新排版 → 保留原文、图片、参数、链接', lambda: execute('重新排版，使用简洁专业的B2B图文分区布局，保留所有内容', 'relayout', 'relayout.html', layout))
        report['status'] = 'passed'
    except Exception:
        report['status'] = 'failed'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"真实 Qwen 验证：{report['status']}，结果见 reports/live/results.json")
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
