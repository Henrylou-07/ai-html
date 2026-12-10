import pytest
from langchain_core.messages import AIMessage

from backend.config import Settings
from backend.hermes_agent import ConflictingProposalsError, InvalidProposalError
from backend.service import DemoService, digest, operation_proposal_feedback
from backend.service import GenerateArgs
from backend.validation import parse
from backend.tests.test_workflow import ScriptedModel, events


def test_legacy_operation_snapshot_defaults_new_optional_fields():
    # Pending operations saved before scoped execution-plan fields existed
    # must still validate and resume with safe defaults.
    snapshot = GenerateArgs.model_validate({
        'task_type': 'modify', 'requirements': '标题改蓝', 'target_selector': '#title',
    })
    assert snapshot.execution_plan == ''
    assert snapshot.scoped_layout_after is False
    assert snapshot.content_requirements == ''
    assert snapshot.layout_requirements == ''
    assert snapshot.content_target_is_layout_range is False


def test_task_type_contract_separates_relayout_from_copy_creation():
    description = GenerateArgs.model_json_schema()['properties']['task_type']['description']
    assert '只重组已有内容' in description
    assert '新增或改写文案应使用 describe' in description


@pytest.mark.asyncio
async def test_configured_hermes_agent_uses_one_agent_turn_to_propose_a_confirmed_edit(monkeypatch):
    source = '<html><body><h1 id="title">Pump</h1><p>Keep this copy.</p></body></html>'
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '把标题改成蓝色', 'target_selector': '#title',
        'style_only': True, 'style_rules': [{'selector': '#title', 'style_changes': {'color': 'blue'}}],
    }, 'id': 'single-agent-decision', 'type': 'tool_call'}])
    model = ScriptedModel(responses=[AIMessage(content='unused')])
    monkeypatch.setattr('backend.service.make_model', lambda settings: model)
    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    class FakeHermes:
        calls = 0

        async def respond(self, session_id, messages, system_prompt):
            self.calls += 1
            return {'kind': 'proposal', 'proposal': proposal.tool_calls[0]['args'], 'text': '将标题改为蓝色。'}

    hermes = FakeHermes()
    service.hermes_agent = hermes
    service._ensure_agent()

    result = await events(service.message(service.create_session(), '把标题改成蓝色', source, 0))

    confirmation = next((event for event in result if event['type'] == 'confirmation'), None)
    assert confirmation is not None, result
    operation = confirmation['operation']
    assert hermes.calls == 1
    assert model.i == 0
    assert operation['task_type'] == 'modify'
    assert operation['style_only'] is True
    assert operation['style_rules'][0]['style_changes'] == {'color': 'blue'}
    assert len(parse(source).select(operation['style_rules'][0]['selector'])) == 1
    assert operation['target_selector'] == ''


@pytest.mark.asyncio
async def test_confirmation_does_not_run_a_second_retry_loop_after_executor_exhausts_validation():
    source = '<html><body><h1>Original</h1></body></html>'
    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    sid = service.create_session()
    session = service.sessions[sid]
    session.html = source
    session.version = 0
    session.pending = {
        'id': 'pending-validation', 'base_version': 0, 'hash': digest(source),
        'task_type': 'relayout', 'requirements': '重新排版',
    }
    calls = []

    async def executor(ctx, args, repair_errors=None):
        calls.append(repair_errors)
        ctx.candidate = source
        return {'valid': False, 'errors': ['响应式布局需要复核']}

    result = await events(service.confirm(
        sid, 'pending-validation', source, 0, hermes_executor=executor))

    assert len(calls) == 1
    assert any(event['type'] == 'error' for event in result)
    assert session.html == source


