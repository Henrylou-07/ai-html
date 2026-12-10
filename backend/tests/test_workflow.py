import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from backend.service import DemoService, guard_completed_edits
from backend.tests.test_validation import SOURCE


class ScriptedModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def proposal(task="modify", requirement="标题改成蓝色", selector="#title", style_changes=None):
    args = {"task_type": task, "requirements": requirement,
            "target_selector": selector, "text_edits": []}
    if task == "modify":
        args["style_changes"] = style_changes or {"color": "blue"}
        args["style_only"] = True
    return AIMessage(content="", tool_calls=[{"name": "generate_html", "args": args,
                                                "id": "call_1", "type": "tool_call"}])


async def events(iterator):
    return [item async for item in iterator]


def service(responses, generated=None):
    calls = []

    async def generator(source, args, errors):
        calls.append((source, args, errors))
        if isinstance(generated, Exception):
            raise generated
        return generated or source.replace("color:black", "color:blue")

    return DemoService(model=ScriptedModel(responses=responses), generator=generator), calls


@pytest.mark.asyncio
async def test_real_agent_interrupts_before_generator_and_resumes_after_confirmation():
    svc, calls = service([proposal(), AIMessage(content="修改完成")])
    sid = svc.create_session()
    result = await events(svc.message(sid, "标题改成蓝色", SOURCE, 0))
    pending = next(e["operation"] for e in result if e["type"] == "confirmation")
    assert not calls
    assert pending["task_type"] == "modify"
    result = await events(svc.confirm(sid, pending["id"], SOURCE, 0))
    applied = next(e for e in result if e["type"] == "applied")
    assert 'color:blue' in applied["html"]
    assert len(calls) == 1
    again = await events(svc.confirm(sid, pending["id"], applied["html"], 1))
    assert again[-1]["type"] == "error"


@pytest.mark.asyncio
async def test_user_revision_before_confirmation_keeps_original_goal_and_previous_proposal():
    first = AIMessage(content="", tool_calls=[{"name": "generate_html", "args": {
        "task_type": "modify", "requirements": "将页面标题改为蓝色。",
        "target_selector": "#title", "style_changes": {"color": "blue"},
        "style_only": True, "execution_plan": "只把页面标题改为蓝色。",
    }, "id": "first-proposal", "type": "tool_call"}])
    revised = AIMessage(content="", tool_calls=[{"name": "generate_html", "args": {
        "task_type": "modify", "requirements": "将页面标题改为蓝色，并把介绍标题加粗。",
        "target_selector": "#title", "style_changes": {"color": "blue"},
        "style_rules": [{"selector": "#overview", "style_changes": {"font-weight": "bold"}}],
        "style_only": True, "execution_plan": "页面标题改为蓝色，介绍标题加粗。",
    }, "id": "revised-proposal", "type": "tool_call"}])
    svc, _calls = service([first, revised])
    sid = svc.create_session()

    initial = await events(svc.message(sid, "把页面标题改成蓝色", SOURCE, 0))
    assert any(event["type"] == "confirmation" for event in initial)
    followup = await events(svc.message(sid, "介绍标题也加粗", SOURCE, 0))

    operation = next(event["operation"] for event in followup if event["type"] == "confirmation")
    context = svc.sessions[sid].pending["_task_context"]
    assert context["original_request"] == "把页面标题改成蓝色"
    assert context["revisions"][0]["request"] == "介绍标题也加粗"
    assert context["revisions"][0]["previous_proposal"]["requirements"] == "将页面标题改为蓝色。"
    assert "_task_context" not in operation


@pytest.mark.asyncio
async def test_clarification_answer_is_frozen_into_confirmation_and_execution_context():
    from backend.task_context import new_task_context, record_pending_question

    proposed = AIMessage(content="", tool_calls=[{"name": "generate_html", "args": {
        "task_type": "modify", "requirements": "将页面标题改为蓝色。",
        "target_selector": "#title", "style_changes": {"color": "blue"},
        "style_only": True, "execution_plan": "只把页面标题改为蓝色。",
    }, "id": "clarification-proposal", "type": "tool_call"}])
    svc, _calls = service([proposed])
    sid = svc.create_session()
    session = svc.sessions[sid]
    question = {
        'id': 'scope-question', 'question': '你指页面主标题吗？',
        'options': [{'label': '页面主标题', 'recommended': True}, {'label': '其他标题'}],
    }
    session.history = [
        {'role': 'user', 'content': '把标题改成蓝色'},
        {'role': 'assistant', 'content': question['question']},
    ]
    session.task_context = record_pending_question(
        new_task_context('把标题改成蓝色', SOURCE, 0), question)
    session.pending_clarification = question
    session.clarification_used = True

    result = await events(svc.message(
        sid, '页面主标题', SOURCE, 0, clarification_id='scope-question'))
    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    context_at_execution = {}

    async def execute_confirmed(ctx, args, repair):
        context_at_execution.update(ctx.task_context)
        ctx.candidate = SOURCE
        return {'valid': True, 'errors': []}

    svc.settings.agent_runtime = 'hermes'
    result = await events(svc.confirm(
        sid, operation['id'], SOURCE, 0, hermes_executor=execute_confirmed))

    assert any(event['type'] == 'applied' for event in result)
    assert context_at_execution['original_request'] == '把标题改成蓝色'
    assert context_at_execution['clarifications'][0]['question'] == '你指页面主标题吗？'
    assert context_at_execution['clarifications'][0]['answer'] == '页面主标题'
    assert context_at_execution['confirmed_operation']['execution_plan'] == operation['execution_plan']


