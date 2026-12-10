import json

import pytest
from langchain_core.messages import AIMessage

from backend.service import DemoService
from backend.tests.test_workflow import ScriptedModel, events
from pydantic import Field


def test_confirmation_summaries_are_short_plain_language_and_style_fallback_hides_selectors():
    from backend.service import confirmation_summary, programmatic_style_summary

    assert confirmation_summary('使用 <div> 并通过 CSS 左对齐') == ''
    assert confirmation_summary('方案' * 61) == '方案' * 61
    assert confirmation_summary('把 Key Features 改为三列深色卡片，保留现有文案和其他模块。')

    source = '<html><head></head><body><table><thead><tr><th style="background:#12345a;color:#fff">Name</th></tr></thead></table></body></html>'
    summary = programmatic_style_summary(source, [{
        'selector': 'th', 'style_changes': {'background-color': '#12345a', 'color': '#ffffff'},
    }])
    assert summary == '将参数表表头背景色调整为深蓝色、文字颜色调整为白色，其他内容保持不变。'
    shorthand_summary = programmatic_style_summary(source, [{
        'selector': 'th', 'style_changes': {'background': '#003366', 'color': '#ffffff'},
    }])
    assert shorthand_summary == '将参数表表头背景色调整为深蓝色、文字颜色调整为白色，其他内容保持不变。'
    assert not any(token in summary for token in ('th', '#12345a', 'background-color', 'selector'))
    long_summary = programmatic_style_summary('<html><body><h1>Title</h1><p>Body</p></body></html>', [
        {'selector': 'h1', 'style_changes': {'color': 'blue', 'font-size': '22px'}},
        {'selector': 'p', 'style_changes': {'color': 'black', 'font-size': '18px'}},
        {'selector': 'body', 'style_changes': {'background-color': '#ffffff'}},
    ])
    assert len(long_summary) <= 60


@pytest.mark.asyncio
async def test_fallback_confirmation_summary_becomes_the_execution_contract():
    source = '<html><body><h1>Title</h1><p>Copy</p></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '保留当前构图，只优化视觉样式。',
        'layout_change_required': False, 'target_selector': 'body',
    }, 'id': 'fallback-plan', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))

    result = await events(service.message(service.create_session(),
                                          '保留当前构图，只优化视觉样式。', source, 0))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')

    assert operation['execution_plan'] == operation['summary']
    assert '保留现有构图' in operation['execution_plan']


def test_color_summary_names_orange_values_correctly():
    from backend.service import programmatic_style_summary, style_value_label

    assert style_value_label('background-color', '#e67e22') == '橙色'
    assert style_value_label('background-color', 'orange') == '橙色'
    summary = programmatic_style_summary('<html><body><table><th>Model</th></table></body></html>', [{
        'selector': 'th', 'style_changes': {'background-color': '#e67e22', 'color': '#ffffff'},
    }])
    assert '背景色调整为橙色' in summary
    assert '红色' not in summary


@pytest.mark.asyncio
async def test_uploaded_image_survives_clarification_and_is_bound_to_replacement_confirmation():
    from backend.tests.test_validation import SOURCE

    uploaded_url = '/uploads/' + 'c' * 32 + '.png'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '将主图替换为刚才上传的图片',
        'image_intent': 'replace', 'target_selector': '',
        'image_replacements': [{'selector': 'img[src="/pump.svg"]', 'src': uploaded_url}],
    }, 'id': 'clarified-image-replacement', 'type': 'tool_call'}])

    class Router:
        async def ainvoke(self, messages, **kwargs):
            return AIMessage(content='{"decision":"execute","task_type":"modify","image_replace":true}')

    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=Router())
    sid = service.create_session()
    session = service.sessions[sid]
    session.history = [
        {'role': 'user', 'content': '把详情中的主图替换成真实摄影的 B2B 产品图'},
        {'role': 'assistant', 'content': '请上传一张 B2B 产品实拍图，我将按现有尺寸替换。'},
    ]
    session.recent_uploads = [{'name': 'pump.png', 'url': uploaded_url}]

    result = await events(service.message(sid, '请看一下我上传的图片。', SOURCE, 0))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['image_replacements'][0]['src'] == uploaded_url
    assert operation['uploaded_images'][0]['url'] == uploaded_url
    assert service.sessions[sid].recent_uploads == []


@pytest.mark.asyncio
async def test_image_replacement_without_an_available_asset_cannot_reach_confirmation():
    proposal = AIMessage(content='请先上传要替换使用的产品图片。')

    class Router:
        async def ainvoke(self, messages, **kwargs):
            return AIMessage(content='{"decision":"execute","task_type":"modify","image_replace":true}')

    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=Router())
    sid = service.create_session()
    result = await events(service.message(
        sid, '把主图替换成真实摄影的 B2B 产品图片',
        '<html><body><img src="/pump.svg" alt="Pump"></body></html>', 0,
    ))
    assert any(event['type'] == 'message' for event in result), result
    assert not any(event['type'] == 'confirmation' for event in result)


def test_answer_inherits_scope_established_by_agent_clarification():
    from backend.service import clarification_context_request, clarification_scope_answer

    history = [
        {'role': 'user', 'content': '帮我重新介绍一下这个产品'},
        {'role': 'assistant', 'content': '当前详情页介绍的是工业泵，您希望整篇改成哪一类太阳能产品？'},
    ]
    active_request = clarification_context_request(history, '太阳能板/光伏组件')

    assert '帮我重新介绍一下这个产品' in active_request
    assert '太阳能板/光伏组件' in active_request

    scope_history = [
        {'role': 'user', 'content': '详细描述的文案改为母婴用品'},
        {'role': 'assistant', 'content': '你希望扩写完整产品介绍，还是只改其中一部分？如果改局部，请指出模块或段落。'},
    ]
    assert clarification_scope_answer(scope_history, '整篇重写') == 'whole_page'
    assert '已确认文案范围：整篇产品内容' in clarification_context_request(scope_history, '整篇重写')


@pytest.mark.asyncio
async def test_scope_answer_is_applied_before_revalidating_description_proposal():
    source = ('<html><body><section><h1>Industrial Pump</h1>'
              '<p>Industrial pump product description.</p></section></body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe',
        'requirements': 'Rewrite the complete product description for the clarified product.',
        'content_scope': 'target',
        'target_selector': 'body',
        'execution_plan': '按已确认范围重写整篇产品介绍。',
    }, 'id': 'scope-answer-applied', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))
    sid = service.create_session()
    session = service.sessions[sid]
    session.history = [
        {'role': 'user', 'content': '详细描述的文案改为母婴用品'},
        {'role': 'assistant', 'content': '你希望扩写完整产品介绍，还是只改其中一部分？如果改局部，请指出模块或段落。'},
    ]
    session.pending_clarification = {'id': 'scope-question', 'question': session.history[-1]['content']}
    session.clarification_used = True

    result = await events(service.message(
        sid, '整篇重写', source, 0, clarification_id='scope-question'))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['content_scope'] == 'whole_page'
    assert operation['target_selector'] == 'body'
    assert not any('仍缺少完成这项编辑所需的信息' in event.get('text', '') for event in result)


def test_agent_prompt_prioritizes_content_clarification_before_scope():
    from backend.prompting import load_prompt

    prompt = load_prompt('agent')
    assert '只有仍有多个会导致实质不同结果的合理方向' in prompt
    assert '不要先把“整篇还是局部”作为固定问题' in prompt
    assert '非关键资料不足时' in prompt
    assert '范围按用户授权的实际语义判断' in prompt
    assert '整页文案与布局都要调整时' in prompt


@pytest.mark.asyncio
async def test_whole_page_description_uses_full_document_prompt_instead_of_local_fragments():
    from backend.generator import QwenGenerator

    source = ('<!doctype html><html><head><meta charset="utf-8"></head><body>'
              '<main><h1>Automotive Wheel</h1><p>Wheel copy.</p>'
              '<a href="https://example.com/wheel">Wheel fitment</a>'
              '<table><tr><th style="color:#1f2937">Parameter</th><th style="color:#1f2937">Value</th></tr>'
              '<tr><td style="color:#1f2937">Diameter</td><td style="color:#1f2937">18 inch</td></tr></table></main></body></html>')
    candidate = ('<!doctype html><html><head><meta charset="utf-8"></head><body>'
                 '<main><h1>Solar Panel</h1><p>Solar module copy.</p>'
                 '<a href="https://example.com/solar">Request a datasheet</a>'
                 '<table><thead><tr><th style="color:#1f2937">Parameter</th><th style="color:#1f2937">Value</th></tr></thead>'
                 '<tbody><tr><td style="color:#1f2937">Rated power</td><td style="color:#1f2937">Pending confirmation</td></tr>'
                 '<tr><td style="color:#1f2937">Cell type</td><td style="color:#1f2937">Pending confirmation</td></tr></tbody></table>'
                 '</main></body></html>')

    class CapturingModel:
        calls = []

        async def ainvoke(self, messages, **kwargs):
            self.calls.append(messages)
            return AIMessage(content=candidate)

    model = CapturingModel()
    generator = QwenGenerator(model)
    result = await generator(source, {
        'task_type': 'describe', 'requirements': 'Rewrite the complete page for solar panels.',
        'content_scope': 'whole_page', 'target_selector': 'body',
        'product_info': {}, 'product_fields': {'product_name': 'Solar Panel'},
        'user_context': [],
    }, {'viewport_width': 1920, 'responsive_widths': [390]})

    system_prompt = model.calls[0][0].content
    assert '内容生成与改写' in system_prompt
    assert 'data-uee-edit-fragments' not in system_prompt
    assert 'Solar Panel' in result
    assert 'Automotive Wheel' not in result
    assert 'Request a datasheet' in result


def test_whole_page_description_allows_confirmed_content_link_and_table_replacement():
    from backend.validation import validate_description

    source = ('<html><body><main><h1>Automotive Wheel</h1><p>Wheel copy.</p>'
              '<a href="https://example.com/wheel">Wheel fitment</a>'
              '<table><tr><th style="color:#1f2937">Parameter</th><th style="color:#1f2937">Value</th></tr>'
              '<tr><td style="color:#1f2937">Diameter</td><td style="color:#1f2937">18 inch</td></tr></table></main></body></html>')
    candidate = ('<html><body><main><h1>Solar Panel</h1><p>Solar module copy.</p>'
                 '<a href="https://example.com/solar">Request a datasheet</a>'
                 '<table><thead><tr><th style="color:#1f2937">Parameter</th><th style="color:#1f2937">Value</th></tr></thead>'
                 '<tbody><tr><td style="color:#1f2937">Rated power</td><td style="color:#1f2937">Pending confirmation</td></tr>'
                 '<tr><td style="color:#1f2937">Cell type</td><td style="color:#1f2937">Pending confirmation</td></tr></tbody></table>'
                 '</main></body></html>')

    report = validate_description(source, candidate, 'body', whole_page=True)

    assert report['valid'], report['errors']


def test_whole_page_blank_table_template_allows_new_rows_but_rejects_filled_guesses():
    from backend.validation import validate_description

    source = ('<html><body><main><h1>Automotive Wheel</h1><table>'
              '<tr><th style="color:#1f2937">Parameter</th><th style="color:#1f2937">Value</th></tr>'
              '<tr><td style="color:#1f2937">Diameter</td><td style="color:#1f2937">18 inch</td></tr>'
              '</table></main></body></html>')
    blank = ('<html><body><main><h1>Solar Panel</h1><table><thead><tr><th style="color:#1f2937">Parameter</th>'
             '<th style="color:#1f2937">Value</th></tr></thead>'
             '<tbody><tr><td></td><td></td></tr>'
             '<tr><td></td><td></td></tr>'
             '</tbody></table></main></body></html>')
    guessed = blank.replace('<td></td><td></td>', '<td>400 W</td><td></td>', 1)

    valid = validate_description(source, blank, 'body', whole_page=True, allow_blank_table_template=True)
    invalid = validate_description(source, guessed, 'body', whole_page=True, allow_blank_table_template=True)

    assert valid['valid'], valid['errors']
    assert not invalid['valid']
    assert any('资料不足' in error for error in invalid['errors'])


@pytest.mark.asyncio
async def test_product_rewrite_clarification_confirms_whole_page_and_applies_blank_spec_template(monkeypatch):
    source = (
        '<html><head></head><body><section><h1>Industrial Pump</h1>'
        '<p>Stainless steel centrifugal pump for water transfer.</p></section>'
        '<section><h2>Technical Specifications</h2><table id="specs">'
        '<thead><tr><th>Parameter</th><th>Specification</th></tr></thead>'
        '<tbody><tr><td>Type</td><td>Centrifugal</td></tr>'
        '<tr><td>Material</td><td>Stainless steel</td></tr></tbody></table></section></body></html>'
    )
    candidate = (
        '<html><head></head><body><section><h1>Solar Panel / PV Module</h1>'
        '<p>Solar modules convert sunlight into electricity and are used in a range of energy systems.</p></section>'
        '<section><h2>Technical Specifications</h2><table id="specs">'
        '<thead><tr><th>Parameter</th><th>Specification</th></tr></thead>'
        '<tbody><tr><td></td><td></td></tr><tr><td></td><td></td></tr></tbody></table></section></body></html>'
    )
    first_reply = AIMessage(content=json.dumps({
        'type': 'clarification',
        'question': '当前详情页介绍的是工业泵，您希望整篇改成哪一类太阳能产品？',
        'options': [
            {'label': '太阳能板/光伏组件', 'recommended': True},
            {'label': '太阳能逆变器', 'recommended': False},
            {'label': '太阳能控制器', 'recommended': False},
        ],
    }, ensure_ascii=False))
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe',
        'requirements': '将整篇产品介绍改为太阳能板/光伏组件，使用通用知识写自然完整的介绍。旧参数表改成空白模板。',
        'content_scope': 'whole_page',
        'table_template_only': True,
        'execution_plan': '整篇改写为太阳能板/光伏组件介绍，旧参数表改成表头明确、数值留空的模板。',
    }, 'id': 'whole-page-product-rewrite', 'type': 'tool_call'}])

    async def generator(_source, args, _repair):
        assert args['content_scope'] == 'whole_page'
        assert args['table_template_only'] is True
        return candidate

    async def skip_layout(*_args, **_kwargs):
        return None

    monkeypatch.setattr('backend.service.check_responsive_layout', skip_layout)
    service = DemoService(model=ScriptedModel(responses=[first_reply, proposal]), generator=generator)
    sid = service.create_session()

    clarification = await events(service.message(sid, '描述产品改为太阳能', source, 0))
    clarification_card = next(event['clarification'] for event in clarification
                              if event['type'] == 'clarification')
    proposed = await events(service.message(sid, '太阳能板/光伏组件', source, 0,
                                           clarification_id=clarification_card['id']))
    operation = next(event['operation'] for event in proposed if event['type'] == 'confirmation')
    assert operation['content_scope'] == 'whole_page'
    assert operation['target_selector'] == 'body'
    assert operation['table_template_only'] is True
    assert '留空' in operation['summary'] or '模板' in operation['summary']

    applied_events = await events(service.confirm(sid, operation['id'], source, 0))
    applied = next(event for event in applied_events if event['type'] == 'applied')
    assert 'Solar Panel / PV Module' in applied['html']
    assert 'Centrifugal' not in applied['html']
    assert all(not cell.get_text(strip=True) for cell in
               __import__('backend.validation', fromlist=['parse']).parse(applied['html']).select('#specs tbody td'))