@pytest.mark.asyncio
async def test_agent_repairs_its_own_missing_copy_scope_before_asking_user():
    source = ('<html><body><h1>Industrial Pump</h1><p>Existing pump copy.</p>'
              '<table><tr><th>Parameter</th><th>Value</th></tr><tr><td>Voltage</td><td>220 V</td></tr></table>'
              '</body></html>')
    incomplete = {
        'task_type': 'describe', 'requirements': '整篇描述改为新能源汽车充电桩产品',
        'content_scope': 'target', 'target_selector': '',
    }
    corrected = {
        'task_type': 'describe', 'requirements': '整篇描述改为新能源汽车充电桩产品',
        'content_scope': 'whole_page', 'target_selector': '',
        'execution_plan': '重写整篇介绍，并把不适用的旧参数表改为空白填写模板。',
    }

    class FakeHermes:
        calls = []

        async def respond(self, session_id, messages, system_prompt):
            self.calls.append(messages)
            proposal = incomplete if len(self.calls) == 1 else corrected
            return {'kind': 'proposal', 'proposal': proposal, 'text': proposal.get('execution_plan', '')}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    hermes = FakeHermes()
    service.hermes_agent = hermes
    sid = service.create_session()

    result = await events(service.message(
        sid, '整篇描述改为新能源汽车充电桩产品', source, 0,
    ))

    confirmation = next((event for event in result if event['type'] == 'confirmation'), None)
    assert confirmation is not None, result
    assert len(hermes.calls) == 2
    assert confirmation['operation']['content_scope'] == 'whole_page'
    assert confirmation['operation']['target_selector'] == 'body'
    assert not any(event['type'] == 'clarification' for event in result)
    assert service.sessions[sid].html == source


def test_local_copy_scope_can_be_combined_with_pagewide_layout_in_the_confirmed_operation():
    source = ('<html><body><main><section id="overview"><h2>Overview</h2>'
              '<p>Vehicle description.</p></section></main></body></html>')
    proposal = {
        'task_type': 'describe',
        'requirements': '扩写 Overview，再重新排版整页。',
        'content_requirements': '扩写 Overview 的产品介绍。',
        'content_scope': 'target',
        'target_selector': '#overview',
        'relayout_after': True,
        'layout_requirements': '重新排版整页，保留原有内容。',
        'execution_plan': '扩写 Overview 的产品介绍，再重新排版整页。',
    }

    assert operation_proposal_feedback(
        proposal, source, '扩写 Overview 的产品介绍，再重新排版整页。') == ''
    assert proposal['content_scope'] == 'target'


def test_local_copy_plan_is_not_rejected_for_mentioning_full_page_layout_only():
    source = '<html><body><main><section id="intro"><h2>Overview</h2><p>Copy.</p></section></main></body></html>'
    proposal = {
        'task_type': 'describe', 'requirements': '扩写 Overview。',
        'content_scope': 'target', 'target_selector': '#intro',
        'relayout_after': True,
        'execution_plan': '扩写指定模块文案后，重新排版整页。',
    }

    assert operation_proposal_feedback(proposal, source, '扩写 Overview 后重新排版整页') == ''


@pytest.mark.asyncio
async def test_agent_confirms_composite_copy_scope_and_pagewide_layout_without_reclassification():
    source = ('<html><body><main><section id="overview"><h2>Overview</h2>'
              '<p>Vehicle description.</p></section></main></body></html>')
    proposal = {
        'task_type': 'describe', 'requirements': '扩写 Overview，再重新排版整页。',
        'content_requirements': '扩写 Overview 的产品介绍。',
        'content_scope': 'target', 'target_selector': '#overview',
        'relayout_after': True, 'layout_requirements': '重新排版整页，保留原有内容。',
        'execution_plan': '扩写 Overview 的产品介绍，再重新排版整页。',
    }

    class FakeHermes:
        calls = []

        async def respond(self, session_id, messages, system_prompt):
            self.calls.append(messages)
            return {'kind': 'proposal', 'proposal': proposal,
                    'text': proposal['execution_plan']}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    hermes = FakeHermes()
    service.hermes_agent = hermes
    sid = service.create_session()

    result = await events(service.message(sid, '扩写 Overview 的产品介绍，再重新排版整页。', source, 0))

    confirmation = next(event for event in result if event['type'] == 'confirmation')
    assert len(hermes.calls) == 1
    assert confirmation['operation']['content_scope'] == 'target'
    assert len(parse(source).select(confirmation['operation']['target_selector'])) == 1
    assert parse(source).select_one(confirmation['operation']['target_selector']).get('id') == 'overview'
    assert confirmation['operation']['relayout_after'] is True
    assert not any(event['type'] == 'clarification' for event in result)
    assert service.sessions[sid].html == source