def test_responsive_checker_results_normalize_empty_single_and_multiple_reports():
    from backend.service import normalize_responsive_reports

    first = {'valid': True, 'warnings': []}
    second = {'valid': True, 'warnings': ['small visual note']}

    assert normalize_responsive_reports(None) == []
    assert normalize_responsive_reports(first) == [first]
    assert normalize_responsive_reports([first, second]) == [first, second]
    assert normalize_responsive_reports('invalid checker result') == []


@pytest.mark.asyncio
async def test_relayout_confirmation_copy():
    svc, calls = service([proposal("relayout", "重新排版", "")])
    result = await events(svc.message(svc.create_session(), "重新排版", SOURCE, 0))
    op = next(e["operation"] for e in result if e["type"] == "confirmation")
    assert op["summary"] == "重新组织页面构图与图文关系；保留原有文案及未指定模块。"
    assert op["button"] == "开始生成"
    assert not calls


@pytest.mark.asyncio
async def test_pure_relayout_conflicting_stage_flag_is_corrected_by_agent():
    proposed = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '请按产品内容重新设计整页版式。',
        'relayout_after': True,
    }, 'id': 'pure-relayout', 'type': 'tool_call'}])
    corrected = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '请按产品内容重新设计整页版式。',
        'relayout_after': False, 'layout_change_required': True,
    }, 'id': 'corrected-pure-relayout', 'type': 'tool_call'}])
    svc, calls = service([proposed, corrected])

    result = await events(svc.message(svc.create_session(), '请按产品内容重新设计整页版式。', SOURCE, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'relayout'
    assert operation['relayout_after'] is False
    assert operation['layout_change_required'] is True
    assert not calls


@pytest.mark.asyncio
async def test_content_generation_request_is_not_silently_downgraded_to_pure_relayout():
    proposed = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout',
        'requirements': '扩写产品介绍，再重新设计整页版式。',
        'relayout_after': True,
    }, 'id': 'misrouted-copy-relayout', 'type': 'tool_call'}])
    corrected = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'content_scope': 'whole_page', 'target_selector': 'body',
        'requirements': '扩写整篇产品介绍，再重新设计整页版式。', 'relayout_after': True,
        'layout_change_required': True,
        'execution_plan': '先扩写产品介绍，再结合内容重新设计整页版式。',
    }, 'id': 'corrected-composite-proposal', 'type': 'tool_call'}])
    svc, calls = service([proposed, corrected])

    result = await events(svc.message(
        svc.create_session(), '扩写产品介绍，再重新设计整页版式。', SOURCE, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'describe'
    assert operation['relayout_after'] is True
    assert operation['layout_change_required'] is True
    assert not calls


@pytest.mark.asyncio
async def test_visual_hierarchy_request_is_not_misclassified_as_copy_generation():
    proposed = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout',
        'requirements': '重新排版并补充视觉层次。',
        'relayout_after': True,
    }, 'id': 'visual-hierarchy-relayout', 'type': 'tool_call'}])
    corrected = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '重新排版并补充视觉层次。',
        'relayout_after': False, 'layout_change_required': True,
    }, 'id': 'corrected-visual-hierarchy-relayout', 'type': 'tool_call'}])
    svc, calls = service([proposed, corrected])

    result = await events(svc.message(
        svc.create_session(), '重新排版并补充视觉层次。', SOURCE, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['task_type'] == 'relayout'
    assert operation['relayout_after'] is False
    assert operation['layout_change_required'] is True
    assert not calls


@pytest.mark.asyncio
async def test_style_only_relayout_preserves_agent_layout_semantics():
    proposed = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '保留现有构图，只优化配色和字体。',
        'layout_change_required': False,
    }, 'id': 'style-only-relayout', 'type': 'tool_call'}])
    svc, calls = service([proposed])

    result = await events(svc.message(svc.create_session(), '保留现有构图，只优化配色和字体。', SOURCE, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['layout_change_required'] is False
    assert '保留现有构图' in operation['summary']
    assert not calls


@pytest.mark.asyncio
async def test_relayout_flag_conflicting_with_explicit_preservation_is_reconciled_by_agent():
    proposed = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '保留现有构图，只优化字体和配色。',
        'layout_change_required': True,
    }, 'id': 'conflicting-layout-flag', 'type': 'tool_call'}])
    corrected = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '保留现有构图，只优化字体和配色。',
        'layout_change_required': False,
        'execution_plan': '保留当前构图，只优化字体和配色。',
    }, 'id': 'corrected-style-only-layout', 'type': 'tool_call'}])
    svc, calls = service([proposed, corrected])

    result = await events(svc.message(svc.create_session(), '保留现有构图，只优化字体和配色。', SOURCE, 0))

    operation = next(event['operation'] for event in result if event['type'] == 'confirmation')
    assert operation['layout_change_required'] is False
    assert '保留当前构图' in operation['summary']
    assert not calls


