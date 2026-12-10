import json
from types import SimpleNamespace

import pytest

from backend.generator import COMPLETION_REVIEW_PROMPT, QwenGenerator, _review_outline, check_local_rendering
from backend.layout_check import LayoutValidationError, SoftValidationError
from backend.prompting import load_prompt
from backend.tests.test_validation import SOURCE
from backend.validation import parse, validate_document, validate_description


@pytest.mark.asyncio
async def test_local_rendering_formats_structured_clipping_diagnostics(monkeypatch):
    async def structured_report(*args, **kwargs):
        return {
            'before': {'clippedText': []},
            'after': {'clippedText': [{
                'text': 'FAQ answer text',
                'node': 'section > details > p',
                'clippingAncestor': 'section',
            }]},
        }

    monkeypatch.setattr('backend.generator.check_layout', structured_report)

    with pytest.raises(SoftValidationError) as exc:
        await check_local_rendering('<html>source</html>', '<html>candidate</html>', 390)

    assert 'FAQ answer text' in str(exc.value)
    assert 'section > details > p' in str(exc.value)


@pytest.mark.asyncio
async def test_completion_review_uses_only_the_plan_the_user_saw():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            self.system = messages[0].content
            self.payload = json.loads(messages[1].content)
            return SimpleNamespace(content='{"complete":true,"issues":[]}')

    model = Model()
    args = {
        'task_type': 'describe',
        'requirements': '按参考图调整特点模块风格。',
        'execution_plan': '把特点改为三张深色卡片，每张带一个顶部小标签和浅灰要点列表。',
        'content_requirements': '标签示例：01 / DURABILITY。',
        'layout_requirements': '顶部标签必须使用小号大写字母。',
    }

    await QwenGenerator(model)._verify_task_completion(
        '<html><body><p>Before</p></body></html>',
        '<html><body><article><small>01 Durability</small><p>Point</p></article></body></html>',
        args,
    )

    assert model.payload['confirmed_operation'] == {
        'task_type': 'describe',
        'requirements': args['requirements'],
        'execution_plan': args['execution_plan'],
        'programmatically_verified_operations': [],
    }
    assert model.payload['deterministic_validation'] is None
    assert '未展示的参数' in model.system


@pytest.mark.asyncio
async def test_completion_review_treats_minor_differences_as_warnings_and_retries_only_blockers():
    class Model:
        content = '{"complete":false,"blocking_issues":[],"warnings":["卡片阴影略弱"]}'
        async def ainvoke(self, messages, **kwargs):
            self.system = messages[0].content
            return SimpleNamespace(content=self.content)

    model = Model()
    generator = QwenGenerator(model)
    source = '<html><body><p>Before</p></body></html>'
    candidate = '<html><body><p>After</p></body></html>'
    args = {'task_type': 'relayout', 'requirements': '重排页面',
            'execution_plan': '调整卡片布局。'}
    await generator._verify_task_completion(source, candidate, args)
    assert 'warnings' in model.system
    assert 'blocking_issues' in model.system

    model.content = '{"complete":false,"blocking_issues":["主要内容没有重排"],"warnings":[]}'
    with pytest.raises(SoftValidationError, match='主要内容没有重排'):
        await generator._verify_task_completion(source, candidate, args)
    await generator._verify_task_completion(
        source, candidate, args, repair={'_soft_validation_attempted': True})


@pytest.mark.asyncio
async def test_completion_review_receives_authorized_image_operations_and_validated_result():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            self.system = messages[0].content
            self.payload = json.loads(messages[1].content)
            return SimpleNamespace(content='{"complete":true,"issues":[]}')

    model = Model()
    args = {
        'task_type': 'relayout',
        'requirements': '插入新图并替换第一张现有图片，其他图片保留。',
        'execution_plan': '在第二段后插入新图，并把第一张图替换成安装图。',
        'layout_requirements': 'Keep the original paragraph order.',
        'image_replacements': [{'selector': 'img:first-of-type',
                                'src': '/uploads/install.png', 'alt': None}],
        'image_insertions': [{'src': '/uploads/pump.png', 'alt': ''}],
        'image_deletions': [],
        'image_target_selector': 'p:nth-of-type(2)',
    }

    await QwenGenerator(model)._verify_task_completion(
        '<html><body><p>Intro</p><img src="/uploads/old.png" alt="Product">'
        '<p>Details</p></body></html>',
        '<html><body><p>Intro</p><img src="/uploads/install.png" alt="Product">'
        '<p>Details</p><img src="/uploads/pump.png" alt=""></body></html>',
        args,
        validation_report={'valid': True, 'errors': [], 'warnings': []},
    )

    operation = model.payload['confirmed_operation']
    assert operation['execution_plan'] == args['execution_plan']
    assert operation['requirements'] == args['requirements']
    assert operation['programmatically_verified_operations'] == [
        'image_insertions', 'image_replacements',
    ]
    assert 'layout_requirements' not in json.dumps(model.payload)
    assert model.payload['deterministic_validation'] == {
        'valid': True,
        'errors': [],
        'verified_operation_types': ['image_insertions', 'image_replacements'],
    }
    assert '/uploads/install.png' not in json.dumps(model.payload)
    assert '/uploads/pump.png' not in json.dumps(model.payload)
    assert '图片和链接的实际地址' in model.system


