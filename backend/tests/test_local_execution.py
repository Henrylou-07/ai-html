import json
from types import SimpleNamespace

import pytest

from backend.generator import QwenGenerator
from backend.validation import parse, validate_document, validate_description
from backend.tests.test_validation import SOURCE


@pytest.mark.asyncio
async def test_simple_style_change_is_programmatic_and_preserves_other_content():
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('style-only task must not call the HTML model')
    source = SOURCE.replace('Industrial Pump', 'Industrial <span style="color:red!important">Pump</span>')
    args = {'task_type': 'modify', 'target_selector': '#title', 'requirements': '标题改蓝',
            'style_changes': {'color': 'blue'}, 'text_edits': [], 'style_only': True}
    result = await QwenGenerator(NeverModel())(source, args, {'viewport_width': 640})
    assert validate_document(source, result, 'modify', '#title', [], args['style_changes'])['valid']
    title = parse(result).select_one('#title')
    assert 'blue' in title['style'] and 'blue' in title.span['style']
    assert 'important' in title.span['style']


@pytest.mark.asyncio
async def test_safe_static_border_change_is_programmatic_without_html_model():
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('static CSS changes must not call the HTML model')
    args = {'task_type': 'modify', 'target_selector': '#title', 'requirements': '标题增加蓝色边框',
            'style_changes': {'border': '1px solid blue'}, 'text_edits': [], 'style_only': True}
    result = await QwenGenerator(NeverModel())(SOURCE, args, {'viewport_width': 640})
    assert 'border:1px solid blue' in parse(result).select_one('#title')['style']
    assert validate_document(SOURCE, result, 'modify', '#title', [], args['style_changes'])['valid']


@pytest.mark.asyncio
async def test_responsive_image_insertion_is_programmatic_and_preserves_other_sections():
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('authorized responsive image insertion is deterministic')
    source = ('<html><body><div><h2>Product Overview</h2><p>First paragraph.</p>'
              '<p>Second paragraph.</p><h2>Key Features</h2><p>Feature copy.</p></div></body></html>')
    url = '/uploads/' + 'c' * 32 + '.png'
    args = {'task_type': 'modify', 'target_selector': 'h2:first-of-type',
            'requirements': '插入到 Product Overview 标题下两段正文之后，图片宽度适配版心。',
            'image_insertions': [{'src': url, 'alt': ''}], 'text_edits': [],
            'style_changes': {}, 'style_rules': [], 'image_replacements': [],
            'image_deletions': [], 'table_columns': None}

    result = await QwenGenerator(NeverModel())(source, args, {'viewport_width': 640})

    report = validate_document(source, result, 'modify', args['target_selector'],
                               image_insertions=args['image_insertions'])
    assert report['valid'], report['errors']
    doc = parse(result)
    image = doc.select_one('img')
    assert image['src'] == url
    assert image.find_previous_sibling('p').get_text() == 'Second paragraph.'
    assert image.find_next_sibling('h2').get_text() == 'Key Features'
    assert 'Feature copy.' in doc.get_text()


@pytest.mark.asyncio
async def test_complex_modification_generates_only_selected_fragment():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            assert 'source_html' not in payload
            assert len(payload['targets']) == 1
            assert 'Reliable &amp; efficient.' not in payload['targets'][0]['html']
            return SimpleNamespace(content='<div data-uee-edit-fragments="true"><h1 id="title" style="color:black;border:1px solid blue">Industrial Pump</h1></div>', response_metadata={})
    args = {'task_type': 'modify', 'target_selector': '#title', 'requirements': '标题增加蓝色边框',
            'style_changes': {}, 'text_edits': [], 'style_only': False}
    result = await QwenGenerator(Model())(SOURCE, args, {'viewport_width': 640})
    assert validate_document(SOURCE, result, 'modify', '#title')['valid']
    assert 'border:1px solid blue' in result