@pytest.mark.asyncio
async def test_agent_confirmation_summary_is_saved_and_forwarded_with_original_request():
    request = '保留原有内容顺序，把页面改为暖白背景和深色文字，提升阅读层次。'
    plan = '保留标题与正文顺序，以暖白背景和深色文字拉开阅读层次。'
    proposed = AIMessage(content='', tool_calls=[{"name": "generate_html", "args": {
        "task_type": "relayout", "requirements": request, "execution_plan": plan,
    }, "id": "confirmed-plan", "type": "tool_call"}])

    forwarded = []
    async def generator(html, args, repair):
        forwarded.append(args)
        return ('<html><head></head><body style="margin:0;background:#f7f5ef;color:#252b33">'
                '<main style="padding:24px"><h1 style="color:#123456">Industrial Pump</h1>'
                '<p>Reliable fluid transfer.</p></main></body></html>')

    svc = DemoService(model=ScriptedModel(responses=[proposed]), generator=generator)
    sid = svc.create_session()
    source = '<html><head></head><body><main><h1>Industrial Pump</h1><p>Reliable fluid transfer.</p></main></body></html>'
    proposed_events = await events(svc.message(sid, request, source, 0))
    operation = next(event['operation'] for event in proposed_events if event['type'] == 'confirmation')

    assert operation['summary'] == plan
    assert operation['execution_plan'] == plan
    assert operation['requirements'] == request
    result = await events(svc.confirm(sid, operation['id'], source, 0))

    assert any(event['type'] == 'applied' for event in result)
    assert forwarded[0]['requirements'] == request
    assert forwarded[0]['execution_plan'] == plan


@pytest.mark.asyncio
async def test_combined_description_and_relayout_reuse_confirmed_plan_for_each_stage(monkeypatch):
    from backend.service import RunContext
    from backend.validation import validate_document

    async def no_responsive_errors(candidate, widths):
        return []
    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)
    monkeypatch.setattr('backend.validation.validate_description', lambda *args, **kwargs: {'valid': True, 'errors': []})

    request = '生成产品介绍并围绕主图和关键参数完成整页排版。'
    plan = '先依据资料组织产品介绍，再以主图和关键参数形成页面重点。'
    source = '<html><head></head><body><h1>R-12</h1><p>Existing introduction.</p></body></html>'
    first_stage = '<html><head></head><body><h1>R-12</h1><p>Existing introduction. Rated power: 750 W.</p></body></html>'
    candidate = ('<html><head></head><body><section style="display:grid;grid-template-columns:1fr 1fr;gap:24px">'
                 '<h1>R-12</h1><p>Existing introduction. Rated power: 750 W.</p></section></body></html>')
    args = {
        'task_type': 'describe', 'requirements': request, 'execution_plan': plan,
        'layout_requirements': 'After the copy is ready, arrange the page around the main image and key specifications.',
        'target_selector': '', 'table_columns': None, 'text_edits': [],
        'style_changes': {}, 'style_rules': [], 'image_replacements': [],
        'relayout_after': True, 'layout_change_required': True, 'style_only': False,
    }
    seen = []

    async def generator(source, stage, repair):
        seen.append((dict(stage), dict(repair)))
        return first_stage if stage['task_type'] == 'describe' else candidate

    svc = DemoService(model=ScriptedModel(responses=[]), generator=generator)
    ctx = RunContext(source=source, emit=lambda event: None, authorized=args)
    await svc.execute(ctx, args, generator)

    assert ctx.candidate == candidate, ctx.failure
    assert [stage['task_type'] for stage, _ in seen] == ['describe', 'relayout']
    assert seen[0][0]['requirements'] == request
    assert seen[1][0]['requirements'] == args['layout_requirements']
    assert all(stage['_confirmed_requirements'] == request for stage, _ in seen)
    assert all(stage['execution_plan'] == plan for stage, _ in seen)
    assert all(stage['_confirmed_execution_plan'] == plan for stage, _ in seen)
    assert seen[1][0]['layout_change_required'] is True