@pytest.mark.asyncio
async def test_agent_whole_page_scope_is_not_downgraded_by_backend_keyword_matching():
    source = '<html><body><section><h1>Industrial Pump</h1><p>Pump overview.</p></section></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe',
        'requirements': 'Rewrite the product page for photovoltaic modules using a complete, natural introduction.',
        'content_scope': 'whole_page',
        'target_selector': 'body',
        'execution_plan': '整页改写为光伏组件介绍，保留可复用的页面结构。',
    }, 'id': 'agent-whole-page-scope', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))

    result = await events(service.message(service.create_session(), '换成太阳能板', source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['content_scope'] == 'whole_page'
    assert operation['target_selector'] == 'body'


@pytest.mark.asyncio
async def test_local_copy_expansion_reasks_incomplete_modify_into_scoped_description():
    source = ('<html><body><section><h2>Product Overview</h2>'
              '<p id="overview">A compact solar module for residential rooftops.</p></section></body></html>')
    incomplete_proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify',
        'requirements': '扩写 Product Overview 第一段，保持产品事实准确，其他内容不变。',
        'target_selector': '#overview',
    }, 'id': 'local-copy-expansion-without-mode', 'type': 'tool_call'}])
    corrected_proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe',
        'requirements': '扩写 Product Overview 第一段，保持产品事实准确，其他内容不变。',
        'content_scope': 'target',
        'target_selector': '#overview',
        'execution_plan': '扩写 Product Overview 的介绍段落，其他内容保持不变。',
    }, 'id': 'local-copy-expansion-corrected', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[incomplete_proposal, corrected_proposal]))

    result = await events(service.message(
        service.create_session(), '扩写 Product Overview 第一段，其他内容保持不变', source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert operation['content_scope'] == 'target'
    assert operation['target_selector'].endswith('p:nth-of-type(1)')
    assert operation['execution_plan'] == '扩写 Product Overview 的介绍段落，其他内容保持不变。'


@pytest.mark.asyncio
async def test_modify_proposal_without_any_executable_parameters_never_reaches_confirmation():
    source = '<html><body><p id="copy">Current product copy.</p></body></html>'
    incomplete = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '按用户要求调整指定内容。',
        'target_selector': '#copy',
    }, 'id': 'modify-without-executable-parameters', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[incomplete, incomplete]))

    result = await events(service.message(
        service.create_session(), '把这段写得更详细一些。', source, 0))

    assert not any(event['type'] == 'confirmation' for event in result)
    assert any(event['type'] == 'message' for event in result)
    assert not any(event['type'] == 'error' for event in result)


@pytest.mark.asyncio
async def test_custom_clarification_for_local_style_changes_can_create_modify_confirmation():
    source = ('<html><head></head><body><section><h1>Industrial Pump</h1></section>'
              '<section><h2>Technical Specifications</h2><table><tr><th>Item</th>'
              '<th>Value</th></tr><tr><td>Type</td><td>Centrifugal</td></tr></table></section></body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify',
        'requirements': '保留当前构图，只调整标题和表格配色，让文字对比清楚。',
        'target_selector': 'body',
        'style_rules': [
            {'selector': 'h1', 'style_changes': {'color': '#174ea6'}},
            {'selector': 'th', 'style_changes': {'background-color': '#174ea6', 'color': '#ffffff'}},
        ],
        'execution_plan': '保留现有布局，调整主标题与表格表头颜色，提高文字对比度。',
    }, 'id': 'clarified-local-style', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))
    sid = service.create_session()
    service.sessions[sid].history = [
        {'role': 'user', 'content': '帮我优化一下这份产品详情'},
        {'role': 'assistant', 'content': '你想从哪方面优化？'},
    ]

    result = await events(service.message(
        sid, '请保留当前构图，只调整标题和表格配色，让文字对比清楚。', source, 0))

    operation = next((event['operation'] for event in result if event['type'] == 'confirmation'), None)
    assert operation is not None
    assert operation['task_type'] == 'modify'
    from backend.validation import parse
    doc = parse(source)
    matched = [node for rule in operation['style_rules'] for node in doc.select(rule['selector'])]
    assert [node.name for node in matched] == ['h1', 'th', 'th']


@pytest.mark.asyncio
async def test_question_about_alignment_is_not_upgraded_to_a_relayout_operation():
    source = ('<html><head></head><body><div id="hero" style="max-width:640px;margin:0 auto">'
              '<h1 style="text-align:left">Title</h1><p style="text-align:left">Copy</p></div>'
              '<section><h2>Other module</h2></section></body></html>')
    service = DemoService(model=ScriptedModel(responses=[AIMessage(
        content='可以统一左对齐。你是想了解如何调整，还是希望我现在执行？')]))
    sid = service.create_session()
    events_out = await events(service.message(sid, '为什么第一个模块没法左对齐', source, 0))
    assert not any(event['type'] == 'confirmation' for event in events_out)
    assert any(event['type'] == 'message' for event in events_out)


@pytest.mark.asyncio
async def test_old_completed_request_embedded_in_html_cannot_override_new_table_style_request():
    from backend.local_edit import apply_style_rules
    source = ('<html><body><div style="max-width:640px;margin:0 auto"><h1>Title</h1><p>Body</p>'
              '<img src="/one.png"></div><table><thead><tr><th>Name</th></tr></thead></table></body></html>')
    old_rules = [{'selector': 'h1, p', 'style_changes': {'text-align': 'left'}}]
    source = apply_style_rules(source, old_rules)
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '表格表头改为深蓝色', 'target_selector': 'th',
        'style_only': True, 'style_rules': [{'selector': 'th', 'style_changes': {'background-color': '#12345a'}}],
    }, 'id': 'new-table-style', 'type': 'tool_call'}])
    class Router:
        async def ainvoke(self, messages, **kwargs):
            return AIMessage(content='{"decision":"execute","task_type":"modify","style_only":true,"style_rules":[{"selector":"th","style_changes":{"background-color":"#12345a"}}]}')
    async def generator(html, args, repair):
        return apply_style_rules(html, args['style_rules'])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=Router(), generator=generator)
    sid = service.create_session()
    service.sessions[sid].completed.append({
        'version': 1, 'task_type': 'modify', 'requirements': '所有模块标题和正文左对齐',
        'style_rules': old_rules, 'style_only': True,
    })
    service.sessions[sid].history.extend([
        {'role': 'user', 'content': '所有模块标题和正文左对齐'},
        {'role': 'assistant', 'content': '整页左对齐已完成。'},
    ])
    events_out = await events(service.message(sid, '表格表头改为深蓝色', source, 2))
    operation = next(event['operation'] for event in events_out if event['type'] == 'confirmation')
    assert operation['requirements'] == '表格表头改为深蓝色'
    from backend.validation import parse
    assert all(node.name == 'th' for node in parse(source).select(operation['style_rules'][0]['selector']))
    assert operation['style_rules'][0]['style_changes'] == {'background-color': '#12345a'}


@pytest.mark.asyncio
async def test_rendered_container_margin_does_not_require_overriding_child_margins():
    from backend.local_edit import apply_style_rules, check_rendered_styles
    source = ('<html><body><div id="first" style="max-width:640px;margin:0 auto">'
              '<h1 style="margin:0 0 8px 0">Title</h1><p style="margin:0 0 16px 0">Copy</p>'
              '</div></body></html>')
    rules = [{'selector': '#first', 'style_changes': {'margin-bottom': '32px'}}]
    candidate = apply_style_rules(source, rules)
    await check_rendered_styles(candidate, '', {}, 640, rules)


def test_table_column_resize_preserves_rows_and_only_splits_unambiguous_units():
    from backend.table_edit import resize_table_columns, validate_table_column_change
    from backend.validation import parse
    source = ('<html><body><section><table id="specs"><thead><tr><th>Parameter</th><th>Specification</th></tr></thead>'
              '<tbody><tr><td>Flow Rate</td><td>10–150 m³/h</td></tr>'
              '<tr><td>Maximum Head</td><td>65 m</td></tr>'
              '<tr><td>Operating Temperature</td><td>-10°C to +120°C</td></tr>'
              '<tr><td>Power Supply</td><td>380V / 50Hz / 3 Phase</td></tr></tbody></table></section></body></html>')
    result = resize_table_columns(source, '#specs', 3)
    assert validate_table_column_change(source, result, '#specs', 3)['valid']
    before = parse(source).select_one('#specs')
    after = parse(result).select_one('#specs')
    assert len(after.select('tr')) == len(before.select('tr'))
    assert all(len(row.find_all(['th', 'td'], recursive=False)) == 3 for row in after.select('tr'))
    assert [cell.get_text(strip=True) for cell in after.select('thead th')] == ['Parameter', 'Specification', 'Unit']
    assert [cell.get_text(strip=True) for cell in after.select('tbody tr:nth-of-type(1) td')] == ['Flow Rate', '10–150', 'm³/h']
    assert [cell.get_text(strip=True) for cell in after.select('tbody tr:nth-of-type(3) td')] == ['Operating Temperature', '-10°C to +120°C', '']
    assert [cell.get_text(strip=True) for cell in after.select('tbody tr:nth-of-type(4) td')] == ['Power Supply', '380V / 50Hz / 3 Phase', '']


def test_user_named_blank_table_column_is_added_programmatically_without_changing_existing_cells():
    from backend.table_edit import add_blank_table_columns, validate_table_column_additions
    from backend.validation import parse

    source = ('<html><body><table id="specs"><thead><tr><th>Parameter</th><th>Value</th></tr></thead>'
              '<tbody><tr><td>Voltage</td><td>220 V</td></tr>'
              '<tr><td>Flow</td><td>10 m³/h</td></tr></tbody></table><p>Keep me.</p></body></html>')
    additions = [{'header': 'Notes', 'position': 3}]

    candidate = add_blank_table_columns(source, '#specs', additions)
    report = validate_table_column_additions(source, candidate, '#specs', additions)
    table = parse(candidate).select_one('#specs')

    assert report['valid'], report['errors']
    assert [cell.get_text(strip=True) for cell in table.select('thead th')] == ['Parameter', 'Value', 'Notes']
    assert [[cell.get_text(strip=True) for cell in row.find_all(['th', 'td'], recursive=False)]
            for row in table.select('tbody tr')] == [['Voltage', '220 V', ''], ['Flow', '10 m³/h', '']]
    assert parse(candidate).select_one('p').get_text(strip=True) == 'Keep me.'


def test_named_blank_column_proposal_resolves_unique_table_and_rejects_ambiguous_tables():
    from backend.service import operation_proposal_feedback
    from backend.validation import parse

    source = ('<html><body><h2>Specifications</h2><table id="specs"><tr><th>Parameter</th><th>Value</th></tr>'
              '<tr><td>Voltage</td><td>220 V</td></tr></table></body></html>')
    args = {'task_type': 'modify', 'requirements': '新增备注列',
            'table_column_additions': [{'header': '备注', 'position': 3}]}

    assert operation_proposal_feedback(args, source, '在参数表新增备注列，内容留空。') == ''
    assert len(parse(source).select(args['table_target_selector'])) == 1
    assert parse(source).select_one(args['table_target_selector']).name == 'table'

    ambiguous = source.replace('</table>', '</table><table><tr><th>Name</th><th>Value</th></tr></table>')
    args = {'task_type': 'modify', 'requirements': '新增备注列',
            'table_column_additions': [{'header': '备注', 'position': 3}]}
    feedback = operation_proposal_feedback(args, ambiguous, '在参数表新增备注列，内容留空。')
    assert feedback
    assert '表格' in feedback


@pytest.mark.asyncio
async def test_other_modules_already_aligned_gets_clear_noop_reply():
    source = ('<html><head></head><body><div><h1 style="text-align:left">Hero</h1><p style="text-align:left">Lead</p></div>'
              '<section><h2 style="text-align:left">Overview</h2><p style="text-align:left">Copy</p></section>'
              '<section><h2 style="text-align:left">Specs</h2><table><tr><th style="text-align:left">Name</th>'
              '<td style="text-align:left">Value</td></tr></table></section></body></html>')
    reply = AIMessage(content='当前其他模块已经左对齐，无需重复调整。')
    service = DemoService(model=ScriptedModel(responses=[reply]))
    result = await events(service.message(service.create_session(), '和下面其他模块也左对齐', source, 0))
    reply = next(event['text'] for event in result if event['type'] == 'message')
    assert '已经左对齐' in reply
    assert not any(event['type'] == 'confirmation' for event in result)


