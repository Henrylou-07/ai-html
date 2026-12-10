import json
from types import SimpleNamespace

import pytest

from backend import validation
from backend.generator import QwenGenerator
from backend.layout_check import LayoutValidationError
from backend.prompting import load_prompt
from backend.tests.test_validation import SOURCE


def validate(source, candidate, selector=''):
    assert hasattr(validation, 'validate_description'), '描述生成需要独立的范围和安全校验'
    return validation.validate_description(source, candidate, selector)


def test_new_description_requires_safe_complete_nonempty_html():
    blank = '<html><head></head><body><p><br></p></body></html>'
    good = '<html><head></head><body><h1>Pump</h1><p>Stainless steel construction.</p></body></html>'
    assert validate(blank, good)['valid']
    assert not validate(blank, good.replace('</body>', '<script>alert(1)</script></body>'))['valid']
    assert not validate(blank, '<p>Pump</p>')['valid']
    assert not validate(blank, '<html><head></head><body></body></html>')['valid']


def test_new_description_rejects_unpaired_flex_items_and_low_contrast_dark_panel_text():
    broken = '''<!doctype html><html><head></head><body><section style="background-color:#0f1c2e;padding:40px">
    <h2 style="color:#fff">Minimum Order Quantity:</h2>
    <div style="flex:1 1 50%;padding:16px">10 Units</div>
    <div style="flex:1 1 50%;padding:16px">Estimated Lead Time: 15–30 Working Days</div>
    <div style="flex:1 1 50%;padding:16px">Trade Terms: FOB / CIF / EXW</div>
    <div style="flex:1 1 50%;padding:16px">Contact: <a href="mailto:sales@example.com" style="color:#63b3ed">sales@example.com</a></div>
    </section></body></html>'''

    report = validate('', broken)

    assert not report['valid']
    assert any('flex 子项没有对应的 flex/grid 容器' in error for error in report['errors'])
    assert any('文字颜色与背景对比不足' in error for error in report['errors'])


def test_new_description_accepts_safe_semantic_aside_and_white_text_on_layered_dark_gradients():
    candidate = '''<html><head></head><body><main><section style="background:radial-gradient(circle at 82% 18%, rgba(217,119,6,0.24), transparent 34%), linear-gradient(135deg,#0f1b24 0%,#172a38 58%,#0c151c 100%);color:#ffffff;padding:32px">
    <h1>Industrial Product</h1><p>A clear overview for buyers.</p>
    <aside style="color:#ffffff">Request a project review.</aside>
    </section></main></body></html>'''

    report = validate('', candidate)

    assert report['valid'], report['errors']


def test_new_description_still_rejects_black_text_on_layered_dark_gradients():
    candidate = '''<html><head></head><body><section style="background:radial-gradient(circle at 82% 18%, rgba(217,119,6,0.24), transparent 34%), linear-gradient(135deg,#0f1b24 0%,#172a38 58%,#0c151c 100%);padding:32px">
    <h1 style="color:#000000">Industrial Product</h1><p style="color:#000000">A clear overview.</p>
    </section></body></html>'''

    report = validate('', candidate)

    assert not report['valid']
    assert any('文字颜色与背景对比不足' in error for error in report['errors'])


def test_low_contrast_text_on_semitransparent_cards_over_dark_gradient_is_rejected():
    candidate = '''<html><head></head><body><section style="background:linear-gradient(135deg,#0f172a 0%,#1e3a5f 100%);padding:40px">
    <div style="background-color:rgba(255,255,255,0.08);padding:24px"><span style="color:#000000">10 Units</span></div>
    <p style="color:#ffffff">Readable white text.</p></section></body></html>'''

    report = validate('', candidate)

    assert not report['valid']
    assert any('文字颜色与背景对比不足' in error for error in report['errors'])


def test_description_expansion_changes_only_one_approved_scope():
    source = SOURCE.replace('<p>Reliable', '<p id="intro">Reliable')
    candidate = source.replace('Reliable &amp; efficient.', 'Reliable &amp; efficient. Built for continuous operation.')
    assert validate(source, candidate, '#intro')['valid']
    assert validate(source, candidate.replace('id="intro"', 'id="intro" style=""'), '#intro')['valid']
    assert not validate(source, candidate.replace('Industrial Pump', 'Different Pump'), '#intro')['valid']
    assert not validate(source, candidate.replace('750 W', '900 W'), '#intro')['valid']
    assert not validate(source, candidate.replace('id="intro"', 'id="intro" style="color:red"'), '#intro')['valid']
    assert not validate(source, candidate, '')['valid']