@pytest.mark.asyncio
async def test_blank_description_generates_copy_and_layout_in_one_stage(monkeypatch):
    from backend.service import RunContext

    async def no_responsive_errors(candidate, widths):
        return []

    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)
    monkeypatch.setattr('backend.validation.validate_description', lambda *args, **kwargs: {'valid': True, 'errors': []})
    calls = []

    async def generator(source, stage, repair):
        calls.append(stage['task_type'])
        return '<html><head></head><body><h1>Product</h1><p>Supported details.</p></body></html>'

    args = {
        'task_type': 'describe', 'requirements': '新建产品详情并完成排版',
        'target_selector': '', 'relayout_after': True, 'layout_change_required': True,
        'text_edits': [], 'style_changes': {}, 'style_rules': [],
        'image_replacements': [], 'image_insertions': [], 'image_deletions': [],
    }
    service = DemoService(model=ScriptedModel(responses=[]), generator=generator)
    context = RunContext(source='', emit=lambda event: None, authorized=args)

    await service.execute(context, args, generator)

    assert context.candidate and not context.failure, context.failure
    assert calls == ['describe']
    assert args['relayout_after'] is False


@pytest.mark.asyncio
async def test_blank_description_confirmation_does_not_authorize_a_second_relayout_stage():
    proposed = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '根据产品资料生成描述并完成整页排版',
        'relayout_after': True, 'layout_change_required': True,
    }, 'id': 'blank-description-layout', 'type': 'tool_call'}])
    svc, calls = service([proposed])

    events_out = await events(svc.message(
        svc.create_session(), '根据产品资料生成描述并完成整页排版', '', 0,
        product_fields={
            'product_name': 'Industrial Pump',
            'short_description': 'Industrial pump for water transfer.',
            'core_information': 'Motor power: 750 W; Flow rate: 120 L/min.',
        }))

    operation = next(event['operation'] for event in events_out if event['type'] == 'confirmation')
    from backend.hermes_edit_runtime import allowed_edit_tools, required_edit_tools
    assert operation['relayout_after'] is False
    assert allowed_edit_tools(operation) == {'generate'}
    assert required_edit_tools(operation) == {'generate'}
    assert not calls


@pytest.mark.asyncio
async def test_relayout_wraps_wide_table_for_mobile_before_responsive_validation():
    source = '''<html><head></head><body><main><h1>Pump</h1><table><thead><tr><th style="background:#e9edf2;color:#222">Item</th><th style="background:#e9edf2;color:#222">Value</th></tr></thead><tbody><tr><td style="background:#fff;color:#222">Model</td><td style="background:#fff;color:#222">CP-750</td></tr></tbody></table></main></body></html>'''
    generated = '''<html><head></head><body><main><h1>Pump</h1><table style="min-width:540px;border-collapse:collapse"><thead><tr><th style="background:#e9edf2;color:#222">Item</th><th style="background:#e9edf2;color:#222">Value</th></tr></thead><tbody><tr><td style="background:#fff;color:#222">Model</td><td style="background:#fff;color:#222">CP-750</td></tr></tbody></table></main></body></html>'''
    svc, calls = service([proposal('relayout', '重新排版', ''), AIMessage(content='排版完成')], generated)
    sid = svc.create_session()
    proposed = await events(svc.message(sid, '重新排版', source, 0))
    operation = next(event['operation'] for event in proposed if event['type'] == 'confirmation')

    result = await events(svc.confirm(sid, operation['id'], source, 0))
    assert any(event['type'] == 'applied' for event in result), result
    applied = next(event for event in result if event['type'] == 'applied')
    from backend.validation import parse
    document = parse(applied['html'])

    assert 'overflow-x:auto' in document.select_one('table').parent['style']
    assert document.get_text(' ', strip=True) == 'Pump Item Value Model CP-750'
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("message,reply", [("优化一下", "您想重新排版，还是修改现有排版？"), ("修改", "具体想修改哪个部分？")])
async def test_clarification_has_no_generation(message, reply):
    svc, calls = service([AIMessage(content=reply)])
    result = await events(svc.message(svc.create_session(), message, SOURCE, 0))
    assert any(e.get("text") == reply for e in result)
    assert not calls