@pytest.mark.asyncio
async def test_result_feedback_reaches_agent_with_latest_html_and_history():
    source = ('<html><head></head><body style="text-align:left"><div>'
              '<h1 style="text-align:left">Title</h1><p style="text-align:left">Copy</p>'
              '<img src="/hero.jpg" style="display:block;margin:0 auto">'
              '</div><section><p style="text-align:left">Other module</p></section></body></html>')

    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '将首屏标题改为红色，其他样式保持不变。',
        'target_selector': 'h1', 'style_changes': {'color': 'red'}, 'style_only': True,
    }, 'id': 'feedback-edit', 'type': 'tool_call'}])
    model = ScriptedModel(responses=[proposal])
    service = DemoService(model=model)
    sid = service.create_session()
    session = service.sessions[sid]
    session.completed.append({'task_type': 'modify', 'requirements': '标题和正文统一左对齐',
                              'style_rules': [{'selector': 'h1, p', 'style_changes': {'text-align': 'left'}}]})
    result = await events(service.message(sid, '第一个模块没改啊，标题改成红色', source, 1))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'modify'
    assert operation['style_changes'] == {'color': 'red'}


@pytest.mark.asyncio
async def test_already_satisfied_style_is_reported_before_confirmation():
    source = '<html><head></head><body><h1 style="text-align:left">Title</h1></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '标题左对齐', 'style_rules': [
            {'selector': 'h1', 'style_changes': {'text-align': 'left'}}
        ]
    }, 'id': 'already-left', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"modify","style_only":true,"style_rules":[{"selector":"h1","style_changes":{"text-align":"left"}}]}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    result = await events(service.message(service.create_session(), '标题左对齐', source, 0))
    reply = next(event['text'] for event in result if event['type'] == 'message')
    assert '已经生效' in reply
    assert not any(event['type'] == 'confirmation' for event in result)


@pytest.mark.asyncio
async def test_explicit_relayout_after_image_replacement_does_not_reuse_image_intent():
    from backend.tests.test_validation import SOURCE
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '换一个B2B设计感一些的排版', 'target_selector': ''
    }, 'id': 'new-layout', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"modify","image_replace":true}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    result = await events(service.message(service.create_session(), '换一个B2B设计感一些的排版', SOURCE, 1))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'relayout'
    assert operation['image_replacements'] == []
    assert operation['requirements'] == '换一个B2B设计感一些的排版'


@pytest.mark.asyncio
async def test_local_style_request_is_routed_from_current_turn_not_previous_image_task():
    source = '<html><head></head><body><table><thead><tr><th>Parameter</th><th>Value</th></tr></thead><tbody><tr><td>Power</td><td>750 W</td></tr></tbody></table></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '表格表头改为深蓝色，字体白色', 'style_rules': [
            {'selector': 'th', 'style_changes': {'background-color': '#123b5d', 'color': '#ffffff'}}
        ]
    }, 'id': 'table-style', 'type': 'tool_call'}])
    class RecordingRouter:
        def __init__(self):
            self.messages = []
        async def ainvoke(self, messages, **kwargs):
            self.messages = messages
            return AIMessage(content='{"decision":"execute","task_type":"modify","style_only":true,"style_rules":[{"selector":"th","style_changes":{"background-color":"#123b5d","color":"#ffffff"}}]}')
    router = RecordingRouter()
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    sid = service.create_session()
    service.sessions[sid].history = [
        {'role': 'user', 'content': '把新上传的图片替换成产品首图'},
        {'role': 'assistant', 'content': '换图已应用。'},
    ]
    result = await events(service.message(sid, '表格表头改为深蓝色，字体白色', source, 0))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'modify'
    assert operation['style_only'] is True
    from backend.validation import parse
    assert all(node.name == 'th' for node in parse(source).select(operation['style_rules'][0]['selector']))
    assert operation['style_rules'][0]['style_changes'] == {'background-color': '#123b5d', 'color': '#ffffff'}
    assert operation['image_replacements'] == []
    assert '整体排版' not in operation['summary']
    assert router.messages == []  # Agent directly selects the current-turn operation.


@pytest.mark.asyncio
async def test_short_clarification_reply_uses_previous_request_and_assistant_question():
    source = '<html><head></head><body><img id="hero" src="/pump.svg" alt="Pump"><p>Keep copy.</p></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '将主图缩小显示，其他内容保持不变。', 'target_selector': '#hero',
        'style_changes': {'width': '240px'}, 'style_only': True,
    }, 'id': 'image-size', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))
    sid = service.create_session()
    service.sessions[sid].history = [
        {'role': 'user', 'content': '图片太大了点'},
        {'role': 'assistant', 'content': '你希望缩小哪张图片？'},
    ]
    service.sessions[sid].pending_clarification = {'id': 'image-question', 'question': '你希望缩小哪张图片？'}
    proposed = await events(service.message(sid, '主图', source, 0, clarification_id='image-question'))
    operation = next(event['operation'] for event in proposed if event['type'] == 'confirmation')
    assert operation['task_type'] == 'modify'
    from backend.validation import parse
    target = parse(source).select_one(operation['target_selector'])
    assert target.name == 'img' and target.get('src') == '/pump.svg'
    assert operation['style_changes'] == {'width': '240px'}
    assert operation['image_replacements'] == []


@pytest.mark.asyncio
async def test_empty_document_can_request_description_without_generating_before_confirmation():
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '根据示例产品资料生成描述', 'target_selector': ''
    }, 'id': 'description', 'type': 'tool_call'}])
    calls = []
    async def generator(source, args, repair):
        calls.append(source)
        return '<html><head></head><body><p>Product description</p></body></html>'
    service = DemoService(model=ScriptedModel(responses=[proposal]), generator=generator)
    sid = service.create_session()
    result = await events(service.message(sid, '根据示例产品资料生成描述', '', 0))
    op = next((event['operation'] for event in result if event['type'] == 'confirmation'), None)
    assert op, result
    assert op['task_type'] == 'describe'
    assert op['button'] == '开始生成'
    assert calls == []


@pytest.mark.asyncio
async def test_empty_document_can_ask_a_question_without_generation():
    service = DemoService(model=ScriptedModel(responses=[AIMessage(content='这是工业离心泵。')]))
    result = await events(service.message(service.create_session(), '这是什么产品？', '', 0))
    assert any(event.get('text') == '这是工业离心泵。' for event in result)
    assert not any(event['type'] == 'confirmation' for event in result)


@pytest.mark.asyncio
async def test_agent_uses_one_model_call_for_explicit_request():
    class RecordingModel(ScriptedModel):
        choices: list = Field(default_factory=list)
        def bind_tools(self, tools, **kwargs):
            self.choices.append(kwargs.get('tool_choice'))
            return self
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '根据示例产品资料写描述', 'target_selector': ''
    }, 'id': 'description', 'type': 'tool_call'}])
    model = RecordingModel(responses=[proposal])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"describe"}')])
    service = DemoService(model=model, intent_model=router)
    result = await events(service.message(service.create_session(), '根据示例产品资料帮我撰写一份介绍', '', 0))
    assert any(event['type'] == 'confirmation' for event in result)
    assert model.choices == [None]
    assert model.choices[-1] is None
    assert router.i == 0


@pytest.mark.asyncio
async def test_agent_generated_replacement_text_is_reasked_without_exposing_a_hard_error():
    source = '<html><head></head><body><p id="intro">Original description.</p></body></html>'
    wrong = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '添加未经提供的认证', 'target_selector': '#intro',
        'text_edits': [{'old': 'Original description.', 'new': 'FDA certified.'}]
    }, 'id': 'edit', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"describe","relayout_after":false}')])
    calls = []
    async def generator(source, args, repair):
        calls.append(args)
        return source.replace('Original description.', 'Original description. Expanded.')
    service = DemoService(model=ScriptedModel(responses=[wrong]), intent_model=router, generator=generator)
    sid = service.create_session()
    result = await events(service.message(sid, '扩写介绍，其他内容不变', source, 0))
    assert not any(e['type'] == 'confirmation' for e in result)
    assert any(e['type'] == 'message' for e in result)
    assert not any(e['type'] == 'error' for e in result)
    assert not any('原文和新文案' in e.get('text', '') for e in result)
    assert not calls


@pytest.mark.asyncio
async def test_agent_proposal_mismatch_is_reconciled_before_user_confirmation():
    from backend.validation import parse

    source = ('<html><head></head><body><section><h2>Product Overview</h2>'
              '<p id="overview">Reliable fluid transfer for industrial systems.</p>'
              '<p id="specs">Technical details are available on request.</p></section></body></html>')
    generated_copy = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify',
        'requirements': 'Expand the overview copy in the requested scope.',
        'target_selector': '#overview',
        'text_edits': [{'old': 'Reliable fluid transfer for industrial systems.',
                        'new': 'Reliable fluid transfer for demanding industrial systems with clear configuration support.'}],
    }, 'id': 'generated-copy-as-literal-replacement', 'type': 'tool_call'}])
    corrected_copy = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe',
        'requirements': 'Expand the overview copy in the requested scope.',
        'content_scope': 'target',
        'content_requirements': 'Expand the overview copy with useful detail, based on the existing content.',
        'target_selector': '#overview',
        'execution_plan': '扩写产品介绍段落，保留其他页面内容。',
    }, 'id': 'corrected-generative-edit', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[generated_copy, corrected_copy]))

    result = await events(service.message(
        service.create_session(), '把 Product Overview 的介绍写得更详细一些。', source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert parse(source).select_one(operation['target_selector']).get('id') == 'overview'
    assert operation['content_requirements']
    assert operation['text_edits'] == []
    assert not any(event['type'] == 'error' for event in result)


@pytest.mark.asyncio
async def test_modify_with_ai_copy_requirements_is_reclassified_before_confirmation():
    from backend.validation import parse

    source = ('<html><body><h2 id="heading">Product Overview</h2>'
              '<p id="overview">Reliable fluid transfer.</p></body></html>')
    conflicting = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '扩写介绍，并将标题设为橙色。',
        'content_requirements': '补充介绍的适用价值。', 'target_selector': '#overview',
        'style_rules': [{'selector': '#heading', 'style_changes': {'color': 'orange'}}],
    }, 'id': 'copy-inside-modify', 'type': 'tool_call'}])
    corrected = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '扩写介绍，并将标题设为橙色。',
        'content_scope': 'target', 'content_requirements': '补充介绍的适用价值。',
        'target_selector': '#overview',
        'style_rules': [{'selector': '#heading', 'style_changes': {'color': 'orange'}}],
        'execution_plan': '扩写介绍，并将标题改为橙色。',
    }, 'id': 'copy-and-style-as-describe', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[conflicting, corrected]))

    result = await events(service.message(
        service.create_session(), '扩写介绍，并将标题设为橙色。', source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert operation['content_scope'] == 'target'
    assert operation['content_requirements'] == '补充介绍的适用价值。'
    assert parse(source).select_one(operation['style_rules'][0]['selector']).get('id') == 'heading'
    assert not any(event['type'] == 'error' for event in result)


@pytest.mark.asyncio
async def test_user_supplied_literal_replacement_still_uses_modify_path():
    source = '<html><body><p id="copy">Current product copy.</p></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': 'Replace the copy with: Updated product copy.',
        'target_selector': '#copy',
        'text_edits': [{'old': 'Current product copy.', 'new': 'Updated product copy.'}],
    }, 'id': 'explicit-literal-replacement', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))

    result = await events(service.message(
        service.create_session(), '把这段替换为“Updated product copy.”', source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'modify'
    assert operation['text_edits'][0]['new'] == 'Updated product copy.'


@pytest.mark.asyncio
async def test_mixed_task_runs_description_modify_and_relayout_on_latest_html():
    source = ('<html><head></head><body><h2 id="title" style="color:#222">Pump</h2>'
              '<p id="intro">Original description.</p></body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '扩写介绍，将标题改为橙色，再根据新内容排版。', 'content_scope': 'target',
        'target_selector': '#intro', 'relayout_after': True, 'layout_change_required': False,
        'style_only': True,
        'style_rules': [{'selector': '#title', 'style_changes': {'color': 'orange'}}],
        'execution_plan': '扩写介绍，将标题改为橙色，再根据新内容重新排版。',
    }, 'id': 'mixed', 'type': 'tool_call'}])
    calls = []
    async def generator(source, args, repair):
        calls.append((source, args['task_type'], args.get('_defer_completion_review', False)))
        if args['task_type'] == 'describe':
            return source.replace('Original description.', 'Original description. Expanded.')
        if args['task_type'] == 'modify':
            return source.replace('color:#222', 'color:orange')
        return source.replace('<body>', '<body style="color:navy">')
    service = DemoService(model=ScriptedModel(responses=[proposal, AIMessage(content='已完成。')]), generator=generator)
    sid = service.create_session()
    proposed = await events(service.message(sid, '扩写介绍并重新排版', source, 0))
    operation = next(e['operation'] for e in proposed if e['type'] == 'confirmation')
    assert not calls
    result = await events(service.confirm(sid, operation['id'], source, 0))
    assert [call[1] for call in calls] == ['describe', 'modify', 'relayout']
    assert [call[2] for call in calls] == [True, True, False]
    assert 'Expanded.' in calls[1][0]
    assert 'Expanded.' in calls[2][0]
    assert 'color:orange' in calls[2][0]
    applied = next(e for e in result if e['type'] == 'applied')
    assert 'Expanded.' in applied['html']
    assert 'color:orange' in applied['html']
    assert 'color:navy' in applied['html']


def test_local_copy_scope_can_be_combined_with_whole_page_relayout_plan():
    from backend.service import operation_proposal_feedback

    source = ('<html><body><main><h2 id="overview">Product Overview</h2>'
              '<p id="intro">Original description.</p><h2>Highlights</h2></main></body></html>')
    request = ('扩写 Product Overview 下的介绍段落，再把标题改成橙色，最后重新排版整页；'
               '其他文案保持不变。')
    args = {
        'task_type': 'describe',
        'requirements': request,
        'content_scope': 'target',
        'target_selector': '#intro',
        'content_requirements': '扩写介绍段落，补充采购方价值。',
        'style_rules': [{'selector': '#overview', 'style_changes': {'color': 'orange'}}],
        'relayout_after': True,
        'layout_change_required': True,
        'execution_plan': '仅扩写 Product Overview 下的介绍段落并将标题改为橙色，然后重新排版整页文案。',
    }

    assert operation_proposal_feedback(args, source, request) == ''