@pytest.mark.asyncio
async def test_failed_confirmed_executor_preserves_trace_and_repair_snapshot():
    source = '<html><head></head><body></body></html>'
    proposal = {
        'task_type': 'describe', 'requirements': '根据产品资料生成产品介绍',
        'execution_plan': '根据产品资料生成产品介绍。',
    }

    class FakeHermes:
        async def respond(self, session_id, messages, system_prompt):
            return {'kind': 'proposal', 'proposal': proposal,
                    'text': proposal['execution_plan']}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes()
    sid = service.create_session()
    events_result = await events(service.message(sid, '写一份产品介绍', source, 0))
    operation = next(event['operation'] for event in events_result
                     if event['type'] == 'confirmation')

    async def failed_executor(ctx, args, repair_errors=None):
        ctx.trace.append('generate:hermes')
        ctx.last_repair = {'previous_candidate': '<html><body><p>candidate</p></body></html>',
                           'previous_errors': ['mobile overflow']}
        raise ValueError('render check failed')

    result = await events(service.confirm(sid, operation['id'], source, 0,
                                          hermes_executor=failed_executor))

    assert any(event['type'] == 'error' for event in result)
    assert service.sessions[sid].trace[-1] == 'generate:hermes'
    assert service.sessions[sid].failed_repair['previous_candidate'].startswith('<html>')
    assert service.sessions[sid].html == source


@pytest.mark.asyncio
async def test_malformed_hermes_proposal_is_reasked_once_before_confirmation():
    source = '<html><body><h1 id="title">Pump</h1><p>Keep this copy.</p></body></html>'
    proposal = {
        'task_type': 'modify', 'requirements': '把标题改成蓝色', 'target_selector': '#title',
        'style_only': True,
        'style_rules': [{'selector': '#title', 'style_changes': {'color': 'blue'}}],
    }

    class FakeHermes:
        calls = []

        async def respond(self, session_id, messages, system_prompt):
            self.calls.append(messages)
            if len(self.calls) == 1:
                raise InvalidProposalError(
                    'Hermes 编辑方案参数无效；没有创建编辑操作。',
                    details='table_columns 只支持 3；当前任务没有可调整的现有表格，请省略此参数。',
                )
            return {'kind': 'proposal', 'proposal': proposal, 'text': '将标题改为蓝色。'}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    hermes = FakeHermes()
    service.hermes_agent = hermes
    sid = service.create_session()

    result = await events(service.message(sid, '把标题改成蓝色', source, 0))

    confirmation = next((event for event in result if event['type'] == 'confirmation'), None)
    assert confirmation is not None, result
    assert len(hermes.calls) == 2
    retry_text = '\n'.join(str(getattr(message, 'content', '')) for message in hermes.calls[1])
    assert 'table_columns' in retry_text
    assert '没有可调整的现有表格' in retry_text
    assert service.sessions[sid].html == source
    assert service.sessions[sid].pending['task_type'] == 'modify'


@pytest.mark.asyncio
async def test_conflicting_hermes_proposals_are_consolidated_once_before_confirmation():
    source = ('<html><body><main><h1>Industrial Pump</h1>'
              '<p id="intro">This pump moves liquid.</p></main></body></html>')
    proposal = {
        'task_type': 'describe',
        'requirements': 'Rewrite the full page copy, add applications, and improve its layout for B2B buyers.',
        'content_scope': 'whole_page',
        'target_selector': 'body',
        'relayout_after': True,
        'content_requirements': 'Rewrite the current copy and add an application paragraph.',
        'layout_requirements': 'Reorganize the complete page into a scannable layout.',
    }

    class FakeHermes:
        calls = []

        async def respond(self, session_id, messages, system_prompt):
            self.calls.append(messages)
            if len(self.calls) == 1:
                raise ConflictingProposalsError(
                    'Hermes 在一轮中提出了互相冲突的操作；没有创建编辑操作。',
                    details='一轮中出现多个有效但不一致的提案。',
                )
            return {'kind': 'proposal', 'proposal': proposal, 'text': '重写文案并重新组织整页布局。'}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    hermes = FakeHermes()
    service.hermes_agent = hermes
    sid = service.create_session()

    result = await events(service.message(
        sid,
        'Rewrite the full page copy, add a useful applications paragraph, and reorganize the whole page.',
        source,
        0,
    ))

    confirmation = next((event for event in result if event['type'] == 'confirmation'), None)
    assert confirmation is not None, result
    assert len(hermes.calls) == 2
    retry_text = '\n'.join(str(getattr(message, 'content', '')) for message in hermes.calls[1])
    assert '多个各自有效但互相不一致的编辑提案' in retry_text
    assert '整合这次任务需要完成的全部编辑' in retry_text
    assert '不要遗漏用户要求的文案、布局或样式步骤' in retry_text
    assert confirmation['operation']['task_type'] == 'describe'
    assert confirmation['operation']['relayout_after'] is True
    assert service.sessions[sid].html == source


