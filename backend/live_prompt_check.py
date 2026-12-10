"""Real Qwen regressions for the four prompt-review fixes; no test doubles."""
import asyncio
import json
from datetime import datetime, timezone
from time import perf_counter

from .config import ROOT, Settings
from .live_check import collect, is_blue, pending
from .service import DemoService
from .validation import parse


async def main():
    settings = Settings()
    output = ROOT / 'reports/live-prompt-fixes'
    output.mkdir(parents=True, exist_ok=True)
    report = {'timestamp': datetime.now(timezone.utc).isoformat(), 'model':settings.model, 'real_qwen':bool(settings.api_key), 'status':'running', 'cases':[]}
    path = output / 'results.json'
    if not settings.api_key:
        report.update(status='not_run', reason='未配置 Qwen Key，没有调用模型。')
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return 2
    svc = DemoService(settings=settings)
    sid = svc.create_session()
    html = (ROOT / 'src/sample.html').read_text(encoding='utf-8').replace('>Industrial Centrifugal Pump</h1>', '>工业泵适用于连续输送</h1>')
    version = 0

    async def case(name, function):
        started = perf_counter()
        try:
            detail = await function()
            report['cases'].append({'name':name, 'status':'passed', 'seconds':round(perf_counter()-started, 2), **detail})
        except Exception as exc:
            report['cases'].append({'name':name, 'status':'failed', 'seconds':round(perf_counter()-started, 2), 'error':str(exc)})
            raise
        finally:
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')

    async def unsupported(request):
        result = await collect(svc.message(sid, request, html, version))
        assert not any(e['type'] == 'confirmation' for e in result), '不支持的请求不应提出生成操作'
        assert not svc.sessions[sid].trace, '不支持的请求不能执行生成'
        return {'reply':next(e['text'] for e in result if e['type'] == 'message')}

    async def execute(request, filename, check):
        nonlocal html, version
        before_trace = list(svc.sessions[sid].trace)
        result = await collect(svc.message(sid, request, html, version))
        op = pending(result)
        assert op['task_type'] == 'modify', '不应升级为重新排版'
        assert before_trace == svc.sessions[sid].trace, '确认前不能生成'
        if filename == 'title-blue.html':
            assert op['text_edits'] == [], '重放了已完成的文案替换'
        if filename == 'global-font.html':
            assert set(op['style_changes']) == {'font-family'}, '整篇换字体必须限定单个样式属性'
        result = await collect(svc.confirm(sid, op['id'], html, version))
        event = next(e for e in result if e['type'] == 'applied')
        check(event['html'])
        html, version = event['html'], event['version']
        (output / filename).write_text(html, encoding='utf-8')
        return {'task_type':op['task_type'], 'selector':op['target_selector'], 'text_edits':op['text_edits'], 'style_changes':op['style_changes'], 'tool_trace':event['tool_trace'], 'artifact':filename}

    def chinese(value):
        assert parse(value).select_one('#product-title').get_text() == '高压泵适用于连续输送'

    def blue(value):
        chinese(value)
        assert is_blue(value)

    def font(value):
        blue(value)
        assert 'Microsoft YaHei' in parse(value).body.get('style','') or 'Microsoft YaHei' in parse(value).select_one('#product-detail').get('style','')

    try:
        await case('拒绝悬停效果，不承诺无法执行的交互', lambda: unsupported('给参数表格增加鼠标悬停时变色的效果'))
        await case('拒绝修改链接地址', lambda: unsupported('把联系我们链接的地址改成 https://example.com/new-contact'))
        await case('明确中文子串替换', lambda: execute('只把产品主标题中的“工业泵”替换为“高压泵”，保留标题其他文字，其他内容和样式不变', 'chinese-edit.html', chinese))
        await case('下一轮只修改颜色，不重放已完成替换', lambda: execute('再把这个产品主标题的颜色改成蓝色，保留当前文字和其他样式', 'title-blue.html', blue))
        await case('全篇换字体仍为修改，其他布局样式保持', lambda: execute('全篇字体换成微软雅黑（Microsoft YaHei），布局及其他样式保持不变', 'global-font.html', font))
        report['status'] = 'passed'
    except Exception:
        report['status'] = 'failed'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Real Qwen prompt regressions:', report['status'])
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