@pytest.mark.asyncio
async def test_local_layout_locks_and_restores_copy_when_model_reorders_content(monkeypatch):
    import re

    async def measure(source, candidate, width, selector=None):
        scoped = {'found': True}
        return {
            'before': {'scopedLayout': scoped},
            'after': {'scopedLayout': scoped},
            'scopedMeaningfulCompositionChange': source != candidate,
        }

    async def skip_rendering(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.generator.check_layout', measure)
    monkeypatch.setattr('backend.generator.check_local_rendering', skip_rendering)

    source = (
        '<html><body><section id="advantages">'
        '<h2>Product advantages</h2>'
        '<h3>Durable stainless construction</h3><p>Resists corrosion in service.</p>'
        '<h3>Reliable motor performance</h3><p>Supports stable operation.</p>'
        '</section><p id="outside">Keep this paragraph exactly.</p></body></html>'
    )

    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            target = payload['targets'][0]['html']
            tokens = re.findall(r'UEE_TEXT_[0-9a-f]+_\d+_END', target)
            assert len(tokens) == 5, 'layout-only local edits must receive locked source text'
            assert 'Durable stainless construction' not in target
            return SimpleNamespace(
                content=(
                    '<div data-uee-edit-fragments="true"><section id="advantages">'
                    f'<h2>{tokens[0]}</h2><div style="display:grid;grid-template-columns:1fr 1fr">'
                    f'<article><h3>{tokens[3]}</h3><p>{tokens[4]} model-invented copy</p></article>'
                    f'<article><h3>{tokens[1]}</h3><p>{tokens[2]}</p></article>'
                    '</div></section></div>'
                ),
                response_metadata={},
            )

    args = {
        'task_type': 'modify',
        'target_selector': '#advantages',
        'layout_target_selector': '#advantages',
        'requirements': 'Only rearrange the existing advantages into cards; keep all copy unchanged.',
        'layout_requirements': 'Two cards in a grid.',
        'scoped_layout_after': True,
        '_local_range_relayout': True,
        'text_edits': [],
        'style_changes': {},
        'style_rules': [],
    }

    result = await QwenGenerator(Model())(source, args, {'viewport_width': 640})

    result_doc = parse(result)
    assert result_doc.select_one('#advantages').get_text(' ', strip=True) == (
        'Product advantages Reliable motor performance Supports stable operation. '
        'Durable stainless construction Resists corrosion in service.'
    )
    assert 'model-invented copy' not in result
    assert result_doc.select_one('#outside').get_text() == 'Keep this paragraph exactly.'
    assert validate_document(
        source, result, 'modify', '#advantages', allow_text_reordering=True,
        allow_target_layout=True,
    )['valid']


@pytest.mark.asyncio
@pytest.mark.parametrize('model_copy', ['Product Overview', 'Rewritten title'])
async def test_local_layout_recovers_omitted_copy_markers_before_rejecting(model_copy, monkeypatch):
    source = ('<html><body><section id="overview"><h2 id="overview-title">Product Overview</h2>'
              '<p id="overview-copy">Original overview copy.</p></section>'
              '<p id="outside">Keep outside copy.</p></body></html>')

    async def skip_rendering(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.generator.check_local_rendering', skip_rendering)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            assert 'UEE_TEXT_' in payload['targets'][0]['html']
            return SimpleNamespace(
                content=(
                    '<div data-uee-edit-fragments="true"><section id="overview" style="display:grid;grid-template-columns:1fr 2fr">'
                    f'<h2 id="overview-title">{model_copy}</h2>'
                    '<p id="overview-copy">Generated replacement copy.</p>'
                    '</section></div>'
                ),
                response_metadata={},
            )

    args = {
        'task_type': 'modify', 'requirements': '重新排版 Product Overview，原文字句保持不变。',
        'target_selector': '#overview', 'layout_target_selector': '#overview',
        'layout_requirements': '调整标题和正文层级。', 'scoped_layout_after': True,
        '_local_range_relayout': True, 'text_edits': [], 'style_changes': {}, 'style_rules': [],
    }

    result = await QwenGenerator(Model())(source, args, {'viewport_width': 640})

    doc = parse(result)
    assert doc.select_one('#overview-title').get_text(strip=True) == 'Product Overview'
    assert doc.select_one('#overview-copy').get_text(strip=True) == 'Original overview copy.'
    assert doc.select_one('#outside').get_text(strip=True) == 'Keep outside copy.'
    report = validate_document(
        source, result, 'modify', '#overview', allow_text_reordering=True, allow_target_layout=True,
    )
    assert report['valid'], report['errors']


@pytest.mark.asyncio
async def test_expansion_generates_only_the_authorized_fragment():
    source = SOURCE.replace('<p>Reliable', '<p id="intro">Reliable')
    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            assert 'source_html' not in payload
            return SimpleNamespace(content='<div data-uee-edit-fragments="true"><p id="intro">Reliable &amp; efficient. More detail.</p></div>', response_metadata={})
    args = {'task_type': 'describe', 'target_selector': '#intro', 'requirements': '扩写介绍',
            'product_info': {}, 'user_context': []}
    result = await QwenGenerator(Model())(source, args, {'viewport_width': 640})
    assert validate_description(source, result, '#intro')['valid']
    assert 'More detail.' in result


def test_expansion_payload_includes_current_document_facts_outside_target():
    from backend.local_edit import local_payload
    source = ('<html><head></head><body><h2>Quotation</h2>'
              '<p>Please share the required flow rate and total head.</p>'
              '<div><h2>Request a Quote</h2><p id="quote">Tell us about your project.</p></div>'
              '</body></html>')
    args = {'task_type': 'describe', 'target_selector': '#quote', 'requirements': '扩写 Request a Quote 的说明',
            'text_edits': [], 'style_changes': {}, 'style_only': False}

    payload = local_payload(source, args, {'viewport_width': 1920})

    assert 'required flow rate and total head' in payload['document_context']


@pytest.mark.asyncio
async def test_fragment_with_unrequested_siblings_or_scripts_is_rejected():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content='<div data-uee-edit-fragments="true"><h1 id="title">Industrial Pump</h1><script>alert(1)</script></div>', response_metadata={})
    args = {'task_type': 'modify', 'target_selector': '#title', 'requirements': '调整标题',
            'style_changes': {}, 'text_edits': [], 'style_only': False}
    with pytest.raises(ValueError):
        await QwenGenerator(Model())(SOURCE, args, {'viewport_width': 640})


def test_style_equivalence_does_not_authorize_a_different_value():
    from backend.local_edit import style_maps_agree
    assert style_maps_agree({'color': '#0000ff'}, {'color': 'blue'})
    assert not style_maps_agree({'color': 'red'}, {'color': 'blue'})
    assert not style_maps_agree({'color': 'blue', 'font-size': '24px'}, {'color': 'blue'})


@pytest.mark.asyncio
async def test_invalid_css_value_is_not_applied_even_if_it_parses():
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('no model')
    args = {'task_type': 'modify', 'target_selector': '#title', 'requirements': '标题颜色',
            'style_changes': {'color': 'not-a-real-color'}, 'text_edits': [], 'style_only': True}
    with pytest.raises(ValueError, match='无法正确显示'):
        await QwenGenerator(NeverModel())(SOURCE, args, {'viewport_width': 640})


@pytest.mark.asyncio
async def test_program_style_changes_nested_anchor_override_and_preserves_other_styles():
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('no model')
    source = SOURCE.replace('Industrial Pump', '<a href="https://example.com/title">Industrial Pump</a>')
    args = {'task_type': 'modify', 'target_selector': '#title', 'requirements': '标题改红色',
            'style_changes': {'color': 'red'}, 'text_edits': [], 'style_only': True}
    result = await QwenGenerator(NeverModel())(source, args, {'viewport_width': 640})
    assert validate_document(source, result, 'modify', '#title', [], args['style_changes'])['valid']
    assert 'color:red' in parse(result).select_one('#title a')['style']


@pytest.mark.asyncio
async def test_multiple_program_style_rules_apply_per_selector_without_model():
    from backend.local_edit import apply_style_rules
    source = '<html><head></head><body><section><h1>Product</h1><h2>Overview</h2><p>Body.</p></section></body></html>'

    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('combined style rules must not call the HTML model')

    rules = [
        {'selector': 'h1', 'style_changes': {'color': 'green'}},
        {'selector': 'h2', 'style_changes': {'color': 'black'}},
    ]
    result = await QwenGenerator(NeverModel())(source, {
        'task_type': 'modify', 'requirements': '第一个标题绿，其他标题黑',
        'style_only': True, 'style_rules': rules, 'style_changes': {},
        'text_edits': [],
    }, {'viewport_width': 640})
    headings = parse(result).select('h1,h2')
    assert headings[0]['style'].endswith('color:green;')
    assert headings[1]['style'].endswith('color:black;')
    assert parse(result).p.get('style') is None
    report = validate_document(source, result, 'modify', style_rules=rules)
    assert report['valid'], report['errors']


def test_style_rule_validation_allows_ordered_overrides_but_rejects_unmatched_rules():
    from backend.validation import validate_style_rules
    html = '<html><head></head><body><section><h1>Title</h1><span>Text</span></section></body></html>'
    overlapping = [
        {'selector': 'section', 'style_changes': {'color': 'green'}},
        {'selector': 'h1', 'style_changes': {'color': 'black'}},
    ]
    assert validate_style_rules(html, overlapping) == overlapping
    with pytest.raises(ValueError, match='不存在'):
        validate_style_rules(html, [{'selector': 'h2', 'style_changes': {'color': 'black'}}])


@pytest.mark.asyncio
async def test_local_modification_that_newly_hides_content_is_rejected():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content='<div data-uee-edit-fragments="true"><h1 id="title" style="display:none">Industrial Pump</h1></div>', response_metadata={})
    args = {'task_type': 'modify', 'target_selector': '#title', 'requirements': '修改标题',
            'style_changes': {}, 'text_edits': [], 'style_only': False}
    with pytest.raises(ValueError, match='隐藏'):
        await QwenGenerator(Model())(SOURCE, args, {'viewport_width': 640})