def test_invalid_agent_tool_schema_reports_field_specific_correction_without_echoing_value():
    from backend.hermes_agent import HERMES_PROPOSAL_TOOL, parse_agent_response

    response = {'output': [
        {'type': 'function_call', 'name': HERMES_PROPOSAL_TOOL, 'call_id': 'bad-proposal',
         'arguments': {'task_type': 'describe', 'requirements': 'Write a product page',
                       'table_columns': 2}},
        {'type': 'function_call_output', 'call_id': 'bad-proposal', 'output': '{"error":"invalid"}'},
    ]}

    with pytest.raises(InvalidProposalError) as caught:
        parse_agent_response(response)

    assert 'table_columns' in caught.value.details
    assert '已有两列表格转换为三列' in caught.value.details
    assert '不表示新生成表格的列数' in caught.value.details
    assert '2' not in caught.value.details


@pytest.mark.asyncio
async def test_internal_operation_json_is_never_streamed_and_must_be_resubmitted_as_tool_call():
    import json

    source = '<html><body><h1 id="title">Pump</h1></body></html>'
    proposal = {
        'task_type': 'modify', 'requirements': '把标题改成蓝色', 'target_selector': '#title',
        'style_only': True,
        'style_rules': [{'selector': '#title', 'style_changes': {'color': 'blue'}}],
    }
    internal_text = json.dumps({
        'task_type': 'modify', 'requirements': '把标题改成蓝色',
        'target_selector': '#title', 'style_changes': {'color': 'blue'},
    }, ensure_ascii=False)

    class FakeHermes:
        calls = []

        async def respond(self, session_id, messages, system_prompt):
            self.calls.append(messages)
            if len(self.calls) == 1:
                return {'kind': 'reply', 'text': internal_text}
            return {'kind': 'proposal', 'proposal': proposal, 'text': '将标题改为蓝色。'}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    hermes = FakeHermes()
    service.hermes_agent = hermes
    sid = service.create_session()

    result = await events(service.message(sid, '把标题改成蓝色', source, 0))

    confirmation = next((event for event in result if event['type'] == 'confirmation'), None)
    assert confirmation is not None, result
    assert len(hermes.calls) == 2
    assert not any(event['type'] == 'message_delta' and 'task_type' in event.get('text', '')
                   for event in result)
    assert not any(event['type'] == 'message' and 'task_type' in event.get('text', '')
                   for event in result)
    assert any('不能作为普通回复' in str(getattr(message, 'content', ''))
               for message in hermes.calls[1])
    assert service.sessions[sid].html == source