@pytest.mark.asyncio
async def test_completion_review_uses_confirmed_contract_not_hidden_layout_guidance():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            self.system = messages[0].content
            self.payload = json.loads(messages[1].content)
            return SimpleNamespace(content='{"complete":true,"issues":[]}')

    model = Model()
    source = ('<html><body><main><p>Overview</p><img src="/uploads/source-opaque.png" alt="Product">'
              '<p>Details</p></main></body></html>')
    candidate = ('<html><body><main><p>Overview</p><img src="/uploads/replacement-opaque.png" alt="Product">'
                 '<p>Details</p><img src="/uploads/inserted-opaque.png" alt=""></main></body></html>')
    args = {
        'task_type': 'relayout',
        'requirements': 'Apply the reference style, insert the uploaded image, and replace the first product image.',
        'execution_plan': 'Use the reference dark-card style, insert the pump image, and replace the first image.',
        'layout_requirements': 'Use a dark-card style, add orange heading rails, and apply card shadows.',
        'image_replacements': [{'selector': 'img:first-of-type',
                                'src': '/uploads/replacement-opaque.png', 'alt': None}],
        'image_insertions': [{'src': '/uploads/inserted-opaque.png', 'alt': ''}],
        'image_deletions': [],
        'image_target_selector': 'p:nth-of-type(2)',
    }

    await QwenGenerator(model)._verify_task_completion(
        source, candidate, args,
        validation_report={'valid': True, 'errors': [], 'warnings': []},
    )

    operation = model.payload['confirmed_operation']
    assert operation == {
        'task_type': 'relayout',
        'requirements': args['requirements'],
        'execution_plan': args['execution_plan'],
        'programmatically_verified_operations': [
            'image_insertions', 'image_replacements',
        ],
    }
    assert 'orange heading rails' not in json.dumps(model.payload)
    assert 'card shadows' not in json.dumps(model.payload)
    assert 'source-opaque.png' not in json.dumps(model.payload)
    assert 'replacement-opaque.png' not in json.dumps(model.payload)
    assert 'inserted-opaque.png' not in json.dumps(model.payload)
    assert model.payload['deterministic_validation']['verified_operation_types'] == [
        'image_insertions', 'image_replacements',
    ]


@pytest.mark.asyncio
async def test_completion_review_keeps_original_request_for_a_stage_with_specialized_requirements():
    class Model:
        async def ainvoke(self, messages, **kwargs):
            self.payload = json.loads(messages[1].content)
            return SimpleNamespace(content='{"complete":true,"issues":[]}')

    model = Model()
    args = {
        'task_type': 'relayout',
        'requirements': 'Arrange the existing modules in a clearer visual hierarchy.',
        'execution_plan': 'Arrange the page around the product image and key specifications.',
        'layout_requirements': 'Arrange the existing modules in a clearer visual hierarchy.',
        '_confirmed_requirements': 'Reorganize the complete page and preserve all existing product copy.',
        '_confirmed_execution_plan': 'Reorganize the page while keeping all existing product copy unchanged.',
    }

    await QwenGenerator(model)._verify_task_completion(
        '<html><body><p>Source</p></body></html>',
        '<html><body><p>Source</p></body></html>',
        args,
        validation_report={'valid': True, 'errors': [], 'warnings': []},
    )

    assert model.payload['confirmed_operation']['requirements'] == args['_confirmed_requirements']
    assert model.payload['confirmed_operation']['execution_plan'] == args['_confirmed_execution_plan']
    assert 'Arrange the existing modules' not in json.dumps(model.payload)


