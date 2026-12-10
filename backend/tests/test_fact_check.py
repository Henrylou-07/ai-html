import json
from types import SimpleNamespace

import pytest

from backend.fact_check import QwenFactChecker


@pytest.mark.asyncio
async def test_fact_checker_keeps_high_risk_spec_inference_blocking():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            prompt = messages[0].content
            assert '精确数值或规格' in prompt
            assert '不得从一个参数推导出另一个精确参数' in prompt
            assert '编码器分辨率不证明无需电池或回零' in prompt
            return SimpleNamespace(content=json.dumps({'unsupported': []}))

    result = await QwenFactChecker(Model())(
        '<html><body></body></html>',
        '<html><body><p>23-bit feedback removes homing.</p></body></html>',
        '', {'facts': {'position_feedback': '23-bit absolute encoder'}}, [],
    )
    assert result == []


@pytest.mark.asyncio
async def test_fact_checker_allows_requested_qualitative_copy_but_keeps_high_risk_checks():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            prompt = messages[0].content
            payload = json.loads(messages[1].content)
            assert '定性产品文案' in prompt
            assert '用户明确提供或要求采用的定性产品特点' in prompt
            assert '不要仅因定性产品文案未在资料中逐字出现就判为不支持' in prompt
            assert '认证资质' in prompt and '精确兼容性/接口' in prompt and '量化性能' in prompt
            assert '连续运行、维护与定制优势' in payload['writing_brief']
            assert 'compact structure supports easier integration' in payload['generated_text']
            return SimpleNamespace(content=json.dumps({'unsupported': []}))

    result = await QwenFactChecker(Model())(
        '<html><body><p>Stainless steel centrifugal pump.</p></body></html>',
        '<html><body><p id="intro">A compact structure supports easier integration.</p></body></html>',
        '#intro', {}, [], writing_brief='用户要求突出连续运行、维护与定制优势。',
    )

    assert result == []


@pytest.mark.asyncio
async def test_fact_checker_drops_conflicting_demo_profile_after_user_selects_current_html():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            assert payload['product_info'] == {}
            assert 'SS304 / SS316L' in payload['source_text']
            return SimpleNamespace(content=json.dumps({'unsupported': []}))

    source = '<html><body><p>Current model: SSCP-150; material: SS304 / SS316L.</p></body></html>'
    candidate = '<html><body><p id="intro">Current model: SSCP-150; material: SS304 / SS316L. Expanded with the listed material.</p></body></html>'

    result = await QwenFactChecker(Model())(
        source, candidate, '#intro', {'model': 'CP-750', 'material': '304 stainless steel'},
        ['请确认以当前 HTML 还是产品资料为准。', '按当前 HTML 为准，再继续扩写。'],
    )

    assert result == []


@pytest.mark.asyncio
async def test_fact_checker_returns_exact_claim_and_reason_for_repair_feedback():
    claim = 'fits new builds and retrofits without rebuilding the pipework around it'

    class Model:
        async def ainvoke(self, messages, **kwargs):
            prompt = messages[0].content
            assert '逐字摘录' in prompt
            assert 'claim' in prompt and 'reason' in prompt
            return SimpleNamespace(content=json.dumps({
                'unsupported': [{
                    'claim': claim,
                    'reason': '具体安装兼容性未在资料中提供依据。',
                }],
            }, ensure_ascii=False))

    result = await QwenFactChecker(Model())(
        '<html><body></body></html>',
        f'<html><body><p>A compact unit {claim}.</p></body></html>',
        '', {}, [],
    )

    assert len(result) == 1
    assert claim in result[0]
    assert '具体安装兼容性未在资料中提供依据' in result[0]