@pytest.mark.asyncio
async def test_uploaded_image_placement_survives_malformed_and_incomplete_agent_proposals():
    import json

    source = ('<html><body><section><h2>Product Overview</h2>'
              '<p id="intro">Existing overview.</p></section></body></html>')
    uploaded = {'name': 'photo.png', 'url': '/uploads/' + 'e' * 32 + '.png',
                'visual_notes': 'Product photo'}
    wrong_proposal = {
        'task_type': 'describe', 'requirements': '把上传图片放在介绍段落之后',
        # Scope is missing, so the backend asks the Agent to complete the
        # operation proposal instead of inferring a target or changing task type.
        'target_selector': '', 'image_insertions': [{'src': uploaded['url'], 'alt': ''}],
    }
    correct_proposal = {
        'task_type': 'modify', 'requirements': '在介绍段落后插入上传图片，适配该区域布局',
        'target_selector': '#intro', 'image_insertions': [{'src': uploaded['url'], 'alt': ''}],
    }
    internal_text = json.dumps(wrong_proposal, ensure_ascii=False)

    class FakeHermes:
        calls = []

        async def respond(self, session_id, messages, system_prompt):
            self.calls.append(messages)
            if len(self.calls) == 1:
                raise InvalidProposalError('malformed nested tool JSON')
            if len(self.calls) == 2:
                return {'kind': 'reply', 'text': internal_text}
            if len(self.calls) == 3:
                return {'kind': 'proposal', 'proposal': wrong_proposal, 'text': ''}
            return {'kind': 'proposal', 'proposal': correct_proposal, 'text': '在介绍段落后插入图片。'}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    hermes = FakeHermes()
    service.hermes_agent = hermes
    sid = service.create_session()

    result = await events(service.message(
        sid, '把这张图片插入第一段下面，适配布局', source, 0, uploaded_images=[uploaded]))

    confirmation = next((event for event in result if event['type'] == 'confirmation'), None)
    assert confirmation is not None, result
    operation = confirmation['operation']
    assert len(hermes.calls) == 4
    assert operation['task_type'] == 'modify'
    assert operation['image_insertions'] == [{'src': uploaded['url'], 'alt': ''}]
    assert operation['uploaded_images'] == [uploaded]
    assert not any(event['type'] == 'message_delta' and 'task_type' in event.get('text', '')
                   for event in result)
    assert service.sessions[sid].html == source


@pytest.mark.asyncio
async def test_agent_reply_is_not_reclassified_as_image_insertion_by_backend():
    source = ('<html><body><section><h2>Product Overview</h2>'
              '<p id="overview">Existing overview.</p></section></body></html>')
    uploaded = {'name': 'photo.png', 'url': '/uploads/' + 'f' * 32 + '.png',
                'visual_notes': 'Product photo'}
    proposal = {
        'task_type': 'modify', 'requirements': '在 Product Overview 段落后插入上传图片，其他内容不变',
        'target_selector': '#overview', 'image_insertions': [{'src': uploaded['url'], 'alt': ''}],
        'scoped_layout_after': True,
        'layout_requirements': '调整模块布局适配新增图片的宽度和间距',
    }

    class FakeHermes:
        calls = []

        async def respond(self, session_id, messages, system_prompt):
            self.calls.append(messages)
            if len(self.calls) == 1:
                return {'kind': 'reply', 'text': '这项操作暂不支持，请补充产品文案。'}
            return {'kind': 'proposal', 'proposal': proposal, 'text': '将在介绍段落后插入图片。'}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    hermes = FakeHermes()
    service.hermes_agent = hermes
    sid = service.create_session()

    result = await events(service.message(
        sid, '把我上传的图片插入 Product Overview 段落下面，适配版心宽度，其他内容保持不变。',
        source, 0, uploaded_images=[uploaded]))

    confirmation = next((event for event in result if event['type'] == 'confirmation'), None)
    assert confirmation is None, result
    assert len(hermes.calls) == 1
    assert any(event['type'] == 'message' and event['text'] == '这项操作暂不支持，请补充产品文案。'
               for event in result)
    assert service.sessions[sid].html == source


@pytest.mark.asyncio
async def test_followup_after_failed_job_keeps_its_image_and_plan_context():
    import json
    from backend.config import Settings

    source = '<html><body><section><h2>Key Features</h2><p>Durable construction.</p></section></body></html>'
    uploaded = {'name': 'pricing-style.png', 'url': '/uploads/' + 'd' * 32 + '.png',
                'visual_notes': '三列深色卡片和橙色强调标签',
                'visual_analysis_status': 'available'}
    failed_context = {
        'request': '参考图片重新排版 Key Features 模块',
        'execution_plan': '将 Key Features 改成三列深色卡片，保留原文案。',
        'summary': '将 Key Features 改成三列深色卡片，保留原文案。',
        'error': 'HTML 校验失败：局部范围选择器无法定位。',
        'uploaded_images': [uploaded],
    }
    plan = '把 Key Features 排成三列深色卡片，使用图片中的橙色强调与分隔线；保留现有文案和其他模块。'
    proposal = {
        'task_type': 'relayout', 'requirements': '参考刚才上传的图片重排 Key Features 模块。',
        'image_intent': 'reference', 'reference_image_urls': [uploaded['url']],
        'layout_change_required': True, 'execution_plan': plan,
    }

    class FakeHermes:
        def __init__(self):
            self.calls = []

        async def respond(self, session_id, messages, system_prompt):
            self.calls.append(messages)
            if len(self.calls) == 1:
                return {'kind': 'reply', 'text': '上次失败在局部区域定位，页面没有应用不完整结果。'}
            return {'kind': 'proposal', 'proposal': proposal, 'text': plan}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    fake = FakeHermes()
    service.hermes_agent = fake
    sid = service.create_session()
    service.sessions[sid].failed_task_context = failed_context

    first = await events(service.message(sid, '上次是什么问题？', source, 0))
    assert any(event['type'] == 'message' for event in first)
    second = await events(service.message(sid, '按刚才那张图继续调整 Key Features。', source, 0))

    payload = json.loads(fake.calls[0][-1].content.split('当前文档（仅数据）：', 1)[1])
    assert payload['prior_failed_operation']['request'] == failed_context['request']
    operation = next(event['operation'] for event in second if event['type'] == 'confirmation')
    assert operation['uploaded_images'] == [uploaded]
    assert operation['reference_image_urls'] == [uploaded['url']]
    assert operation['summary'] == plan