@pytest.mark.asyncio
async def test_stale_confirmation_and_empty_content():
    svc, calls = service([proposal()])
    sid = svc.create_session()
    empty = await events(svc.message(sid, "排版", "<p><br></p>", 0))
    assert empty[-1]["type"] == "done"
    assert any(event.get("type") == "message" and "富文本为空" in event.get("text", "")
               for event in empty)
    assert not calls
    result = await events(svc.message(sid, "标题改蓝", SOURCE, 0))
    op = next(e["operation"] for e in result if e["type"] == "confirmation")
    result = await events(svc.confirm(sid, op["id"], SOURCE.replace("Industrial", "New"), 1))
    assert result[-1]["type"] == "error"
    assert not calls


@pytest.mark.asyncio
async def test_generation_failure_or_invalid_html_never_applies():
    for output in [RuntimeError("injected failure"), "<p>lost content</p>"]:
        svc, calls = service([proposal(), AIMessage(content="失败")], output)
        sid = svc.create_session()
        result = await events(svc.message(sid, "标题改蓝", SOURCE, 0))
        op = next(e["operation"] for e in result if e["type"] == "confirmation")
        result = await events(svc.confirm(sid, op["id"], SOURCE, 0))
        assert not any(e["type"] == "applied" for e in result)
        assert svc.sessions[sid].html == SOURCE
        assert result[-1]["type"] == "error"


@pytest.mark.asyncio
async def test_continuous_modifications_use_latest_html():
    svc, calls = service([proposal(), proposal(requirement="标题改成红色", style_changes={"color": "red"})])
    sid = svc.create_session()
    first = await events(svc.message(sid, "标题改蓝", SOURCE, 0))
    op = next(e["operation"] for e in first if e["type"] == "confirmation")
    result = await events(svc.confirm(sid, op["id"], SOURCE, 0))
    updated = next(e["html"] for e in result if e["type"] == "applied")
    second = await events(svc.message(sid, "再改成红色", updated, 1))
    op = next(e["operation"] for e in second if e["type"] == "confirmation")
    await events(svc.confirm(sid, op["id"], updated, 1))
    assert calls[1][0] == updated


@pytest.mark.asyncio
async def test_generation_runs_mandatory_validation_before_returning():
    validation = AIMessage(content='', tool_calls=[{'name': 'validate_html', 'args': {}, 'id': 'call_validation', 'type': 'tool_call'}])
    svc, calls = service([proposal(), validation, AIMessage(content='已完成')])
    sid = svc.create_session()
    result = await events(svc.message(sid, '标题变蓝', SOURCE, 0))
    op = next(e['operation'] for e in result if e['type'] == 'confirmation')
    result = await events(svc.confirm(sid, op['id'], SOURCE, 0))
    applied = next(e for e in result if e['type'] == 'applied')
    assert applied['tool_trace'] == [
        'generate_html', 'apply_inline_style:program', 'validate_html:mandatory',
    ]


@pytest.mark.asyncio
async def test_new_requirement_invalidates_old_confirmation_and_keeps_context():
    svc, calls = service([proposal(), proposal(requirement='标题改成红色', style_changes={'color': 'red'})])
    sid = svc.create_session()
    first = await events(svc.message(sid, '标题改蓝', SOURCE, 0))
    old_op = next(e['operation'] for e in first if e['type'] == 'confirmation')
    second = await events(svc.message(sid, '改成红色', SOURCE, 0))
    new_op = next(e['operation'] for e in second if e['type'] == 'confirmation')
    assert old_op['id'] != new_op['id']
    assert svc.sessions[sid].history[0]['content'] == '标题改蓝'
    result = await events(svc.confirm(sid, old_op['id'], SOURCE, 0))
    assert result[-1]['type'] == 'error'
    assert svc.sessions[sid].pending['id'] == new_op['id']
    assert not calls


@pytest.mark.asyncio
async def test_invalid_generation_is_repaired_at_most_once():
    svc, calls = service([proposal(), AIMessage(content='失败')], '<p>invalid</p>')
    sid = svc.create_session()
    result = await events(svc.message(sid, '标题改蓝', SOURCE, 0))
    op = next(e['operation'] for e in result if e['type'] == 'confirmation')
    result = await events(svc.confirm(sid, op['id'], SOURCE, 0))
    assert len(calls) == 2
    assert calls[1][2]['previous_errors']
    assert result[-1]['type'] == 'error'