def test_completion_review_outline_keeps_media_position_but_hides_resource_identity():
    outline = _review_outline(
        '<html><body><a href="mailto:sales@example.com">Contact Sales</a>'
        '<img src="/uploads/pump.png" alt="Pump"></body></html>'
    )

    assert '<a> Contact Sales' in outline
    assert '<img>' in outline
    assert 'mailto:sales@example.com' not in outline
    assert '/uploads/pump.png' not in outline
    assert 'alt="Pump"' not in outline


@pytest.mark.asyncio
async def test_description_retry_receives_the_failed_candidate_and_error_feedback():
    source = '<html><body><h1>Original title</h1><p>Original copy.</p></body></html>'
    candidate = '<html><body><h1>Revised title</h1><p>Revised copy.</p></body></html>'
    failed_candidate = ('<html><body><h1>Draft title</h1>'
                       '<p>Draft contains an unsupported claim.</p></body></html>')

    class Model:
        async def ainvoke(self, messages, **kwargs):
            self.payload = json.loads(messages[1].content)
            return SimpleNamespace(content=candidate, response_metadata={})

    model = Model()
    result = await QwenGenerator(model)(source, {
        'task_type': 'describe', 'requirements': 'Rewrite the full description',
        'content_scope': 'whole_page', 'target_selector': 'body',
    }, {
        'viewport_width': 1440, 'responsive_widths': [390],
        'previous_candidate': failed_candidate,
        'previous_errors': ['Remove the unsupported claim.'],
    })

    assert str(parse(result).body) == str(parse(candidate).body)
    assert model.payload['previous_candidate_html'] == failed_candidate
    assert model.payload['previous_errors'] == ['Remove the unsupported claim.']
    assert 'previous_candidate_html' in load_prompt('description')


@pytest.mark.asyncio
async def test_modify_cannot_silently_enter_ai_copy_generation_path():
    class Model:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('conflicting task type must be rejected before model invocation')

    with pytest.raises(ValueError, match='必须使用 describe'):
        await QwenGenerator(Model())('<html><body><p id="copy">Existing.</p></body></html>', {
            'task_type': 'modify', 'requirements': '扩写段落',
            'content_requirements': '补充适用价值', 'target_selector': '#copy',
        }, {})


def model_response(payload, *, color='#1e3a8a'):
    html = payload['source_html'].replace('<article>', '<article style="padding:24px">')
    html = html.replace('<h1 ', f'<h1 style="color:{color}" ')
    return SimpleNamespace(content=html, response_metadata={})


@pytest.mark.asyncio
async def test_relayout_retry_receives_failed_draft_but_keeps_original_source_authoritative(monkeypatch):
    async def measure(source, candidate, width):
        if source == candidate:
            return {'before': {'width': width, 'anchors': [{'key': 'title', 'x': 24}]}}
        return {'valid': True, 'after': {'overflow': False}, 'meaningfulCompositionChange': True}
    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        payloads = []
        systems = []
        review_payloads = []
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            if messages[0].content == COMPLETION_REVIEW_PROMPT:
                self.review_payloads.append(payload)
                return SimpleNamespace(content='{"complete":true,"issues":[]}')
            self.payloads.append(payload)
            self.systems.append(messages[0].content)
            return model_response(payload)

    model = Model()
    repair = {'viewport_width': 595, 'previous_candidate': '<html>bad output</html>',
              'previous_errors': ['layout unchanged']}
    request = '保留原文，按产品主图和参数信息重新组织页面。'
    plan = '围绕主图构建首屏，参数信息分区展示并保持原文。'
    result = await QwenGenerator(model)(SOURCE, {
        'task_type': 'relayout', 'requirements': request, 'execution_plan': plan,
    }, repair)
    assert validate_document(SOURCE, result, 'relayout')['valid']
    assert len(model.payloads) == 1
    assert len(model.review_payloads) == 1
    assert model.systems == [load_prompt('html')]
    payload = model.payloads[0]
    assert payload['task']['requirements'] == request
    assert payload['task']['execution_plan'] == plan
    assert 'task.execution_plan' in model.systems[0]
    assert payload['previous_candidate_html'] == '<html>bad output</html>'
    assert payload['previous_errors'] == ['layout unchanged']
    assert payload['previous_layout_reference']['anchors'][0]['x'] == 24
    assert 'UEE_TEXT_' in payload['source_html']
    assert 'UEE_MEDIA_' in payload['source_html']
    assert repair['previous_candidate'] == '<html>bad output</html>'