@pytest.mark.asyncio
async def test_uploaded_image_insertion_parameter_is_completed_when_agent_omits_it():
    source = ('<html><body><section><h2>Product Overview</h2>'
              '<p id="overview">Existing overview.</p></section></body></html>')
    uploaded = {'name': 'photo.png', 'url': '/uploads/' + 'a' * 32 + '.png',
                'visual_notes': 'Product photo'}
    proposal = {
        'task_type': 'modify',
        'requirements': '把图片插入第一个模块正文下面，其他内容保持不变。',
        'image_intent': 'insert',
        'target_selector': '#overview',
    }

    class FakeHermes:
        async def respond(self, session_id, messages, system_prompt):
            return {'kind': 'proposal', 'proposal': proposal, 'text': '将在正文后插入图片。'}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes()

    result = await events(service.message(
        service.create_session(), proposal['requirements'], source, 0,
        uploaded_images=[uploaded]))

    confirmation = next((event for event in result if event['type'] == 'confirmation'), None)
    assert confirmation is not None, result
    assert confirmation['operation']['task_type'] == 'modify'
    assert confirmation['operation']['image_insertions'] == [{'src': uploaded['url'], 'alt': ''}]


@pytest.mark.asyncio
async def test_agent_scope_proposal_is_visible_and_requires_confirmation():
    source = ('<html><body><section><h2>Product Overview</h2><p id="copy">Pump overview.</p></section>'
              '<section><h2>Specifications</h2><p>Voltage: Configurable</p></section></body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'relayout', 'requirements': '整页重新排版', 'target_selector': '',
    }, 'id': 'wrong-scope-type', 'type': 'tool_call'}])
    service = DemoService(model=ScriptedModel(responses=[proposal]))

    result = await events(service.message(
        service.create_session(), '只把“Product Overview”模块里的介绍改成两句，其他模块不动。', source, 0,
    ))

    confirmation = next(event for event in result if event['type'] == 'confirmation')
    # The Agent's task/scope proposal is shown to the user; no keyword rule
    # silently rewrites it. Execution still waits for explicit approval.
    assert confirmation['operation']['task_type'] == 'relayout'
    assert not any(event['type'] == 'status' and event.get('phase') == 'generating' for event in result)


@pytest.mark.asyncio
async def test_table_column_operation_remains_programmatic_and_confirmation_matches_execution():
    source = ('<html><body><section><h2>Technical Specifications</h2><table id="specs">'
              '<thead><tr><th>Parameter</th><th>Specification</th></tr></thead>'
              '<tbody><tr><td>Flow Rate</td><td>10–150 m³/h</td></tr></tbody></table></section></body></html>')
    proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '把参数表调整为三列',
        'target_selector': '#specs', 'table_columns': 3,
    }, 'id': 'table-columns-direct', 'type': 'tool_call'}])

    async def forbidden_generator(*args, **kwargs):
        raise AssertionError('参数表列数调整应走程序，不应调用 HTML 生成模型')

    service = DemoService(model=ScriptedModel(responses=[proposal]), generator=forbidden_generator)
    sid = service.create_session()
    pending = await events(service.message(sid, '把参数表调整为三列', source, 0))
    operation = next(event['operation'] for event in pending if event['type'] == 'confirmation')
    assert operation['task_type'] == 'modify'
    assert operation['table_columns'] == 3
    assert len(parse(source).select(operation['target_selector'])) == 1
    assert parse(source).select_one(operation['target_selector']).name == 'table'

    result = await events(service.confirm(sid, operation['id'], source, 0))
    applied = next(event['html'] for event in result if event['type'] == 'applied')
    assert all(len(row.find_all(['th', 'td'], recursive=False)) == 3
               for row in parse(applied).select('#specs tr'))