@pytest.mark.asyncio
async def test_visual_style_defects_are_sent_to_existing_repair_attempt():
    source = '<!doctype html><html><head></head><body><article><h1>Product</h1><p>Details</p></article></body></html>'
    bad = '<!doctype html><html><head></head><body><article><section style="background:#1a2e35"><div style="flex:1 1 150px"><h1>Product</h1><p>Details</p></div></section></article></body></html>'
    good = '<!doctype html><html><head></head><body><article><section style="background:#1a2e35;display:flex;flex-wrap:wrap"><div style="flex:1 1 150px;color:#fff"><h1 style="color:#fff">Product</h1><p style="color:#dbe7f1">Details</p></div></section></article></body></html>'
    calls = []

    async def generator(current, args, repair):
        calls.append(repair)
        return bad if len(calls) == 1 else good

    svc = DemoService(model=ScriptedModel(responses=[proposal('relayout', '重新排版', ''), AIMessage(content='已完成')]),
                      generator=generator)
    sid = svc.create_session()
    before = await events(svc.message(sid, '重新排版', source, 0))
    operation = next(event['operation'] for event in before if event['type'] == 'confirmation')
    after = await events(svc.confirm(sid, operation['id'], source, 0))

    applied = next(event for event in after if event['type'] == 'applied')
    assert len(calls) == 2
    assert any('文字颜色与背景对比不足' in error for error in calls[1]['previous_errors'])
    assert any('flex 子项没有对应的 flex/grid 容器' in error for error in calls[1]['previous_errors'])
    assert applied['validation']['valid']


@pytest.mark.asyncio
async def test_global_font_operation_is_gated_and_applied_as_modify():
    op_message = AIMessage(content='', tool_calls=[{'name':'generate_html', 'args':{'task_type':'modify','requirements':'全篇字体改为微软雅黑','target_selector':'body','text_edits':[], 'style_changes':{'font-family':'Microsoft YaHei'}},'id':'global_font','type':'tool_call'}])
    output = SOURCE.replace('<body>', '<body style="font-family:Microsoft YaHei">')
    svc, calls = service([op_message, AIMessage(content='完成')], output)
    sid = svc.create_session()
    result = await events(svc.message(sid, '全篇字体改成微软雅黑，布局不变', SOURCE, 0))
    op = next(e['operation'] for e in result if e['type'] == 'confirmation')
    assert op['task_type'] == 'modify'
    assert op['style_changes'] == {'font-family':'Microsoft YaHei'}
    assert not calls
    result = await events(svc.confirm(sid, op['id'], SOURCE, 0))
    assert any(e['type'] == 'applied' for e in result)


@pytest.mark.asyncio
async def test_completed_text_edit_is_rejected_before_generation_if_replayed():
    replay = AIMessage(content='', tool_calls=[{'name':'generate_html','args':{'task_type':'modify','requirements':'标题改蓝','target_selector':'#title','text_edits':[{'old':'工业泵','new':'高压泵'}]},'id':'replay','type':'tool_call'}])
    svc, calls = service([replay])
    source = SOURCE.replace('Industrial Pump','高压泵适用于连续输送')
    result = await events(svc.message(svc.create_session(), '标题改蓝', source, 1))
    assert result[-1]['type'] == 'done'
    assert any(e['type'] == 'message' for e in result)
    assert not any(e['type'] == 'confirmation' for e in result)
    assert not calls


@pytest.mark.asyncio
async def test_replay_is_blocked_even_when_new_text_contains_old_text():
    args = {'task_type':'modify','requirements':'标题改蓝','target_selector':'h1#title','text_edits':[{'old':'工业','new':'工业级'}]}
    replay = AIMessage(content='', tool_calls=[{'name':'generate_html','args':args,'id':'replay','type':'tool_call'}])
    svc, calls = service([replay])
    sid = svc.create_session()
    svc.sessions[sid].completed = [{'task_type':'modify','target_selector':'#title','text_edits':[{'old':'工业','new':'工业级'}]}]
    source = SOURCE.replace('Industrial Pump','工业级泵')
    result = await events(svc.message(sid, '标题改蓝', source, 1))
    assert result[-1]['type'] == 'done'
    assert any(e['type'] == 'message' for e in result)
    assert not any(e['type'] == 'confirmation' for e in result)
    assert not calls


def test_repeated_edit_requires_current_explicit_request_and_same_scope():
    source = SOURCE.replace('Industrial Pump', '工业级泵').replace('Reliable &amp; efficient.', '工业泵')
    completed = [{'task_type':'modify','target_selector':'#title','text_edits':[{'old':'工业','new':'工业级'}]}]
    args = {'target_selector':'h1#title','text_edits':[{'old':'工业','new':'工业级'}]}
    guard_completed_edits(source, args, completed, '把工业再次替换为工业级')
    guard_completed_edits(source, {**args, 'target_selector':'p'}, completed, '正文也做相同替换')
    with pytest.raises(ValueError):
        guard_completed_edits(source, args, completed, '标题改蓝')