@pytest.mark.asyncio
async def test_legacy_confirmed_modify_copy_snapshot_executes_as_describe(monkeypatch):
    from backend.agent_contract import GenerateArgs
    from backend.service import RunContext

    source = '<html><body><p id="copy">Original.</p></body></html>'
    calls = []

    async def generator(current, args, repair):
        calls.append((current, dict(args)))
        return current.replace('Original.', 'Original. Expanded copy.')

    async def skip_render(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.service.check_responsive_layout', skip_render)
    service = DemoService(generator=generator)
    legacy_operation = GenerateArgs(
        task_type='modify', requirements='扩写介绍', content_requirements='补充适用价值',
        target_selector='#copy',
    ).model_dump()
    context = RunContext(source=source, emit=lambda event: None, authorized=dict(legacy_operation),
                         viewport_width=640, responsive_widths=[390])

    await service.execute(context, legacy_operation)

    assert calls[0][1]['task_type'] == 'describe'
    assert calls[0][1]['content_requirements'] == '补充适用价值'
    assert context.authorized['task_type'] == 'describe'
    assert context.candidate and 'Expanded copy.' in context.candidate


@pytest.mark.asyncio
async def test_description_repairs_facts_rejected_by_checker_before_applying():
    source = '<html><head></head><body><p id="intro">Original.</p></body></html>'
    request = '扩写介绍，突出连续运行与低维护优势'
    plan = '保留原意，补充连续运行与维护方面的定性卖点。'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': request, 'content_scope': 'target',
        'target_selector': '#intro', 'execution_plan': plan,
    }, 'id': 'facts', 'type': 'tool_call'}])
    attempts = []
    checked_briefs = []
    async def generator(source, args, repair):
        attempts.append(repair)
        return source.replace('Original.', 'Original. FDA certified.' if len(attempts) == 1 else 'Original. Stainless steel.')
    async def check(source, candidate, selector, product_info, user_context, writing_brief=''):
        checked_briefs.append(writing_brief)
        return ['认证信息没有依据'] if 'FDA' in candidate else []
    service = DemoService(model=ScriptedModel(responses=[proposal, AIMessage(content='已完成。')]), generator=generator, fact_checker=check)
    sid = service.create_session()
    proposed = await events(service.message(sid, request, source, 0))
    operation = next(e['operation'] for e in proposed if e['type'] == 'confirmation')
    result = await events(service.confirm(sid, operation['id'], source, 0))
    applied = next(e for e in result if e['type'] == 'applied')
    assert 'FDA' not in applied['html']
    assert any('认证信息没有依据' in error for error in attempts[1]['previous_errors'])
    assert checked_briefs == [f'本次确认要求：{request}\n执行方案：{plan}',
                              f'本次确认要求：{request}\n执行方案：{plan}']


@pytest.mark.asyncio
async def test_agent_completes_missing_description_scope_without_asking_the_user():
    source = '<html><head></head><body><h1>Title</h1><p>Introduction</p><p>Specifications</p></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '扩写产品介绍', 'target_selector': 'body'
    }, 'id': 'broad', 'type': 'tool_call'}])
    approved_scope = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '扩写整篇产品介绍',
        'content_scope': 'whole_page', 'target_selector': 'body',
    }, 'id': 'whole-copy', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal, approved_scope]))
    sid = service.create_session()
    result = await events(service.message(sid, '扩写产品介绍', source, 0))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['content_scope'] == 'whole_page'
    assert operation['target_selector'] == 'body'
    assert not any(event['type'] == 'clarification' for event in result)


@pytest.mark.asyncio
@pytest.mark.parametrize('user_request', [
    '为新款工业光纤激光切割机生成产品详情',
    '写一篇关于化妆品的描述，突出主要成分和使用方法',
    '给包装材料生成一份产品介绍',
])
async def test_product_category_without_complete_facts_reaches_agent_and_can_be_confirmed(user_request):
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe',
        'requirements': '围绕用户给出的产品类别生成自然、完整的产品介绍和详情页排版；具体参数不凭空写成已确认值。',
        'target_selector': '',
    }, 'id': 'category-description', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))
    sid = service.create_session()
    result = await events(service.message(sid, user_request, '', 0))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert 'CP-750' not in operation['requirements']
    assert service.sessions[sid].pending is not None


@pytest.mark.asyncio
async def test_detailed_description_with_partial_facts_is_not_blocked_before_agent_confirmation():
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe',
        'requirements': '根据已提供的精华产品信息撰写完整详情并排版；不把未提供的具体参数写成已确认事实。',
        'target_selector': '',
    }, 'id': 'partial-product-details', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))
    request = ('请生成一篇完整详细、适合产品详情页的面部精华介绍，并完成 HTML 排版。'
               '产品名称：Hydra Repair Serum。产品类别：面部精华。核心成分：甘油、泛醇。'
               '净含量：30 ml。使用方法：洁面后取2-3滴涂抹面部。功效描述：保湿与修护。')

    result = await events(service.message(service.create_session(), request, '', 0))

    assert any(event['type'] == 'confirmation' for event in result)


@pytest.mark.asyncio
async def test_existing_html_is_not_compared_to_unselected_demo_profile():
    source = '<html><head></head><body><table><tr><th>Model</th><td>SSCP-150</td></tr></table><p id="intro">Pump overview.</p></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '扩写产品介绍', 'target_selector': '#intro'
    }, 'id': 'conflicting-profile', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"describe"}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)

    result = await events(service.message(service.create_session(), '扩写 Product Overview 的介绍', source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'


@pytest.mark.asyncio
async def test_expansion_explicitly_based_on_current_html_uses_html_and_skips_demo_conflict():
    source = ('<html><head></head><body><table><tr><th>Model</th><td>SSCP-150</td></tr></table>'
              '<ul id="features"><li>High-efficiency hydraulic design.</li></ul></body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': 'Key Features 第八个卖点根据现在内容生成文案',
        'target_selector': '#features',
    }, 'id': 'source-from-html', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"describe"}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    sid = service.create_session()

    result = await events(service.message(sid, 'Key Features 第八个卖点根据现在内容生成文案', source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert service.sessions[sid].pending['_product_info'] == {}


@pytest.mark.asyncio
async def test_user_can_explicitly_choose_demo_profile():
    from backend.product_info import PRODUCT_INFO

    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '使用示例产品资料生成描述', 'target_selector': ''
    }, 'id': 'use-demo-profile', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"describe"}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    sid = service.create_session()

    result = await events(service.message(sid, '使用示例产品资料生成描述', '', 0))

    assert any(event['type'] == 'confirmation' for event in result)
    assert service.sessions[sid].pending['_product_info'] == PRODUCT_INFO


@pytest.mark.asyncio
async def test_uploaded_image_for_new_description_is_asset_not_image_replacement():
    uploaded = {'name': 'pump.png', 'url': '/uploads/' + 'a' * 32 + '.png', 'visual_notes': '可观察到泵体外观'}
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '根据上传的产品图生成产品详情',
        'image_intent': 'page_asset', 'target_selector': ''
    }, 'id': 'describe-with-image', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"reply"}')])
    generated_args = []

    async def generator(source, args, repair):
        generated_args.append(args)
        url = args['uploaded_images'][0]['url']
        return f'<html><head></head><body><img src="{url}" alt="Pump"><p>Pump overview.</p></body></html>'

    service = DemoService(model=ScriptedModel(responses=[proposal, AIMessage(content='')]),
                          intent_model=router, generator=generator)
    sid = service.create_session()
    result = await events(service.message(sid, '根据上传的产品图生成产品详情', '', 0, uploaded_images=[uploaded]))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert operation['image_replacements'] == []
    result = await events(service.confirm(sid, operation['id'], '', 0))
    applied = next(event for event in result if event['type'] == 'applied')
    assert '/uploads/' + 'a' * 32 + '.png' in applied['html']
    assert generated_args[0]['uploaded_images'] == [uploaded]


@pytest.mark.asyncio
async def test_confirmation_uses_specific_agent_plan_for_image_actions():
    uploaded_url = '/uploads/' + 'b' * 32 + '.png'
    uploaded = {'name': 'feature-layout.png', 'url': uploaded_url,
                'visual_notes': '三个深色信息卡片，橙色强调标签和细分隔线',
                'visual_analysis_status': 'available'}
    plan = ('在 Key Features 模块下方插入这张图，沿用当前模块的留白和宽度；保留现有文案与其他区域，') * 2
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '把参考图插在 Key Features 模块下方。',
        'image_intent': 'insert', 'target_selector': '#features',
        'image_target_selector': '#features',
        'image_insertions': [{'src': uploaded_url, 'alt': ''}],
        'execution_plan': plan,
    }, 'id': 'specific-image-plan', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))
    source = '<html><body><section id="features"><h2>Key Features</h2><p>Durable.</p></section></body></html>'

    result = await events(service.message(service.create_session(), '把参考图插在 Key Features 模块下方。',
                                          source, 0, uploaded_images=[uploaded]))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['summary'] == plan
    assert operation['execution_plan'] == plan


@pytest.mark.asyncio
async def test_mixed_image_roles_keep_reference_and_insert_assets_separate(monkeypatch):
    from backend.config import Settings

    async def responsive(*_args, **_kwargs):
        return None
    monkeypatch.setattr('backend.service.check_responsive_layout', responsive)
    reference = {'name': 'style.png', 'url': '/uploads/' + 'a' * 32 + '.png',
                'visual_notes': '三列深色卡片和橙色标签', 'visual_analysis_status': 'available'}
    insert = {'name': 'product.png', 'url': '/uploads/' + 'b' * 32 + '.png',
              'visual_notes': '不锈钢离心泵产品图', 'visual_analysis_status': 'available'}
    plan = '参考第一张图的深色卡片和橙色强调，将第二张产品图插入 Product Overview 下方；保留原文案和其他模块。'
    proposal = {
        'task_type': 'relayout', 'requirements': '参考第一张图的样式，并将第二张产品图放入 Product Overview。',
        'image_intent': 'mixed', 'reference_image_urls': [reference['url']],
        'image_insertions': [{'src': insert['url'], 'alt': ''}],
        'image_target_selector': '#overview', 'layout_change_required': True,
        'execution_plan': plan,
    }

    class FakeHermes:
        async def respond(self, *_args, **_kwargs):
            return {'kind': 'proposal', 'proposal': proposal, 'text': plan}

    source = ('<html><body><section id="overview"><h2>Product Overview</h2>'
              '<p>Original copy.</p></section><section><h2>Specifications</h2><p>Details.</p></section></body></html>')
    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes()
    sid = service.create_session()

    result = await events(service.message(
        sid, '参考第一张图的样式，把第二张产品图放到 Product Overview 下方。',
        source, 0, uploaded_images=[reference, insert]))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['image_intent'] == 'mixed'
    assert operation['reference_image_urls'] == [reference['url']]
    assert [item['url'] for item in operation['uploaded_images']] == [reference['url'], insert['url']]
    assert operation['summary'] == plan

    generator_args = []

    async def generator(current_html, args, _repair):
        generator_args.append(args)
        addition = f'<img src="{insert["url"]}" alt="">'
        return current_html.replace('</section>', addition + '</section>', 1)

    service.generator = generator
    applied = await events(service.confirm(sid, operation['id'], source, 0))
    assert any(event['type'] == 'applied' for event in applied), applied
    assert [image['url'] for image in generator_args[0]['reference_images']] == [reference['url']]
    assert [image['url'] for image in generator_args[0]['uploaded_images']] == [insert['url']]


@pytest.mark.asyncio
async def test_local_layout_range_and_mixed_image_roles_survive_confirmation_and_application(monkeypatch):
    from backend.config import Settings
    from backend.validation import apply_image_operations, parse

    async def no_responsive_errors(*_args, **_kwargs):
        return None
    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)

    reference = {'name': 'layout.png', 'url': '/uploads/' + 'e' * 32 + '.png',
                 'visual_notes': 'Three balanced dark columns.', 'visual_analysis_status': 'available'}
    product = {'name': 'pump.png', 'url': '/uploads/' + 'f' * 32 + '.png',
               'visual_notes': 'Stainless steel pump product photo.', 'visual_analysis_status': 'available'}
    plan = '参考布局图重排 Features 区域，并在该区域加入产品图；规格区域和现有文案保持不变。'
    proposal = {
        'task_type': 'relayout',
        'requirements': '参考布局图重排 Features 区域，并在该区域加入产品图。',
        'image_intent': 'mixed',
        'reference_image_urls': [reference['url']],
        'image_insertions': [{'src': product['url'], 'alt': ''}],
        'layout_range_start_selector': '#features-title',
        'layout_range_end_selector': '#features-copy',
        'layout_target_selector': '',
        'scoped_layout_after': False,
        'layout_change_required': True,
        'execution_plan': plan,
    }

    class FakeHermes:
        async def respond(self, *_args, **_kwargs):
            return {'kind': 'proposal', 'proposal': proposal, 'text': plan}

    source = ('<html><body><h2 id="features-title">Features</h2>'
              '<p id="features-copy">Durable construction.</p>'
              '<h2 id="specs-title">Specifications</h2><p>Voltage: Configurable</p></body></html>')
    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes()
    sid = service.create_session()

    result = await events(service.message(
        sid, '参考布局图重排 Features 区域，并在该区域加入产品图。', source, 0,
        uploaded_images=[reference, product]))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['scoped_layout_after'] is True
    assert operation['reference_image_urls'] == [reference['url']]
    assert [image['url'] for image in operation['uploaded_images']] == [reference['url'], product['url']]
    assert operation['image_target_selector']
    wrapped, _wrapper_selector = __import__(
        'backend.module_ranges', fromlist=['wrap_target_range']).wrap_target_range(
            source, '#features-title', '#features-copy')
    selected = __import__('backend.validation', fromlist=['parse']).parse(wrapped).select(
        operation['image_target_selector'])
    assert len(selected) == 1
    assert selected[0].has_attr('data-uee-local-range')

    stage_args = []

    async def generator(current_html, args, _repair):
        stage_args.append(args)
        doc = parse(current_html)
        target = doc.select_one(args['target_selector'])
        target['style'] = 'display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px'
        return str(apply_image_operations(
            doc, args['image_target_selector'], insertions=args['image_insertions'],
            requirements=args['requirements']))

    service.generator = generator
    applied_events = await events(service.confirm(sid, operation['id'], source, 0))
    applied = next(event['html'] for event in applied_events if event['type'] == 'applied')
    applied_doc = parse(applied)

    assert stage_args[0]['reference_images'][0]['visual_notes'] == 'Three balanced dark columns.'
    assert stage_args[0]['uploaded_images'][0]['url'] == product['url']
    assert applied_doc.select_one('section[data-uee-local-range]') is None
    assert applied_doc.select_one('section img')['src'] == product['url']
    assert applied_doc.select_one('#specs-title').find_next_sibling('p').get_text(strip=True) == 'Voltage: Configurable'