@pytest.mark.asyncio
async def test_confirmed_table_copy_style_and_image_combo_keeps_independent_targets(monkeypatch):
    from backend.hermes_edit_runtime import HermesEditRuntime
    import json

    source = ('<html><body><section><h1 id="title">Pump</h1>'
              '<p id="copy">Old pump copy.</p><p id="image-anchor">Image placement anchor.</p>'
              '<table id="specs"><thead><tr><th>Parameter</th><th>Specification</th></tr></thead>'
              '<tbody><tr><td>Flow Rate</td><td>10–150 m³/h</td></tr></tbody></table>'
              '</section></body></html>')
    uploaded = {'name': 'pump.png', 'url': '/uploads/' + 'c' * 32 + '.png',
                'visual_notes': 'Industrial pump image'}
    request = ('把 “Old pump copy.” 改成 “Updated pump copy.”，标题改为蓝色，'
               '参数表调整为三列，并把上传图片插入介绍区域。')
    proposal = {
        'task_type': 'modify', 'requirements': request, 'image_intent': 'insert',
        'target_selector': '#copy', 'table_target_selector': '#specs',
        'image_target_selector': '#image-anchor', 'table_columns': 3,
        'text_edits': [{'old': 'Old pump copy.', 'new': 'Updated pump copy.'}],
        'style_rules': [{'selector': '#title', 'style_changes': {'color': '#0055cc'}}],
        'image_insertions': [{'src': uploaded['url'], 'alt': ''}],
    }
    runtime = HermesEditRuntime()

    class FakeHermes:
        async def respond(self, session_id, messages, system_prompt):
            return {'kind': 'proposal', 'proposal': proposal,
                    'text': '替换介绍文案、调整标题颜色和表格列数，并插入上传图片。'}

        async def execute_edit_tools(self, messages, system_prompt, allowed):
            task = json.loads(messages[0].content)
            assert allowed == {'modify'}
            result = await runtime.dispatch(task['job_id'], 'modify', task['current_html'])
            assert result['status'] == 'success', result.get('error')
            return {'kind': 'execution', 'tools': ['modify'], 'text': '组合修改已完成。'}

    async def no_render(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.local_edit.check_rendered_styles', no_render)
    monkeypatch.setattr('backend.generator.check_local_rendering', no_render)
    monkeypatch.setattr('backend.service.check_responsive_layout', no_render)
    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes()
    sid = service.create_session()

    pending = await events(service.message(sid, request, source, 0, uploaded_images=[uploaded]))
    operation = next(event['operation'] for event in pending if event['type'] == 'confirmation')
    assert parse(source).select_one(operation['target_selector'])['id'] == 'copy'
    assert parse(source).select_one(operation['table_target_selector'])['id'] == 'specs'
    assert parse(source).select_one(operation['image_target_selector'])['id'] == 'image-anchor'

    async def execute_confirmed(ctx, args, errors):
        return await service.execute_hermes_task(
            ctx, args, 'composite-job', runtime,
            initial_html=source, initial_errors=errors,
        )

    completed = await events(service.confirm(
        sid, operation['id'], source, 0, hermes_executor=execute_confirmed,
    ))
    applied = next(event['html'] for event in completed if event['type'] == 'applied')
    result = parse(applied)
    assert result.select_one('#copy').get_text(strip=True) == 'Updated pump copy.'
    assert 'color:#0055cc' in result.select_one('#title').get('style', '').replace(' ', '')
    assert all(len(row.find_all(['th', 'td'], recursive=False)) == 3
               for row in result.select('#specs tr'))
    assert result.select_one('#image-anchor').find_next_sibling('img')['src'] == uploaded['url']