def test_agent_contract_does_not_silently_default_an_existing_copy_scope():
    from backend.agent_contract import GenerateArgs

    proposal = GenerateArgs(task_type='describe', requirements='改写当前内容')

    assert proposal.content_scope is None


def test_image_operation_contract_allows_multi_asset_edits():
    from backend.agent_contract import GenerateArgs

    images = [{'src': f'/uploads/{index}.png'} for index in range(4)]
    proposal = GenerateArgs(
        task_type='modify', requirements='插入四张图片', image_insertions=images,
    )

    assert len(proposal.image_insertions) == 4


def test_local_output_protocol_is_html_and_preserves_non_target_document():
    from backend.local_edit import merge_fragments

    source = '<html><body><h1 id="title">Old</h1><p id="keep">Keep exactly</p></body></html>'
    args = {'task_type': 'modify', 'target_selector': '#title'}
    response = '<div data-uee-edit-fragments="true"><h1 id="title">New</h1></div>'

    result = merge_fragments(source, args, response, 1)

    assert '<h1 id="title">New</h1>' in result
    assert '<p id="keep">Keep exactly</p>' in result


def test_local_payload_carries_canonical_task_context_to_the_edit_model():
    from backend.local_edit import local_payload

    context = {
        'original_request': '把第一个模块的排版做得更清楚',
        'clarifications': [{'question': '标题是否包括在内？', 'answer': '包括'}],
        'revisions': [],
        'confirmed_operation': {'task_type': 'relayout'},
    }
    payload = local_payload(
        '<html><body><section id="module"><h2>Overview</h2><p>Copy</p></section>'
        '<section><h2>Other</h2><p>Keep</p></section></body></html>',
        {'task_type': 'modify', 'requirements': '调整模块内排版', 'target_selector': '#module',
         'scoped_layout_after': True, 'task_context': context},
        {},
    )

    assert payload['task_context'] == context