@pytest.mark.asyncio
async def test_relayout_restores_original_table_rows_when_model_swaps_cells(monkeypatch):
    async def measure(source, candidate, width):
        if source == candidate:
            return {'before': {}}
        return {'valid': True, 'after': {'overflow': False}, 'meaningfulCompositionChange': True}
    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            candidate = model_response(payload).content
            label = next(token for token, value in payload['content_reference'].items() if value == 'Power')
            value = next(token for token, text in payload['content_reference'].items() if text == '750 W')
            candidate = candidate.replace(label, '__SWAP__').replace(value, label).replace('__SWAP__', value)
            candidate = candidate.replace('<table>', '<table style="border-collapse:collapse">')
            return SimpleNamespace(content=candidate, response_metadata={})

    result = await QwenGenerator(Model())(SOURCE, {'task_type': 'relayout'}, {'viewport_width': 640})
    assert validate_document(SOURCE, result, 'relayout')['valid']
    rows = [[cell.get_text(strip=True) for cell in row.find_all(['th', 'td'], recursive=False)]
            for row in parse(result).find_all('tr')]
    assert rows == [['Power', '750 W']]
    assert 'border-collapse:collapse' in parse(result).table.get('style')


@pytest.mark.asyncio
async def test_relayout_repairs_a_heading_placeholder_moved_into_body_copy(monkeypatch):
    async def measure(source, candidate, width):
        if source == candidate:
            return {'before': {'width': width}}
        return {'valid': True, 'after': {'overflow': False},
                'meaningfulCompositionChange': False}
    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            title = next(token for token, text in payload['content_reference'].items()
                         if text == 'Feature title')
            description = next(token for token, text in payload['content_reference'].items()
                               if text == 'Description text.')
            return SimpleNamespace(
                content=(f'<html><body><section><h3 style="color:#174ea6"></h3>'
                         f'<p style="margin-top:1rem">{description} {title}</p>'
                         '</section></body></html>'),
                response_metadata={},
            )

    source = ('<html><body><section><h3>Feature title</h3>'
              '<p>Description text.</p></section></body></html>')
    result = await QwenGenerator(Model())(source, {'task_type': 'relayout'},
                                          {'viewport_width': 1920})

    doc = parse(result)
    assert doc.select_one('h3').get_text(strip=True) == 'Feature title'
    assert doc.select_one('p').get_text(' ', strip=True) == 'Description text.'
    assert validate_document(source, result, 'relayout')['valid']


@pytest.mark.asyncio
async def test_next_relayout_receives_previous_visual_reference(monkeypatch):
    async def measure(source, candidate, width):
        if source == candidate:
            return {'before': {}}
        return {'valid': True, 'after': {'overflow': False}, 'meaningfulCompositionChange': True}
    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        payloads = []
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            self.payloads.append(payload)
            return model_response(payload, color='#123456' if len(self.payloads) == 1 else '#654321')

    model = Model()
    generator = QwenGenerator(model)
    source = SOURCE.replace('color:black', 'color:#abcdef')
    first = await generator(source, {'task_type': 'relayout'}, {'viewport_width': 640})
    await generator(first, {'task_type': 'relayout'}, {'viewport_width': 640})
    assert len(model.payloads) == 2
    assert '#abcdef' in model.payloads[0]['previous_design']['colors']
    assert '#123456' in model.payloads[1]['previous_design']['colors']


@pytest.mark.asyncio
async def test_relayout_context_includes_measurement_at_actual_container_width(monkeypatch):
    measured_widths = []

    async def measure(source, candidate, width):
        measured_widths.append(width)
        before = {'width': width, 'anchors': [{'key': 'H1:title', 'x': width * .1, 'w': width * .8}]}
        if source == candidate:
            return {'before': before}
        return {'valid': True, 'after': {'overflow': False}, 'meaningfulCompositionChange': True}
    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            self.payload = json.loads(messages[1].content)
            return model_response(self.payload)

    model = Model()
    result = await QwenGenerator(model)(SOURCE, {'task_type': 'relayout'}, {
        'viewport_width': 1920, 'responsive_widths': [390, 640],
    })
    assert validate_document(SOURCE, result, 'relayout')['valid']
    assert model.payload['actual_container_width'] == 640
    assert model.payload['actual_container_layout_reference']['width'] == 640
    assert model.payload['task']['layout_change_required'] is False
    assert 640 in measured_widths and 1920 in measured_widths