@pytest.mark.asyncio
async def test_reference_upload_analysis_failure_is_retained_for_agent_resolution():
    from types import SimpleNamespace
    from backend.main import analyze_uploaded_images

    uploads = [{'name': 'reference.png', 'url': '/uploads/' + 'c' * 32 + '.png'}]

    async def fail(_images):
        raise TimeoutError('vision service timed out')

    analyzed = await analyze_uploaded_images(
        uploads, [SimpleNamespace(model_dump=lambda: {'name': 'reference.png'})], fail)

    assert analyzed[0]['url'] == uploads[0]['url']
    assert analyzed[0]['visual_analysis_status'] == 'failed'
    assert analyzed[0]['visual_notes'] == ''


@pytest.mark.asyncio
async def test_upload_context_survives_an_intervening_direct_reply():
    uploaded = {'name': 'layout.png', 'url': '/uploads/' + 'e' * 32 + '.png',
                'visual_notes': '深色三列卡片', 'visual_analysis_status': 'available'}
    plan = '参考上传图的深色三列卡片风格重排整页，保留原文案和图片。'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '参考刚才上传图的风格重新排版。',
        'image_intent': 'reference', 'layout_change_required': True,
        'execution_plan': plan,
    }, 'id': 'image-context-follow-up', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[AIMessage(content='这张图展示了深色卡片布局。'), proposal]))
    sid = service.create_session()
    source = '<html><body><section><h2>Features</h2><p>Original copy.</p></section></body></html>'

    first = await events(service.message(sid, '这张图是什么风格？', source, 0,
                                         uploaded_images=[uploaded]))
    second = await events(service.message(sid, '按刚才上传图的风格重新排版。', source, 0))

    assert any(event['type'] == 'message' for event in first)
    operation = next(event['operation'] for event in second if event['type'] == 'confirmation')
    assert operation['uploaded_images'] == [uploaded]
    assert operation['reference_image_urls'] == [uploaded['url']]


@pytest.mark.asyncio
async def test_unreadable_reference_image_does_not_become_a_confirmed_edit():
    from backend.tests.test_validation import SOURCE

    uploaded = {'name': 'reference.png', 'url': '/uploads/' + 'f' * 32 + '.png',
                'visual_notes': '', 'visual_analysis_status': 'failed'}
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '参考图重新排版 Key Features。',
        'image_intent': 'reference', 'reference_image_urls': [uploaded['url']],
        'layout_change_required': True,
        'execution_plan': '参考图片重排 Key Features 模块并保留原文案。',
    }, 'id': 'unreadable-reference-image', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal, proposal]))

    result = await events(service.message(
        service.create_session(), '请参考图片重新排版 Key Features。', SOURCE, 0,
        uploaded_images=[uploaded]))

    assert not any(event['type'] == 'confirmation' for event in result)
    assert any(event['type'] == 'message' and '无法可靠读取' in event.get('text', '') for event in result)


@pytest.mark.asyncio
async def test_uploaded_image_can_be_added_to_an_existing_page_before_layout_confirmation(monkeypatch):
    async def responsive(*args, **kwargs):
        return None
    monkeypatch.setattr('backend.service.check_responsive_layout', responsive)
    uploaded_url = '/uploads/' + 'd' * 32 + '.png'
    uploaded = {'name': 'tire.png', 'url': uploaded_url, 'visual_notes': '汽车轮胎产品实拍图'}
    source = ('<html><head></head><body><section><h1>Industrial Tire</h1>'
              '<h2>Product Overview</h2><p>Original product copy.</p>'
              '</section><section><h2>Specifications</h2><p>Original specifications.</p></section>'
              '</body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout',
        'image_intent': 'insert',
        'requirements': '将本轮上传图片插入到最合适的产品模块，并结合图片调整页面布局，原有文案、表格和链接保持不变。',
        'image_insertions': [], 'layout_change_required': True,
    }, 'id': 'add-uploaded-image', 'type': 'tool_call'}])
    generator_args = []

    async def generator(source_html, args, repair):
        generator_args.append(args)
        return source_html.replace('</body>', f'<img src="{uploaded_url}" alt=""></body>')

    service = DemoService(model=ScriptedModel(responses=[proposal]), generator=generator)

    sid = service.create_session()
    result = await events(service.message(
        sid, '把这张图片插入到合适的模块，加入图片后调整整体排版。',
        source, 0, uploaded_images=[uploaded], responsive_widths=[390, 640],
    ))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'relayout'
    assert operation['layout_change_required'] is True
    assert operation['image_insertions'] == [{'src': uploaded_url, 'alt': ''}]
    assert operation['uploaded_images'] == [uploaded]
    assert '上传图片' in operation['summary']

    applied_events = await events(service.confirm(sid, operation['id'], source, 0))
    applied = next(event for event in applied_events if event['type'] == 'applied')
    assert generator_args[0]['image_insertions'] == [{'src': uploaded_url, 'alt': ''}]
    assert generator_args[0]['uploaded_images'] == [uploaded]
    assert [(image.get('src'), image.get('alt'))
            for image in __import__('backend.validation', fromlist=['parse']).parse(applied['html']).body.find_all('img')] == [
                (uploaded_url, ''),
            ]


@pytest.mark.asyncio
async def test_uploaded_image_survives_a_placement_clarification_answer():
    uploaded_url = '/uploads/' + 'f' * 32 + '.png'
    uploaded = {'name': 'tire.png', 'url': uploaded_url, 'visual_notes': '轮胎实拍图'}
    source = '<html><head></head><body><section><h1>Tire</h1><p>Existing copy.</p></section></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout',
        'image_intent': 'insert',
        'requirements': '将先前上传的图片放入合适模块并调整整体布局，原文保持不变。',
        'image_insertions': [], 'layout_change_required': True,
    }, 'id': 'clarified-image-placement', 'type': 'tool_call'}])
    clarification = AIMessage(content=json.dumps({
        'type': 'clarification',
        'question': '这张图片应放在哪个模块？',
        'options': [
            {'label': 'Product Overview 下方（推荐）', 'recommended': True},
            {'label': '规格信息前', 'recommended': False},
            {'label': '页面底部', 'recommended': False},
        ],
    }, ensure_ascii=False))
    service = DemoService(model=ScriptedModel(responses=[
        clarification, proposal,
    ]))
    sid = service.create_session()

    first = await events(service.message(
        sid, '把我刚上传的图片插入到合适位置，并调整整体布局。', source, 0,
        uploaded_images=[uploaded],
    ))
    clarification_event = next(event for event in first if event['type'] == 'clarification')

    second = await events(service.message(
        sid, 'Product Overview 下方', source, 0,
        clarification_id=clarification_event['clarification']['id'],
    ))

    operation = next(event['operation'] for event in second if event['type'] == 'confirmation')
    assert operation['image_insertions'] == [{'src': uploaded_url, 'alt': ''}]
    assert operation['uploaded_images'] == [uploaded]


def test_uploaded_context_continues_through_any_agent_clarification():
    from backend.service import answers_pending_clarification

    clarification = [
        {'role': 'user', 'content': '请根据我上传的资料帮我调整详情页。'},
        {'role': 'assistant', 'content': '你希望重点突出产品特点还是采购信息？'},
        {'role': 'user', 'content': '采购信息。'},
    ]
    ordinary_reply = [
        {'role': 'user', 'content': '请根据我上传的资料帮我调整详情页。'},
        {'role': 'assistant', 'content': '已完成，结果已应用到编辑器。'},
        {'role': 'user', 'content': '再把标题改成蓝色。'},
    ]

    assert answers_pending_clarification(clarification, has_pending_context=True)
    assert not answers_pending_clarification(clarification, has_pending_context=False)
    assert not answers_pending_clarification(ordinary_reply, has_pending_context=True)


@pytest.mark.asyncio
async def test_agent_can_clarify_ambiguous_image_placement_before_proposing():
    uploaded_url = '/uploads/' + '1' * 32 + '.png'
    uploaded = {'name': 'reference.jpg', 'url': uploaded_url, 'visual_notes': '用户上传的参考图'}
    source = '<html><head></head><body><h1>Product</h1><p>Existing copy.</p></body></html>'
    clarification = AIMessage(content=json.dumps({
        'type': 'clarification',
        'question': '你希望把图片加到哪个内容区域？',
        'options': [
            {'label': '产品介绍正文后（推荐）', 'recommended': True},
            {'label': '规格信息前', 'recommended': False},
            {'label': '页面底部', 'recommended': False},
        ],
    }, ensure_ascii=False))
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '把图片插入产品介绍正文后。',
        'image_intent': 'insert', 'image_target_selector': 'p', 'target_selector': 'p',
        'image_insertions': [{'src': uploaded_url, 'alt': ''}],
    }, 'id': 'insert-uploaded-image', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[clarification, proposal]))
    sid = service.create_session()
    result = await events(service.message(sid, '加上这张图', source, 0, uploaded_images=[uploaded]))

    # The upload authorizes the asset, while the Agent owns the decision to ask
    # about a material placement choice before creating a proposal.
    assert not any(event['type'] == 'confirmation' for event in result)
    question = next(event for event in result if event['type'] == 'clarification')
    continued = await events(service.message(sid, '产品介绍正文后', source, 0,
                                             clarification_id=question['clarification']['id']))
    operation = next(event['operation'] for event in continued if event['type'] == 'confirmation')
    assert operation['image_intent'] == 'insert'
    assert operation['image_insertions'] == [{'src': uploaded_url, 'alt': ''}]
    assert operation['image_target_selector'] == 'body > p:nth-of-type(1)'


@pytest.mark.asyncio
async def test_agent_cannot_insert_an_image_not_in_the_user_supplied_assets():
    uploaded_url = '/uploads/' + '2' * 32 + '.png'
    unauthorized_url = '/uploads/' + '3' * 32 + '.png'
    uploaded = {'name': 'reference.jpg', 'url': uploaded_url, 'visual_notes': '用户上传的参考图'}
    source = '<html><head></head><body><h1>Product</h1></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '将用户上传的图片加入页面。',
        'image_intent': 'insert',
        'image_insertions': [{'src': unauthorized_url, 'alt': ''}],
        'layout_change_required': True,
    }, 'id': 'insert-unprovided-image', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))

    result = await events(service.message(
        service.create_session(), '加上这张图', source, 0, uploaded_images=[uploaded]))

    assert not any(event['type'] == 'confirmation' for event in result)
    assert any(event['type'] in {'error', 'clarification', 'message'} for event in result)


@pytest.mark.asyncio
async def test_agent_thread_is_rebuilt_after_clarification_while_history_is_retained():
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '把标题改红', 'target_selector': '#title',
        'style_changes': {'color': 'red'}
    }, 'id': 'clarified-style', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[
        AIMessage(content='{"decision":"reply"}'),
        AIMessage(content='{"decision":"execute","task_type":"modify","style_only":true,"style_changes":{"color":"red"}}'),
    ])
    model = ScriptedModel(responses=[AIMessage(content='请说明具体修改内容。'), proposal])
    service = DemoService(model=model, intent_model=router)
    sid = service.create_session()
    initial_thread = service.sessions[sid].thread_id
    first = await events(service.message(sid, '我想修改一下', '<html><head></head><body><h1 id="title">Title</h1></body></html>', 0))
    first_thread = service.sessions[sid].thread_id
    assert any(event['type'] == 'message' for event in first)
    assert first_thread != initial_thread
    assert service.sessions[sid].fresh is True
    second = await events(service.message(sid, '把标题改红', '<html><head></head><body><h1 id="title">Title</h1></body></html>', 0))
    assert service.sessions[sid].thread_id == first_thread
    assert any(event['type'] == 'confirmation' for event in second)


@pytest.mark.asyncio
async def test_page_wide_visual_request_stops_safely_when_agent_cannot_fix_style_type_conflict():
    source = '<html><head></head><body><h1>Title</h1><p>Overview</p><img src="/pump.svg" alt="Pump"></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '请保留当前构图、模块顺序和图文位置，仅优化字体层级、配色与视觉重点。', 'target_selector': 'body',
        'style_rules': [{'selector': 'body', 'style_changes': {'font-family': 'Arial', 'color': '#1f2937'}}]
    }, 'id': 'whole-page-visual', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"modify","style_only":true}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)

    sid = service.create_session()
    result = await events(service.message(sid, '请保留当前构图、模块顺序和图文位置，仅优化字体层级、配色与视觉重点。', source, 0))

    assert not any(event['type'] == 'confirmation' for event in result)
    assert any(event['type'] in {'message', 'clarification'} for event in result)
    assert service.sessions[sid].html == source


def test_description_target_resolver_finds_first_paragraph_after_named_heading_and_exact_quoted_copy():
    from backend.service import resolve_description_target
    source = ('<html><head></head><body><section><h2>Product Overview</h2>'
              '<p id="overview">The current overview text.</p><p>Other paragraph.</p></section></body></html>')

    assert resolve_description_target(source, '扩写“Product Overview”下第一段') == '#overview'
    assert resolve_description_target(source, '扩写这段：“The current overview text.”') == '#overview'