@pytest.mark.asyncio
async def test_streaming_reply_emits_delta_before_final_message():
    svc, calls = service([AIMessage(content='具体想修改哪个部分？')])
    result = await events(svc.message(svc.create_session(), '修改', SOURCE, 0))
    deltas = [e['text'] for e in result if e['type'] == 'message_delta']
    assert ''.join(deltas) == '具体想修改哪个部分？'
    assert next(i for i, e in enumerate(result) if e['type'] == 'message_delta') < next(i for i, e in enumerate(result) if e['type'] == 'message')
    assert not calls


@pytest.mark.asyncio
async def test_internal_tool_json_in_reply_is_never_shown_or_executed_and_continue_stays_blocked():
    leaked = '''好的，我将为您生成产品详情。\n```json\n{"task_type":"describe","requirements":"生成完整化妆品产品描述","target_selector":"","text_edits":[],"style_changes":{},"image_replacements":[],"relayout_after":true}\n```'''
    router = ScriptedModel(responses=[
        AIMessage(content='{"decision":"reply"}'),
        AIMessage(content='{"decision":"reply"}'),
    ])
    agent = ScriptedModel(responses=[
        AIMessage(content='请问您是想生成化妆品描述，还是补充具体产品资料？'),
        AIMessage(content=leaked),
    ])
    calls = []

    async def generator(source, args, repair):
        calls.append((source, args))
        return '<html><head></head><body><p>generated</p></body></html>'

    svc = DemoService(model=agent, intent_model=router, generator=generator)
    sid = svc.create_session()
    await events(svc.message(sid, '化妆品', '', 0))
    result = await events(svc.message(sid, '1', '', 0))

    assert not any(event['type'] == 'confirmation' for event in result)
    assert not any('"task_type"' in event.get('text', '') for event in result)
    assert '产品资料' in next(event['text'] for event in result if event['type'] == 'message')
    assert calls == []

    continuation = await events(svc.message(sid, '继续啊', '', 0))
    assert not any(event['type'] == 'confirmation' for event in continuation)
    assert not any('"task_type"' in event.get('text', '') for event in continuation)
    assert calls == []


@pytest.mark.asyncio
async def test_streaming_confirmation_does_not_leak_tool_arguments_or_unvalidated_success():
    svc, calls = service([proposal(), AIMessage(content='不可信的提前成功文案')])
    sid = svc.create_session()
    before = await events(svc.message(sid, '标题改蓝', SOURCE, 0))
    assert not [e for e in before if e['type'] == 'message_delta']
    assert not calls
    op = next(e['operation'] for e in before if e['type'] == 'confirmation')
    after = await events(svc.confirm(sid, op['id'], SOURCE, 0))
    assert not [e for e in after if e['type'] == 'message_delta']
    assert any(e['type'] == 'applied' for e in after)

@pytest.mark.asyncio
async def test_generation_finishes_without_second_model_proposal():
    svc, calls = service([proposal(), proposal(requirement='重新设计更多内容')])
    sid = svc.create_session()
    first = await events(svc.message(sid, '标题改蓝', SOURCE, 0))
    op = next(e['operation'] for e in first if e['type'] == 'confirmation')
    result = await events(svc.confirm(sid, op['id'], SOURCE, 0))
    assert any(e['type'] == 'applied' for e in result)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_failed_generation_reports_real_error_without_second_proposal():
    svc, calls = service([proposal(), proposal()], RuntimeError('test failure'))
    sid = svc.create_session()
    first = await events(svc.message(sid, '标题改蓝', SOURCE, 0))
    op = next(e['operation'] for e in first if e['type'] == 'confirmation')
    result = await events(svc.confirm(sid, op['id'], SOURCE, 0))
    assert 'RuntimeError' in result[-1]['text']
    assert '额外操作' not in result[-1]['text']
    assert svc.sessions[sid].html == SOURCE

@pytest.mark.asyncio
async def test_relayout_uses_agent_tool_choice_without_keyword_override():
    from pydantic import Field
    class RecordingModel(ScriptedModel):
        choices: list = Field(default_factory=list)
        def bind_tools(self, tools, **kwargs):
            self.choices.append(kwargs.get('tool_choice'))
            return self
    model = RecordingModel(responses=[proposal('relayout', '重新排版', '')])
    svc = DemoService(model=model)
    result = await events(svc.message(svc.create_session(), '重新排版', SOURCE, 0))
    assert model.choices[-1] is None
    assert any(e['type'] == 'confirmation' for e in result)
    assert not any(e['type'] in ['message','message_delta'] for e in result)