@pytest.mark.asyncio
async def test_visual_style_only_may_keep_composition_but_explicit_relayout_must_change_it(monkeypatch):
    async def measure(source, candidate, width):
        if source == candidate:
            return {'before': {}}
        return {'valid': True, 'after': {'overflow': False}, 'meaningfulCompositionChange': False}
    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            return model_response(json.loads(messages[1].content))

    generator = QwenGenerator(Model())
    result = await generator(SOURCE, {'task_type': 'relayout',
                                      'requirements': '只调整视觉风格，保持布局不变'}, {'viewport_width': 640})
    assert validate_document(SOURCE, result, 'relayout')['valid']
    with pytest.raises(LayoutValidationError, match='整体构图'):
        await generator(SOURCE, {'task_type': 'relayout',
                                 'requirements': '重新排版并改变整体布局'}, {'viewport_width': 640})


@pytest.mark.asyncio
async def test_local_modification_does_not_invoke_relayout_prompt():
    class Model:
        calls = 0
        async def ainvoke(self, messages, **kwargs):
            self.calls += 1
            self.system = messages[0].content
            assert 'style_reference' not in json.loads(messages[1].content)
            return SimpleNamespace(content=(
                '<div data-uee-edit-fragments="true">'
                '<h1 id="title" style="color:blue">Industrial Pump</h1>'
                '</div>'), response_metadata={})
    model = Model()
    result = await QwenGenerator(model)(SOURCE, {'task_type': 'modify', 'target_selector': '#title',
                                                  'style_changes': {}, 'text_edits': []}, {})
    assert 'color:blue' in result and model.calls == 1
    assert model.system == load_prompt('local')


@pytest.mark.asyncio
async def test_scoped_reference_relayout_keeps_reference_role_and_applies_only_authorized_insertions(monkeypatch):
    from backend.generator import QwenGenerator
    from backend.validation import parse

    image_url = '/uploads/' + 'd' * 32 + '.png'
    source = ('<html><head></head><body><section data-uee-local-range="active">'
              '<h2 id="feature-title">Features</h2><p id="feature-copy">Durable construction.</p>'
              '</section><section id="specs"><h2>Specifications</h2><p>Voltage: Configurable</p></section>'
              '</body></html>')

    class Model:
        async def ainvoke(self, messages, **kwargs):
            import re
            payload = json.loads(messages[1].content)
            assert payload['reference_images'][0]['visual_notes'] == 'Three balanced dark columns.'
            tokens = re.findall(
                r'UEE_TEXT_[0-9a-f]+_\d+_END', payload['targets'][0]['html'])
            assert len(tokens) == 2
            return SimpleNamespace(content=(
                '<div data-uee-edit-fragments="true">'
                '<section data-uee-local-range="active" style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px">'
                f'<h2 id="feature-title">{tokens[0]}</h2><p id="feature-copy">{tokens[1]}</p>'
                '</section></div>'), response_metadata={})

    async def no_render(*_args, **_kwargs):
        return None

    scoped_targets = []

    async def scoped_layout(_source, _candidate, _width, selector=''):
        scoped_targets.append(selector)
        return {
            'before': {'scopedLayout': {'found': True}},
            'after': {'scopedLayout': {'found': True}},
            'scopedMeaningfulCompositionChange': True,
        }

    monkeypatch.setattr('backend.generator.check_local_rendering', no_render)
    monkeypatch.setattr('backend.generator.check_layout', scoped_layout)
    args = {
        'task_type': 'modify',
        'requirements': '参考图片把指定区域调整为三栏，并在区域内插入产品图片。',
        'target_selector': 'section[data-uee-local-range="active"]',
        'image_target_selector': 'section[data-uee-local-range="active"]',
        'image_intent': 'mixed',
        'image_insertions': [{'src': image_url, 'alt': ''}],
        'reference_images': [{'name': 'layout.png', 'visual_notes': 'Three balanced dark columns.'}],
        'scoped_layout_after': True,
        '_local_range_relayout': True,
        '_defer_completion_review': True,
    }

    result = await QwenGenerator(Model())(source, args, {'viewport_width': 640})
    doc = parse(result)

    assert doc.select_one('[data-uee-local-range="active"] img')['src'] == image_url
    assert doc.select_one('#specs').get_text(' ', strip=True) == 'Specifications Voltage: Configurable'
    assert 'grid-template-columns' in doc.select_one('[data-uee-local-range="active"]')['style']
    assert scoped_targets == ['section[data-uee-local-range="active"]']