def test_description_target_resolver_handles_first_paragraph_copy_direction_without_expansion_keyword():
    from backend.service import resolve_description_target

    source = ('<html><head></head><body><h1>Industrial Pump</h1>'
              '<p id="first-copy">Reliable fluid transfer.</p>'
              '<p id="second-copy">Stainless steel construction.</p></body></html>')
    assert resolve_description_target(source, '第一段写得更朴实一些，面向 B2B 采购') == '#first-copy'


def test_short_clarification_uses_original_copy_target_when_agent_omits_scope_and_selector():
    from backend.service import clarification_context_request, normalize_description_context

    source = ('<html><body><h1>Industrial Pump</h1>'
              '<p id="first-copy">Reliable fluid transfer.</p>'
              '<p id="second-copy">Stainless steel construction.</p></body></html>')
    history = [
        {'role': 'user', 'content': '第一段文本朴实一些，B2B一些，吸引海外采购'},
        {'role': 'assistant', 'content': '请明确提供需要替换的原文和新文案。'},
    ]
    active_request = clarification_context_request(history, '拓写')
    args = {'task_type': 'describe', 'requirements': '拓写', 'target_selector': ''}

    normalize_description_context(args, source, active_request, history, '拓写')

    assert args['content_scope'] == 'target'
    assert args['target_selector'] == '#first-copy'


def test_image_placement_phrase_is_not_inferred_as_description_scope():
    from backend.service import normalize_description_context

    source = ('<html><body><h1>Product Overview</h1>'
              '<p id="intro">Existing overview.</p></body></html>')
    args = {
        'task_type': 'describe', 'requirements': '把上传图片放在第一段下面，适配布局',
        'target_selector': '', 'content_scope': None,
        'image_insertions': [{'src': '/uploads/product.png', 'alt': ''}],
    }

    normalize_description_context(
        args, source, args['requirements'], [], args['requirements'])

    assert args['content_scope'] is None
    assert args['target_selector'] == ''


@pytest.mark.asyncio
async def test_short_copy_clarification_answer_inherits_target_and_original_direction():
    from backend.validation import parse

    source = ('<html><head></head><body><h1>Industrial Pump</h1>'
              '<p id="first-copy">Reliable fluid transfer.</p>'
              '<p id="second-copy">Stainless steel construction.</p></body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '拓写', 'target_selector': '',
    }, 'id': 'copy-clarification-followup', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))
    sid = service.create_session()
    service.sessions[sid].history = [
        {'role': 'user', 'content': '第一段文本朴实一些，B2B一些，吸引海外采购'},
        {'role': 'assistant', 'content': '请明确提供需要替换的原文和新文案。'},
    ]

    result = await events(service.message(sid, '拓写', source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert len(parse(source).select(operation['target_selector'])) == 1
    assert parse(source).select_one(operation['target_selector']).get('id') == 'first-copy'
    assert 'B2B' in operation['requirements']
    assert '吸引海外采购' in operation['requirements']
    assert operation['text_edits'] == []


def test_description_target_resolver_targets_copy_under_named_module_heading():
    from backend.service import resolve_description_target
    source = ('<html><head></head><body><div><h2>Request a Quote</h2>'
              '<p id="quote-copy">Tell us about your project requirements.</p>'
              '<a href="mailto:sales@example.com">Contact Sales</a></div></body></html>')

    assert resolve_description_target(source, '扩写“Request a Quote”模块的说明') == '#quote-copy'


def test_default_html_module_range_groups_heading_with_following_content_until_next_heading():
    from pathlib import Path
    from backend.module_ranges import resolve_module_layout_range, wrap_target_range

    source = Path('src/sample.html').read_text(encoding='utf-8')
    request = '重新排版“Product Overview”模块：将现有两段介绍整合成一段，并把标题和正文改成左右并列布局。'
    target = resolve_module_layout_range(source, request)
    assert target is not None
    assert target['heading'] == 'Product Overview'

    prepared, selector = wrap_target_range(source, target['start_selector'], target['end_selector'])
    wrapper = __import__('backend.validation', fromlist=['parse']).parse(prepared).select_one(selector)
    assert wrapper is not None
    assert wrapper.h2.get_text(' ', strip=True) == 'Product Overview'
    assert len(wrapper.find_all('p', recursive=False)) == 2
    assert 'Key Features & Benefits' not in wrapper.get_text(' ', strip=True)


def test_first_whole_module_resolves_from_ordinal_request_even_with_layout_guidance():
    from pathlib import Path
    from backend.module_ranges import resolve_module_layout_range, wrap_target_range
    from backend.task_context import layout_resolution_request
    from backend.validation import parse

    source = Path('src/sample.html').read_text(encoding='utf-8')
    request = layout_resolution_request(
        '把第一个整个模块重新排版，标题也要包含。',
        '按参考图加强卡片的层次感。',
        '澄清回答：第一个模块，保留现有文案。',
    )
    target = resolve_module_layout_range(source, request)

    assert target is not None
    assert target['heading'] == 'Product Highlights'
    prepared, selector = wrap_target_range(source, target['start_selector'], target['end_selector'])
    wrapper = parse(prepared).select_one(selector)
    assert wrapper is not None
    assert wrapper.find('h2').get_text(' ', strip=True) == 'Product Highlights'
    assert wrapper.find('ul') is not None
    assert 'Product Overview' not in wrapper.get_text(' ', strip=True)


def test_completed_scoped_operation_removes_internal_range_marker_including_legacy_range_snapshots():
    from backend.module_ranges import unwrap_operation_range_marker, wrap_target_range
    from backend.validation import parse

    source = ('<html><body><h2 id="target">Target</h2><p>Inside.</p>'
              '<h2 id="outside">Outside</h2><p>Unchanged.</p></body></html>')
    wrapped, _selector = wrap_target_range(source, '#target', 'p:nth-of-type(1)')
    args = {'task_type': 'relayout', 'scoped_layout_after': False,
            'layout_range_start_selector': '#target',
            'layout_range_end_selector': 'p:nth-of-type(1)'}

    result = unwrap_operation_range_marker(wrapped, args)

    assert not parse(result).select('[data-uee-local-range]')
    assert 'Unchanged.' in result


@pytest.mark.asyncio
async def test_local_copy_and_layout_request_uses_scoped_describe_operation():
    from backend.validation import parse
    from backend.module_ranges import wrap_target_range

    source = ('<html><head></head><body><div><h1>Pump</h1><p>Intro.</p>'
              '<h2>Product Overview</h2><p>First overview.</p><p>Second overview.</p>'
              '<h2>Specifications</h2><table><tr><td>Voltage</td><td>Configurable</td></tr></table>'
              '</div></body></html>')
    request = '重新排版“Product Overview”模块：将两段介绍整合成一段，并把标题放在左栏、正文放在右栏。'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': request, 'target_selector': '',
        'scoped_layout_after': True,
        'content_requirements': '将“Product Overview”模块现有两段介绍合并成一段，保留原有事实。',
        'layout_requirements': '标题放在左栏、正文放在右栏，只调整“Product Overview”模块。',
        'layout_range_start_selector': 'h2:nth-of-type(1)',
        'layout_range_end_selector': 'p:nth-of-type(3)',
        'layout_target_selector': '', 'content_target_is_layout_range': True,
    }, 'id': 'local-copy-layout', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"reply"}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    sid = service.create_session()
    result = await events(service.message(sid, request, source, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert operation['scoped_layout_after'] is True
    assert operation['target_selector'] != 'body'
    prepared, layout_selector = wrap_target_range(
        source, operation['layout_range_start_selector'], operation['layout_range_end_selector'])
    target = parse(prepared).select_one(operation['target_selector'])
    assert target is not None
    assert parse(prepared).select_one(layout_selector).h2.get_text(strip=True) == 'Product Overview'
    assert 'Specifications' not in target.get_text(' ', strip=True)


@pytest.mark.asyncio
async def test_confirmed_simple_style_uses_program_without_html_generation():
    from backend.generator import QwenGenerator
    source = '<html><head></head><body><h1 id="title" style="color:black">Pump</h1><p>Other content.</p></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '标题改蓝色', 'target_selector': '#title',
        'style_changes': {'color': 'blue'}
    }, 'id': 'style', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"modify","style_only":true,"style_changes":{"color":"blue"}}')])
    class NoHTMLModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('确认后不应调用 HTML 模型')
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router, generator=QwenGenerator(NoHTMLModel()))
    sid = service.create_session()
    result = await events(service.message(sid, '标题改蓝色', source, 0))
    op = next(e['operation'] for e in result if e['type'] == 'confirmation')
    assert op['style_only'] is True
    result = await events(service.confirm(sid, op['id'], source, 0))
    applied = next(e for e in result if e['type'] == 'applied')
    assert 'color:blue' in applied['html']
    assert 'apply_inline_style:program' in applied['tool_trace']


@pytest.mark.asyncio
async def test_distinct_heading_style_rules_are_confirmed_applied_and_validated_together():
    from backend.local_edit import apply_style_rules
    from backend.validation import parse
    source = '<html><head></head><body><section><h1>Product</h1><h2>Overview</h2><h2>Features</h2><p>Body.</p></section></body></html>'
    rules = [
        {'selector': 'h1', 'style_changes': {'color': 'green'}},
        {'selector': 'h2', 'style_changes': {'color': 'black'}},
    ]
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '第一个标题绿色，其他二级标题黑色',
        'target_selector': '', 'style_only': True, 'style_changes': {},
        'style_rules': rules,
    }, 'id': 'multi-style', 'type': 'tool_call'}])
    applied_args = []

    async def program_generator(html, args, repair):
        applied_args.append(args)
        return apply_style_rules(html, args['style_rules'])

    service = DemoService(model=ScriptedModel(responses=[proposal]), generator=program_generator)
    sid = service.create_session()
    proposed = await events(service.message(sid, '第一个标题绿色，其他二级标题黑色', source, 0))
    operation = next(event['operation'] for event in proposed if event['type'] == 'confirmation')
    assert operation['style_only'] is True
    resolved = [parse(source).select(rule['selector']) for rule in operation['style_rules']]
    assert [node.name for group in resolved for node in group] == ['h1', 'h2', 'h2']
    assert [rule['style_changes'] for rule in operation['style_rules']] == [
        {'color': 'green'}, {'color': 'black'}
    ]
    assert '绿色' in operation['summary'] and '黑色' in operation['summary']
    assert applied_args == []

    result = await events(service.confirm(sid, operation['id'], source, 0))
    applied = next(event for event in result if event['type'] == 'applied')
    headings = __import__('backend.validation', fromlist=['parse']).parse(applied['html']).select('h1,h2')
    assert 'color:green' in headings[0]['style']
    assert all('color:black' in heading['style'] for heading in headings[1:])
    assert [rule['style_changes'] for rule in applied_args[0]['style_rules']] == [
        {'color': 'green'}, {'color': 'black'}
    ]
    assert applied['validation']['valid'] is True


@pytest.mark.asyncio
async def test_static_css_properties_keep_program_style_path():
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '标题改蓝并加边框', 'target_selector': '#title',
        'style_changes': {'color': 'blue'}
    }, 'id': 'mixed-style', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"modify","style_only":false,"style_changes":{"color":"blue"}}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    source = '<html><head></head><body><h1 id="title">Pump</h1><p>Other.</p></body></html>'
    result = await events(service.message(service.create_session(), '标题改蓝并加边框', source, 0))
    op = next(e['operation'] for e in result if e['type'] == 'confirmation')
    assert op['style_only'] is True


@pytest.mark.asyncio
async def test_safe_border_style_uses_programmatic_style_path():
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '标题增加边框', 'target_selector': '#title',
        'style_changes': {'border': '2px solid blue'}
    }, 'id': 'border', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"modify","style_only":true,"style_changes":{"border":"2px solid blue"}}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    source = '<html><head></head><body><h1 id="title">Pump</h1><p>Other.</p></body></html>'
    result = await events(service.message(service.create_session(), '标题增加边框', source, 0))
    op = next(e['operation'] for e in result if e['type'] == 'confirmation')
    assert op['style_only'] is True
    assert op['style_changes'] == {'border': '2px solid blue'}


@pytest.mark.asyncio
async def test_safe_border_style_rule_uses_programmatic_edit_without_html_generation():
    source = '<html><head></head><body><table><tbody><tr><td>Power</td><td>750 W</td></tr></tbody></table><p>Keep this.</p></body></html>'
    rules = [{'selector': 'table', 'style_changes': {'border': '1px solid #cbd5e1'}}]
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '表格加入风格线', 'target_selector': 'table',
        'style_rules': rules, 'style_changes': {'border': '1px solid #cbd5e1'}
    }, 'id': 'table-lines', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content=__import__('json').dumps({
        'decision': 'execute', 'task_type': 'modify', 'style_only': True, 'style_rules': rules
    }, ensure_ascii=False))])
    calls = []
    async def local_style_generator(html, args, repair):
        calls.append(args)
        from backend.local_edit import apply_style_rules
        return apply_style_rules(html, args['style_rules'])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router, generator=local_style_generator)
    sid = service.create_session()
    proposed = await events(service.message(sid, '表格加入风格线', source, 0))
    operation = next(event['operation'] for event in proposed if event['type'] == 'confirmation')
    assert operation['task_type'] == 'modify'
    assert operation['style_only'] is True
    from backend.validation import parse
    assert all(node.name == 'table' for node in parse(source).select(operation['style_rules'][0]['selector']))
    assert operation['style_rules'][0]['style_changes'] == {'border': '1px solid #cbd5e1'}
    assert operation['target_selector'] == ''
    assert calls == []
    result = await events(service.confirm(sid, operation['id'], source, 0))
    applied = next(event for event in result if event['type'] == 'applied')
    assert 'border:1px solid #cbd5e1' in applied['html']
    assert calls
    from backend.validation import parse
    assert all(node.name == 'table' for node in parse(source).select(calls[0]['style_rules'][0]['selector']))
    assert calls[0]['style_rules'][0]['style_changes'] == {'border': '1px solid #cbd5e1'}