@pytest.mark.asyncio
async def test_actual_editor_width_reaches_generator_and_survives_repair():
    svc, calls = service([proposal()], '<p>invalid</p>')
    sid = svc.create_session()
    result = await events(svc.message(sid, '标题改蓝', SOURCE, 0, 595))
    op = next(e['operation'] for e in result if e['type'] == 'confirmation')
    await events(svc.confirm(sid, op['id'], SOURCE, 0))
    assert len(calls) == 2
    assert all(call[2]['viewport_width'] == 595 for call in calls)


@pytest.mark.asyncio
async def test_layout_failure_repairs_once_without_new_confirmation(monkeypatch):
    from backend.layout_check import LayoutValidationError
    source = '<html><body><p id="intro">Original.</p><p>Keep this copy.</p></body></html>'
    calls = []
    async def generator(source, args, repair):
        calls.append(repair)
        if len(calls) == 1:
            raise LayoutValidationError(source, ['实际宽度下布局未改变'])
        return source.replace('Original.', 'Original. Expanded.')
    async def no_responsive_errors(*args, **kwargs):
        return {'valid': True, 'errors': []}
    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)
    expansion = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': '扩写指定介绍段落。',
        'content_scope': 'target', 'target_selector': '#intro',
    }, 'id': 'description-with-layout-repair', 'type': 'tool_call'}])
    svc = DemoService(model=ScriptedModel(responses=[expansion]), generator=generator)
    sid = svc.create_session()
    result = await events(svc.message(sid, '扩写介绍', source, 0, 595))
    op = next(e['operation'] for e in result if e['type'] == 'confirmation')
    result = await events(svc.confirm(sid, op['id'], source, 0))
    assert any(e['type'] == 'applied' for e in result)
    assert len(calls) == 2
    assert calls[1]['previous_errors'] == ['实际宽度下布局未改变']
    assert calls[1]['viewport_width'] == 595


@pytest.mark.asyncio
async def test_style_only_relayout_uses_its_single_repair_attempt(monkeypatch):
    from backend.layout_check import LayoutValidationError
    from backend.agent_contract import GenerateArgs
    from backend.service import RunContext

    source = '<html><body><h1 id="title">Pump</h1><p>Original copy.</p></body></html>'
    candidate = ('<html><body style="background:#e9edf2"><main style="background:#fff">'
                 '<h1 id="title" style="color:#0b2545">Pump</h1><p>Original copy.</p>'
                 '</main></body></html>')
    calls = []

    async def generator(html, args, repair):
        calls.append(dict(repair))
        if len(calls) == 1:
            raise LayoutValidationError(
                '<html><body><p>first rejected candidate</p></body></html>',
                ['确认方案中的配色未落实'],
            )
        return candidate

    async def no_responsive_errors(_candidate, _widths):
        return []

    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)
    service = DemoService(generator=generator)
    args = GenerateArgs(
        task_type='relayout', requirements='保留原文，只调整整页配色。',
        execution_plan='整页调整为浅灰背景、白色内容区和深蓝标题，原文保持不变。',
        layout_change_required=False, style_only=True,
    ).model_dump()
    ctx = RunContext(source=source, emit=lambda _event: None, authorized=args)

    await service.execute(ctx, args)

    assert ctx.candidate == candidate
    assert ctx.failure is None
    assert len(calls) == 2
    assert calls[1]['previous_errors'] == ['确认方案中的配色未落实']
    assert calls[1]['previous_candidate'] == '<html><body><p>first rejected candidate</p></body></html>'


@pytest.mark.asyncio
async def test_persistent_visual_warning_does_not_block_safe_html_after_one_repair(monkeypatch):
    from backend.layout_check import SoftValidationError
    from backend.agent_contract import GenerateArgs
    from backend.service import RunContext

    source = '<html><body><p>Original copy.</p></body></html>'
    candidate = '<html><body><main style="background:#f1f2f4"><p>Original copy.</p></main></body></html>'
    calls = []

    async def generator(html, args, repair):
        calls.append(dict(repair))
        raise SoftValidationError(candidate, ['布局差异不明显'])

    async def no_responsive_errors(_candidate, _widths):
        return []

    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)
    service = DemoService(generator=generator)
    args = GenerateArgs(task_type='relayout', requirements='重新排版页面',
                        execution_plan='调整页面布局。', layout_change_required=True).model_dump()
    ctx = RunContext(source=source, emit=lambda _event: None, authorized=args,
                     responsive_widths=[])

    await service.execute(ctx, args)

    assert ctx.failure is None
    assert ctx.candidate == candidate
    assert len(calls) == 2
    assert ctx.stage_reports['stage_1_relayout']['valid'] is True
    assert '布局差异不明显' in ctx.stage_reports['stage_1_relayout']['warnings']