def test_description_expansion_cannot_replace_the_existing_target_copy():
    source = '<html><head></head><body><p id="intro">The stainless-steel shaft is supported by industrial bearings for straightforward operation and maintenance.</p></body></html>'
    candidate = source.replace(
        'The stainless-steel shaft is supported by industrial bearings for straightforward operation and maintenance.',
        'The CP-750 pump is made from 304 stainless steel and designed for reliable performance.'
    )

    report = validation.validate_description(source, candidate, '#intro', preserve_target_copy=True)

    assert not report['valid']
    assert any('原有描述' in error or '原文' in error for error in report['errors'])


def test_new_description_accepts_only_explicitly_authorized_uploaded_image_urls():
    candidate = '<html><head></head><body><img src="/uploads/' + 'a' * 32 + '.png" alt="Uploaded pump"><p>Pump description.</p></body></html>'

    allowed = validation.validate_description('', candidate, allowed_image_urls=['/uploads/' + 'a' * 32 + '.png'])
    unauthorized = validate('', candidate)

    assert allowed['valid']
    assert not unauthorized['valid']


def test_description_preserves_assets_and_unique_target():
    source = SOURCE.replace('<p>Reliable', '<p id="intro">Reliable')
    candidate = source.replace('Reliable &amp; efficient.', 'Reliable &amp; efficient. More detail.')
    assert not validate(source, candidate.replace('/pump.svg', '/other.svg'), '#intro')['valid']
    assert not validate(source, candidate.replace('https://example.com/spec', 'https://other.test'), '#intro')['valid']
    assert not validate(source, candidate, 'p, h1')['valid']


@pytest.mark.asyncio
async def test_description_generator_uses_specific_prompt_and_product_information():
    class Model:
        calls = 0
        async def ainvoke(self, messages, **kwargs):
            self.calls += 1
            self.system = messages[0].content
            self.payload = json.loads(messages[1].content)
            return SimpleNamespace(content='<html><head></head><body><p>Industrial pump.</p></body></html>', response_metadata={})

    model = Model()
    args = {'task_type':'describe', 'requirements':'写产品描述', 'target_selector':'', 'product_info':{'name':'Industrial pump'}}
    result = await QwenGenerator(model)('<p><br></p>', args, {
        'viewport_width': 1920, 'responsive_widths': [390, 640],
    })
    assert model.system == load_prompt('description')
    assert model.calls == 1
    assert '生成完整、自然、有用的内容' in model.system
    assert model.payload['task']['product_info']['name'] == 'Industrial pump'
    assert model.payload['actual_container_width'] == 640
    assert model.payload['responsive_widths'] == [390, 640]
    assert 'Industrial pump.' in result


@pytest.mark.asyncio
async def test_empty_description_unwraps_unrequested_generated_link():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content='<html><head></head><body><p>Contact <a href="https://example.com">our team</a>.</p></body></html>', response_metadata={})
    result = await QwenGenerator(Model())('', {'task_type': 'describe', 'requirements': '产品介绍',
        'target_selector': '', 'product_info': {}}, {'viewport_width': 640})
    assert '<a ' not in result
    assert 'our team' in result
    assert validation.validate_description('', result)['valid']


@pytest.mark.asyncio
async def test_new_description_rejects_horizontal_overflow():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content=(
                '<html><head></head><body><div style="width:1100px">'
                '<p>Product description</p></div></body></html>'
            ), response_metadata={})

    with pytest.raises(LayoutValidationError, match='横向溢出'):
        await QwenGenerator(Model())('', {'task_type': 'describe', 'requirements': '写产品描述',
                                         'target_selector': '', 'product_info': {}},
                                     {'viewport_width': 640})


@pytest.mark.asyncio
async def test_new_description_fits_padded_full_width_body():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content=(
                '<html><head></head><body style="width:100%;max-width:640px;padding:24px">'
                '<p>Product description</p></body></html>'
            ), response_metadata={})

    result = await QwenGenerator(Model())('', {'task_type': 'describe', 'requirements': '写产品描述',
                                               'target_selector': '', 'product_info': {}},
                                       {'viewport_width': 640})
    assert 'box-sizing:border-box' in result


@pytest.mark.asyncio
async def test_expansion_rejects_a_full_document_instead_of_an_authorized_fragment():
    source = SOURCE.replace('<p>Reliable', '<p id="intro">Reliable')
    candidate = source.replace('Reliable &amp; efficient.', 'Reliable &amp; efficient. More detail.').replace('Industrial Pump', 'Unapproved title')
    class Model:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content=candidate, response_metadata={})
    with pytest.raises(ValueError, match='HTML 片段容器'):
        await QwenGenerator(Model())(source, {'task_type': 'describe', 'requirements': '扩写介绍',
            'target_selector': '#intro', 'product_info': {}}, {'viewport_width': 640})