@pytest.mark.asyncio
async def test_unrelated_product_with_own_facts_uses_no_demo_pump_profile():
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': 'Generate product details',
    }, 'id': 'laser-description', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"describe"}')])
    captured = []

    async def generator(source, args, repair):
        captured.append(args)
        return '<html><body><h1>Industrial Fiber Laser Cutter FL-3000</h1><p>3000 W laser power; 1500 mm cutting width.</p></body></html>'

    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router, generator=generator)
    sid = service.create_session()
    facts = '为工业光纤激光切割机生成详情，型号：FL-3000；功率：3000 W；切割幅面：1500 mm。'
    proposed = await events(service.message(sid, facts, '', 0))
    operation = next(event['operation'] for event in proposed if event['type'] == 'confirmation')

    assert 'product_info' not in operation
    result = await events(service.confirm(sid, operation['id'], '', 0))
    assert next(event for event in result if event['type'] == 'applied')
    assert captured and captured[0]['product_info'] == {}


@pytest.mark.asyncio
async def test_nonempty_html_expansion_uses_document_without_demo_conflict():
    source = '<html><body><h1>Laser Cutter FL-3000</h1><p id="intro">Power: 3000 W</p></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '扩写产品介绍', 'target_selector': '#intro'
    }, 'id': 'html-source-only', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"describe"}')])
    service = DemoService(model=ScriptedModel(responses=[proposal]), intent_model=router)
    sid = service.create_session()
    result = await events(service.message(sid, '扩写 Product Overview 的介绍', source, 0))
    assert any(event['type'] == 'confirmation' for event in result)
    assert service.sessions[sid].pending['_product_info'] == {}




@pytest.mark.asyncio
async def test_uploaded_image_replacement_waits_for_confirmation_then_applies():
    from backend.tests.test_validation import SOURCE
    uploaded_url = '/uploads/' + 'a' * 32 + '.png'
    source = SOURCE.replace('</article>', '<img src="/other.svg" alt="Other"> </article>')
    clarification = AIMessage(content=json.dumps({
        'type': 'clarification',
        'question': '详情里有多张图片，你要替换哪一张？',
        'options': [
            {'label': '第一张产品图（推荐）', 'recommended': True},
            {'label': '第二张图片', 'recommended': False},
            {'label': '其他图片', 'recommended': False},
        ],
    }, ensure_ascii=False))
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '将第一张产品图替换为本轮上传的新产品图。',
        'image_intent': 'replace', 'target_selector': 'img[src="/pump.svg"]',
        'image_replacements': [{'selector': 'img[src="/pump.svg"]', 'src': uploaded_url}],
    }, 'id': 'image-replace', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[clarification, proposal]))
    sid = service.create_session()
    uploads = [{'name': 'new.png', 'url': uploaded_url}]
    result = await events(service.message(sid, '用上传的新产品图替换现有产品图', source, 0, uploaded_images=uploads))
    assert not any(event['type'] == 'confirmation' for event in result)
    clarification = next(event['clarification'] for event in result if event['type'] == 'clarification')
    proposed = await events(service.message(sid, '第一张产品图', source, 0,
                                            clarification_id=clarification['id']))
    operation = next(event['operation'] for event in proposed if event['type'] == 'confirmation')
    assert operation['image_replacements'][0]['src'] == uploaded_url
    assert operation['image_replacements'][0]['selector'] != 'body'
    assert operation['uploaded_images'] == uploads
    applied_events = await events(service.confirm(sid, operation['id'], source, 0))
    applied = next(event for event in applied_events if event['type'] == 'applied')
    assert uploaded_url in applied['html']
    assert '/other.svg' in applied['html']


def test_exact_text_edit_replaces_every_matching_occurrence_in_confirmed_document_scope():
    from backend.validation import apply_authorized_edits, parse, validate_document

    source = ('<html><body><h1>Energy efficient pump</h1>'
              '<p>Energy efficient water transfer.</p>'
              '<table><tr><th>Feature</th><td>Energy efficient</td></tr></table>'
              '</body></html>')
    selector = 'body'
    candidate = str(apply_authorized_edits(
        parse(source), selector,
        [{'old': 'Energy efficient', 'new': 'Stable'}],
    ))

    assert candidate.count('Stable') == 3
    assert 'water transfer' in candidate
    report = validate_document(
        source, candidate, 'modify', selector,
        [{'old': 'Energy efficient', 'new': 'Stable'}],
    )
    assert report['valid'], report['errors']
    unauthorized = candidate.replace('</body>', '<p>Unconfirmed copy</p></body>')
    rejected = validate_document(
        source, unauthorized, 'modify', selector,
        [{'old': 'Energy efficient', 'new': 'Stable'}],
    )
    assert not rejected['valid']


def test_image_replacement_can_be_validated_with_its_own_target_and_no_content_selector():
    from backend.validation import apply_image_operations, parse, validate_document

    old_url = '/uploads/' + 'a' * 32 + '.png'
    new_url = '/uploads/' + 'b' * 32 + '.png'
    source = (f'<html><body><main><p>Overview</p><img id="hero" src="{old_url}" alt="Pump">'
              '<p>Applications</p><img id="scene" src="/scene.svg" alt="Facility">'
              '</main></body></html>')
    replacements = [{'selector': '#hero', 'src': new_url, 'alt': None}]
    candidate = str(apply_image_operations(
        parse(source), '', replacements, [], [], 'replace the first product image'))

    report = validate_document(
        source, candidate, 'modify', '', [], {}, None, replacements,
    )

    assert report['valid'], report['errors']
    assert new_url in candidate and '/scene.svg' in candidate
    unauthorized = candidate.replace('</main>', '<p>Unconfirmed copy</p></main>')
    rejected = validate_document(
        source, unauthorized, 'modify', '', [], {}, None, replacements,
    )
    assert not rejected['valid']


def test_page_asset_is_compatible_with_explicit_image_insertion_parameters():
    from backend.service import normalize_image_intent

    url = '/uploads/' + 'a' * 32 + '.png'
    args = {
        'image_intent': 'page_asset',
        'image_insertions': [{'src': url, 'alt': ''}],
        'reference_image_urls': [],
    }

    assert normalize_image_intent(args)['image_intent'] == 'insert'


def test_reference_plus_inserted_page_asset_keeps_both_image_roles():
    from backend.service import normalize_image_intent

    args = {
        'image_intent': 'page_asset',
        'image_insertions': [{'src': '/uploads/' + 'a' * 32 + '.png', 'alt': ''}],
        'reference_image_urls': ['/uploads/' + 'b' * 32 + '.png'],
    }

    assert normalize_image_intent(args)['image_intent'] == 'mixed'


@pytest.mark.asyncio
async def test_local_generated_content_can_target_a_confirmed_sibling_range():
    from backend.tests.test_workflow import ScriptedModel, events
    from backend.validation import parse

    source = ('<html><body><main><h1>Pump</h1><h2 id="intro">Product Overview</h2>'
              '<p id="copy">Existing introduction.</p><h2 id="specs">Specifications</h2>'
              '<table><tr><th>Parameter</th><th>Value</th></tr><tr><td>Voltage</td><td>Configurable</td></tr></table>'
              '<h2>Applications</h2><p>Industrial water systems.</p></main></body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '在产品介绍后、参数表之前增加产品优势介绍。',
        'content_scope': 'target', 'target_selector': '', 'content_target_is_layout_range': True,
        'layout_range_start_selector': '#intro', 'layout_range_end_selector': '#copy',
        'execution_plan': '在产品介绍段落后、技术参数表前增加产品优势小节，其他内容保持不变。',
    }, 'id': 'local-copy-range', 'type': 'tool_call'}])

    async def generator(current, args, repair):
        doc = parse(current)
        target = doc.select_one(args['target_selector'])
        target.append(doc.new_tag('h3'))
        target.h3.string = 'Product Benefits'
        paragraph = doc.new_tag('p')
        paragraph.string = 'Compact construction supports straightforward installation.'
        target.append(paragraph)
        return str(doc)

    service = DemoService(model=ScriptedModel(responses=[proposal]), generator=generator)
    sid = service.create_session()
    events_out = await events(service.message(sid, '在产品介绍后、参数表之前增加产品优势介绍。', source, 0))
    operation = next(event['operation'] for event in events_out if event['type'] == 'confirmation')

    assert operation['content_target_is_layout_range'] is True
    assert operation['target_selector'] and operation['target_selector'] != 'body'

    applied = await events(service.confirm(sid, operation['id'], source, 0))
    final_html = next(event['html'] for event in applied if event['type'] == 'applied')
    result = parse(final_html)
    assert result.select_one('#intro').find_next_sibling('h3').get_text(strip=True) == 'Product Benefits'
    assert result.select_one('#copy').get_text(strip=True) == 'Existing introduction.'
    assert result.select_one('#specs').find_previous_sibling('p').get_text(strip=True).startswith('Compact construction')
    assert not result.select('[data-uee-local-range]')


@pytest.mark.asyncio
async def test_confirmed_exact_text_edit_uses_deterministic_path_and_preserves_markup():
    from backend.service import RunContext
    from backend.validation import parse

    source = ('<!doctype html><html><body><main><h1>High efficiency pump</h1>'
              '<p style="color:#174ea6">High efficiency supports clean-water transfer.</p>'
              '<table><tr><th>Feature</th><td>High efficiency</td></tr></table></main></body></html>')
    args = {
        'task_type': 'modify', 'requirements': 'Replace the exact phrase and preserve the rest.',
        'target_selector': 'body', 'text_edits': [{'old': 'High efficiency', 'new': 'Stable performance'}],
        'style_changes': {}, 'style_rules': [], 'image_replacements': [], 'image_insertions': [],
        'image_deletions': [], 'table_columns': None, 'style_only': False,
    }
    calls = []

    async def generator(current, operation, repair):
        calls.append(operation)
        return current

    service = DemoService(model=ScriptedModel(responses=[]), generator=generator)
    context = RunContext(source=source, emit=lambda event: None, authorized=args, single_pass=True)

    await service.execute(context, args, generator)

    assert context.candidate and not context.failure, context.failure
    assert not calls
    result = parse(context.candidate)
    assert result.h1.get_text(strip=True) == 'Stable performance pump'
    assert result.select_one('p').get_text(strip=True) == 'Stable performance supports clean-water transfer.'
    assert result.select_one('p')['style'] == 'color:#174ea6'
    assert result.select_one('table td').get_text(strip=True) == 'Stable performance'


@pytest.mark.asyncio
async def test_combined_confirmed_copy_style_and_image_changes_use_latest_structured_snapshot():
    from backend.service import RunContext
    from backend.validation import parse

    image_url = '/uploads/' + 'b' * 32 + '.png'
    source = ('<!doctype html><html><body><main><section id="overview"><h2>Overview</h2>'
              '<p id="copy" style="margin:0">Very efficient.</p></section>'
              '<img id="product" src="/uploads/old.png" alt="Pump" style="width:240px">'
              '<p id="preserve">Keep this unchanged.</p></main></body></html>')
    args = {
        'task_type': 'modify', 'requirements': 'Replace the phrase, bold the copy, and replace the product photo.',
        'target_selector': '#copy', 'text_edits': [{'old': 'Very efficient.', 'new': 'Stable and reliable.'}],
        'style_changes': {'font-weight': '700'}, 'style_rules': [],
        'image_replacements': [{'selector': '#product', 'src': image_url, 'alt': None}],
        'image_insertions': [], 'image_deletions': [], 'table_columns': None,
        'style_only': False, 'image_intent': 'replace',
    }
    calls = []

    async def generator(current, operation, repair):
        calls.append(operation)
        return current

    service = DemoService(model=ScriptedModel(responses=[]), generator=generator)
    context = RunContext(source=source, emit=lambda event: None, authorized=args,
                         uploaded_images=[{'name': 'new.png', 'url': image_url}], single_pass=True)

    await service.execute(context, args, generator)

    assert context.candidate and not context.failure, context.failure
    assert not calls
    result = parse(context.candidate)
    assert result.select_one('#copy').get_text(strip=True) == 'Stable and reliable.'
    assert 'font-weight:700' in result.select_one('#copy').get('style', '')
    assert result.select_one('#product')['src'] == image_url
    assert result.select_one('#product')['alt'] == 'Pump'
    assert result.select_one('#preserve').get_text(strip=True) == 'Keep this unchanged.'


def test_description_target_resolver_matches_an_unquoted_heading_reference():
    from backend.service import resolve_description_target
    source = ('<html><body><main><h1>Pump</h1><h2>产品介绍</h2>'
              '<p id="intro-copy">Existing overview.</p><h2>技术参数</h2><p>220 V</p></main></body></html>')

    assert resolve_description_target(source, '把产品介绍改写得更专业。') == '#intro-copy'


@pytest.mark.asyncio
async def test_rendered_style_check_respects_overlapping_css_shorthand_cascade():
    from backend.local_edit import apply_style_rules, check_rendered_styles

    source = ('<html><body><table id="specs"><tr><th>Parameter</th><td>Value</td></tr>'
              '</table></body></html>')
    rules = [
        {'selector': '#specs th, #specs td',
         'style_changes': {'border': '1px solid #dcdcdc'}},
        {'selector': '#specs th', 'style_changes': {'border-color': '#1b3a6b'}},
    ]
    candidate = apply_style_rules(source, rules)

    await check_rendered_styles(candidate, '', {}, 800, rules)


@pytest.mark.asyncio
async def test_rendered_style_check_accepts_centering_rules_for_a_product_image():
    from backend.local_edit import apply_style_rules, check_rendered_styles

    source = ('<html><body><main style="width:900px"><img id="product" '
              'src="/pump.svg" style="width:240px;height:120px"></main></body></html>')
    rules = [{'selector': '#product', 'style_changes': {
        'border-radius': '12px', 'display': 'block',
        'margin-left': 'auto', 'margin-right': 'auto',
    }}]
    candidate = apply_style_rules(source, rules)

    await check_rendered_styles(candidate, '#product', rules[0]['style_changes'], 1000)