@pytest.mark.asyncio
async def test_combined_text_style_and_multiple_image_actions_use_one_programmatic_path():
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('明确的替换、样式和图片操作应组合后程序执行')

    source = ('<html><body><section><h2 id="title">Overview</h2>'
              '<p id="copy">Old introduction.</p>'
              '<img id="replace" src="https://example.com/old.jpg" alt="old">'
              '<img id="delete" src="https://example.com/remove.jpg" alt="remove">'
              '<p id="keep">Keep this paragraph.</p></section></body></html>')
    args = {
        'task_type': 'modify',
        'requirements': '替换介绍、标题改蓝，替换一张图并删除另一张图，同时插入新图。',
        'target_selector': '#copy',
        'text_edits': [{'old': 'Old introduction.', 'new': 'Updated introduction.'}],
        'style_changes': {},
        'style_rules': [{'selector': '#title', 'style_changes': {'color': 'blue'}}],
        'image_intent': 'mixed',
        'image_replacements': [{'selector': '#replace', 'src': '/uploads/' + 'a' * 32 + '.png'}],
        'image_insertions': [{'src': '/uploads/' + 'b' * 32 + '.png', 'alt': ''}],
        'image_deletions': [{'selector': '#delete'}],
    }

    result = await QwenGenerator(NeverModel())(source, args, {'viewport_width': 640})

    doc = parse(result)
    assert doc.select_one('#copy').get_text() == 'Updated introduction.'
    assert doc.select_one('#title')['style'].endswith('color:blue;')
    assert doc.select_one('#replace')['src'] == args['image_replacements'][0]['src']
    assert doc.select_one('#delete') is None
    # The insertion is anchored after #copy, so it appears before the later
    # existing image. Replacing a source preserves the existing image order.
    assert [image['src'] for image in doc.find_all('img')] == [
        args['image_insertions'][0]['src'], args['image_replacements'][0]['src']]
    assert doc.select_one('#keep').get_text() == 'Keep this paragraph.'
    report = validate_document(
        source, result, 'modify', '#copy', args['text_edits'], {}, args['style_rules'],
        image_replacements=args['image_replacements'],
        image_insertions=args['image_insertions'],
        image_deletions=args['image_deletions'],
    )
    assert report['valid'], report['errors']


def test_image_validation_has_no_arbitrary_three_asset_limit():
    from backend.validation import validate_image_replacements, validate_image_deletions

    images = ''.join(
        f'<img id="image-{index}" src="https://example.com/{index}.jpg">'
        for index in range(5)
    )
    source = f'<html><body><section>{images}</section></body></html>'
    replacements = [
        {'selector': f'#image-{index}', 'src': f'https://example.com/new-{index}.jpg'}
        for index in range(5)
    ]
    deletions = [{'selector': f'#image-{index}'} for index in range(5)]

    validate_image_replacements(source, replacements)
    validate_image_deletions(source, deletions)