@pytest.mark.asyncio
async def test_exact_authorized_text_replacement_does_not_call_qwen(monkeypatch):
    async def no_render(*args):
        return None
    monkeypatch.setattr('backend.generator.check_local_rendering', no_render)
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('exact replacement should use deterministic code')
    args = {'task_type': 'modify', 'requirements': '把 Reliable 改为 Dependable',
            'target_selector': 'p', 'text_edits': [{'old': 'Reliable', 'new': 'Dependable'}],
            'style_changes': {}, 'style_rules': [], 'style_only': False}
    result = await QwenGenerator(NeverModel())(SOURCE, args, {'viewport_width': 640})
    assert '<p>Dependable &amp; efficient.</p>' in result
    assert validate_document(SOURCE, result, 'modify', 'p', args['text_edits'])['valid']


@pytest.mark.asyncio
async def test_exact_text_and_style_change_are_both_programmatic(monkeypatch):
    async def no_render(*args):
        return None
    monkeypatch.setattr('backend.generator.check_local_rendering', no_render)
    monkeypatch.setattr('backend.generator.check_rendered_styles', no_render)
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('exact text and style should use deterministic code')
    args = {'task_type': 'modify', 'requirements': '把标题改为蓝色并替换标题',
            'target_selector': '#title', 'text_edits': [{'old': 'Industrial Pump', 'new': 'Industrial Pump X'}],
            'style_changes': {'color': '#0000ff'}, 'style_rules': [], 'style_only': False}
    result = await QwenGenerator(NeverModel())(SOURCE, args, {'viewport_width': 640})
    assert 'color:#0000ff' in parse(result).select_one('#title')['style']
    assert parse(result).select_one('#title').get_text(strip=True) == 'Industrial Pump X'
    assert validate_document(SOURCE, result, 'modify', '#title', args['text_edits'], args['style_changes'])['valid']


@pytest.mark.asyncio
async def test_image_replacement_is_applied_by_program_without_model():
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('simple image replacement must not call Qwen HTML generation')
    replacement = {'selector': 'img[alt="Pump"]', 'src': 'https://cdn.example.com/new-pump.webp'}
    args = {'task_type': 'modify', 'requirements': '替换产品图片', 'target_selector': replacement['selector'],
            'image_replacements': [replacement], 'text_edits': [], 'style_changes': {}, 'style_rules': []}
    result = await QwenGenerator(NeverModel())(SOURCE, args, {'viewport_width': 640})
    assert parse(result).select_one('img')['src'] == replacement['src']
    assert parse(result).select_one('img')['alt'] == 'Pump'
    assert validate_document(SOURCE, result, 'modify', replacement['selector'], image_replacements=[replacement])['valid']


@pytest.mark.asyncio
async def test_combined_expansion_and_relayout_allows_layout_inside_confirmed_target():
    source = ('<html><head></head><body><div><p id="quote" style="color:#536171">'
              'Tell us about your project.</p><p>Other copy.</p></div></body></html>')
    class Model:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content=(
                '<div data-uee-edit-fragments="true">'
                '<p id="quote" style="color:#536171;display:flex;gap:16px">'
                '<span style="flex:1">Tell us about your project. Please provide the flow rate and total head.</span>'
                '<span style="flex:1;background:#fff;color:#333">Flow rate; total head.</span>'
                '</p></div>'), response_metadata={})
    args = {'task_type': 'describe', 'target_selector': '#quote',
            'requirements': '扩写采购说明，同时将模块改为左右并列布局', 'relayout_after': True,
            'product_info': {}, 'user_context': ['页面已有 flow rate 和 total head 字段'],
            'text_edits': [], 'style_changes': {}, 'style_rules': [], 'image_replacements': []}

    result = await QwenGenerator(Model())(source, args, {'viewport_width': 1920})

    report = validate_description(source, result, '#quote', preserve_target_copy=True,
                                  allow_target_layout=True)
    assert report['valid'], report['errors']
    assert 'display:flex' in parse(result).select_one('#quote').get('style', '')
    assert 'Other copy.' in result