@pytest.mark.asyncio
async def test_rendered_style_check_accepts_auto_margins_for_unloaded_responsive_image():
    from backend.local_edit import apply_style_rules, check_rendered_styles

    source = ('<!doctype html><html lang="en"><head><meta charset="utf-8"></head><body>'
              '<main style="max-width:1000px;margin:auto;font:16px Arial;line-height:1.6">'
              '<h1>Industrial Pump</h1><p>Overview text.</p>'
              '<img id="product" src="/uploads/pump-installation.png" alt="First product image">'
              '<p>Middle section.</p><img src="/uploads/industrial-pump.png" alt="Application image">'
              '<p>Final text.</p></main></body></html>')
    rules = [{'selector': '#product', 'style_changes': {
        'display': 'block', 'max-width': '100%',
        'margin-left': 'auto', 'margin-right': 'auto',
    }}]
    rules[0]['selector'] = 'body > main:nth-of-type(1) > img:nth-of-type(1)'
    candidate = apply_style_rules(source, rules)

    await check_rendered_styles(candidate, '#product', rules[0]['style_changes'], 1000)


@pytest.mark.asyncio
async def test_rendered_style_check_accepts_auto_height_on_an_unloaded_image():
    from backend.local_edit import apply_style_rules, check_rendered_styles

    source = ('<html><body><img id="product" src="/uploads/missing-image.png" '
              'style="width:280px;height:160px"></body></html>')
    rules = [{'selector': '#product', 'style_changes': {
        'width': '100%', 'max-width': '280px', 'height': 'auto',
    }}]

    candidate = apply_style_rules(source, rules)

    await check_rendered_styles(candidate, '#product', rules[0]['style_changes'], 390)


def test_relayout_restores_a_protected_heading_moved_into_paragraph_copy():
    from backend.content_lock import lock_text, restore_semantic_blocks, restore_text, semantic_block_errors
    from backend.validation import parse

    source = ('<html><body><h2 id="features-title">Key Features</h2>'
              '<p>Corrosion-resistant construction.</p><h2>Product Overview</h2>'
              '<p>Stable fluid transfer.</p></body></html>')
    locked, mapping = lock_text(source)
    tokens = list(mapping)
    candidate = locked.replace(
        f'<h2 id="features-title">{tokens[0]}</h2>',
        f'<p>{tokens[0]} Corrosion-resistant construction.</p>',
    )

    restored = restore_semantic_blocks(locked, candidate, mapping)

    assert not semantic_block_errors(locked, restored, mapping)
    doc = parse(restore_text(restored, mapping))
    assert doc.select_one('h2#features-title').get_text(strip=True) == 'Key Features'


def test_fact_check_context_uses_available_image_observations_only_as_appearance_evidence():
    from backend.service import fact_check_context

    context = fact_check_context(
        ['User asks for an English draft.'], {'name': 'Industrial pump'}, [
            {'name': 'pump.png', 'visual_analysis_status': 'available',
             'visual_notes': '```json\n[{"description":"A stainless steel pump with a flanged body."}]\n```'},
            {'name': 'uncertain.png', 'visual_analysis_status': 'failed',
             'visual_notes': 'This must not be treated as evidence.'},
        ],
    )

    assert any('stainless steel pump with a flanged body' in item for item in context)
    appearance_note = next(item for item in context if '可见外观观察' in item)
    assert '不代表规格、性能、认证或承诺' in appearance_note
    assert not any('must not be treated as evidence' in item for item in context)


@pytest.mark.asyncio
async def test_hermes_composite_completion_review_uses_original_source_and_final_candidate(monkeypatch):
    from backend.agent_contract import GenerateArgs
    from backend.service import RunContext

    source = '<html><body><p id="copy">Original overview.</p></body></html>'
    final = '<html><body><article><p id="copy">Rewritten overview.</p></article></body></html>'
    args = GenerateArgs(
        task_type='describe', requirements='Rewrite the copy and reformat the page',
        content_scope='whole_page', relayout_after=True,
        execution_plan='Rewrite the copy, then reformat the page.',
    ).model_dump()

    class Reviewer:
        def __init__(self):
            self.calls = []

        async def _verify_task_completion(self, review_source, candidate, confirmed,
                                          validation_report=None):
            self.calls.append((review_source, candidate, confirmed['execution_plan'],
                               validation_report))

    reviewer = Reviewer()
    service = DemoService(generator=reviewer)

    async def execute_tools(ctx, confirmed, job_id, runtime, **kwargs):
        ctx.candidate = final

    service.execute_with_hermes_tools = execute_tools
    monkeypatch.setattr('backend.service.validate_final_candidate',
                        lambda *_args, **_kwargs: {'valid': True, 'errors': []})
    context = RunContext(source=source, emit=lambda _event: None, authorized=args,
                         responsive_widths=[])

    await service.execute_hermes_task(context, args, 'composite-job', None)

    assert reviewer.calls == [(source, final, args['execution_plan'],
                               {'valid': True, 'errors': []})]


@pytest.mark.asyncio
async def test_final_task_repair_replays_confirmed_operations_from_original_html(monkeypatch):
    from backend.agent_contract import GenerateArgs
    from backend.layout_check import LayoutValidationError
    from backend.service import RunContext

    source = ('<html><body><main><p>Overview</p>'
              '<img src="/uploads/original.png" alt="Product"><p>Details</p></main></body></html>')
    first_candidate = ('<html><body><main><p>Overview</p>'
                       '<img src="/uploads/replacement.png" alt="Product"><p>Details</p>'
                       '<img src="/uploads/inserted.png" alt=""></main></body></html>')
    args = GenerateArgs(
        task_type='relayout',
        requirements='Replace the first image, insert another image, and reformat the page.',
        execution_plan='Replace the first image, insert another image, then reformat the page.',
        layout_requirements='Apply the confirmed dark card style.',
        image_intent='mixed',
        image_replacements=[{'selector': 'img:first-of-type', 'src': '/uploads/replacement.png'}],
        image_insertions=[{'src': '/uploads/inserted.png', 'alt': ''}],
        layout_change_required=True,
    ).model_dump()

    class Reviewer:
        def __init__(self):
            self.calls = 0

        async def _verify_task_completion(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                raise LayoutValidationError(first_candidate, ['Apply the confirmed layout style.'])

    reviewer = Reviewer()
    service = DemoService(generator=reviewer)
    executed_from = []
    completeness_requirements = []
    candidates = [first_candidate, first_candidate]

    async def execute_tools(ctx, _confirmed, _job_id, _runtime, initial_html=None,
                            repair_errors=None, **_kwargs):
        executed_from.append(initial_html)
        completeness_requirements.append(_kwargs.get('require_complete'))
        ctx.candidate = candidates[len(executed_from) - 1]

    service.execute_with_hermes_tools = execute_tools
    monkeypatch.setattr('backend.service.validate_final_candidate',
                        lambda *_args, **_kwargs: {'valid': True, 'errors': []})
    context = RunContext(source=source, emit=lambda _event: None, authorized=args,
                         responsive_widths=[])

    await service.execute_hermes_task(context, args, 'retry-job', None)

    assert executed_from == [source, source]
    assert completeness_requirements == [True, True]


def test_side_by_side_conformance_uses_named_headings_when_plan_has_no_quotes():
    from backend.generator import design_conformance_errors

    candidate = ('<html><body><main><section><h2>Product Overview</h2>'
                 '<div style="display:grid;grid-template-columns:1fr 1fr;gap:20px">'
                 '<div>Overview copy.</div><div>Technical specifications.</div></div></section>'
                 '<footer style="display:flex;gap:12px"><button>Contact</button>'
                 '<a href="/quote">Request a quote</a></footer></main></body></html>')
    requirements = ('Arrange Product Overview on the left and Technical Specifications on the right side by side.')

    assert design_conformance_errors(
        {'meaningfulCompositionChange': True}, True, candidate, requirements,
    ) == []


def test_local_description_rejects_a_page_container_as_its_target():
    from backend.service import description_scope_feedback

    source = ('<html><body><main><h1>Pump</h1><p>Overview</p>'
              '<section><h2>After-sales support</h2><p>Existing content</p></section>'
              '</main></body></html>')
    args = {'task_type': 'describe', 'content_scope': 'target', 'target_selector': 'body'}

    feedback = description_scope_feedback(args, source)

    assert feedback
    assert '局部目标' in feedback or '整篇' in feedback


def test_local_description_can_target_a_named_semantic_content_region():
    from backend.service import description_scope_feedback

    source = ('<html><body><main><section id="overview"><h2>Overview</h2>'
              '<p>Current copy.</p></section><section id="support"><h2>Support</h2>'
              '<p>Other copy.</p></section></main></body></html>')

    assert description_scope_feedback({
        'task_type': 'describe', 'content_scope': 'target', 'target_selector': '#overview',
    }, source) == ''


def test_invalid_internal_execution_summary_falls_back_to_structured_image_action():
    from backend.service import build_confirmation_summary, operation_proposal_feedback

    source = '<html><body><main><img id="hero" src="/old.png"></main></body></html>'
    args = {
        'task_type': 'modify', 'requirements': 'Replace the product image.',
        'image_intent': 'replace', 'target_selector': '#hero',
        'image_replacements': [{'selector': '#hero', 'src': '/uploads/' + 'a' * 32 + '.png', 'alt': None}],
        'execution_plan': 'Use CSS styling on the selected image and preserve the rest of the content.',
    }

    assert operation_proposal_feedback(args, source, 'Replace the product image.') == ''
    summary = build_confirmation_summary(args, source)
    assert summary
    assert '图片' in summary or '替换' in summary


def test_explicit_link_update_is_summarized_and_validated_as_a_modify_action():
    from backend.service import build_confirmation_summary, operation_proposal_feedback

    source = ('<html><body><main><a id="quote" href="/old">Request a quote</a>'
              '</main></body></html>')
    args = {
        'task_type': 'modify', 'requirements': '把询价链接改为 https://example.com/quote，保留链接文字。',
        'link_updates': [{'selector': '#quote', 'href': 'https://example.com/quote'}],
    }

    assert operation_proposal_feedback(
        args, source, '把询价链接改为 https://example.com/quote，保留链接文字。',
    ) == ''
    assert 'Request a quote' in build_confirmation_summary(args, source)
    assert operation_proposal_feedback(
        args, source, '把询价链接改成新的地址，保留链接文字。',
    )


def test_missing_edit_target_on_blank_html_returns_a_user_facing_next_step():
    from backend.service import empty_page_edit_message

    reply = empty_page_edit_message({
        'task_type': 'modify', 'image_insertions': [{'src': '/uploads/' + 'a' * 32 + '.png'}],
    }, '<html><body></body></html>')

    assert '富文本为空' in reply
    assert '工具' not in reply and '参数' not in reply
    # A malformed composite proposal may classify the action as describe while
    # also attaching an insertion. The missing anchor must still be explained
    # before the later image-parameter validator can raise a technical error.
    composite_reply = empty_page_edit_message({
        'task_type': 'describe', 'content_scope': 'whole_page', 'image_intent': 'insert',
        'image_insertions': [{'src': '/uploads/' + 'a' * 32 + '.png'}],
    }, '<html><body></body></html>')
    assert '没有可供定位的插入位置' in composite_reply
    assert '参数' not in composite_reply
    assert empty_page_edit_message({
        'task_type': 'modify', 'image_intent': 'insert',
    }, '<html><body></body></html>')
    assert empty_page_edit_message({'task_type': 'describe'}, '<html><body></body></html>') == ''


def test_blank_page_image_insert_proposal_is_reconsidered_before_confirmation():
    from backend.service import operation_proposal_feedback

    image_url = '/uploads/' + 'a' * 32 + '.png'
    args = {
        'task_type': 'describe', 'requirements': '根据图片生成产品介绍',
        'image_intent': 'insert', 'image_insertions': [{'src': image_url, 'alt': ''}],
    }

    feedback = operation_proposal_feedback(
        args, '<html><body></body></html>', '根据这张实物图生成一份产品介绍草稿。',
        [{'url': image_url, 'visual_analysis_status': 'success'}],
    )

    assert feedback
    assert '空' in feedback or '插入' in feedback


def test_existing_page_image_cannot_be_misrepresented_as_a_new_uploaded_insertion():
    from backend.service import operation_proposal_feedback

    source = ('<html><body><section id="highlights"><img src="/uploads/existing-pump.png" '
              'alt="Pump"><p>Existing feature copy.</p></section></body></html>')
    proposal = {
        'task_type': 'relayout',
        'requirements': '调整 Product Highlights 为左图右文布局。',
        'image_intent': 'insert',
        'image_target_selector': '#highlights',
        'image_insertions': [{'src': '/uploads/existing-pump.png', 'alt': ''}],
    }

    feedback = operation_proposal_feedback(
        proposal, source, '把 Product Highlights 改成左图右文，其他内容不变。',
    )

    assert feedback
    assert '现有图片' in feedback or '本轮上传' in feedback


def test_describe_range_wraps_all_existing_nodes_before_building_the_local_target():
    from backend.service import prepare_description_target
    from backend.validation import parse

    source = ('<html><body><main><h2 id="intro">Product Overview</h2>'
              '<p id="first">First paragraph.</p><p id="second">Second paragraph.</p>'
              '<h2 id="features">Features</h2><p>Keep this copy.</p></main></body></html>')
    args = {
        'task_type': 'describe', 'content_scope': 'target', 'content_target_is_layout_range': True,
        'layout_range_start_selector': '#first', 'layout_range_end_selector': '#second',
        'target_selector': '#first',
    }

    prepared = prepare_description_target(source, args)
    target = parse(prepared).select(args['target_selector'])

    assert len(target) == 1
    assert [node.get_text(' ', strip=True) for node in target[0].select('p')] == [
        'First paragraph.', 'Second paragraph.',
    ]
    assert parse(prepared).select_one('#features').get_text(strip=True) == 'Features'
