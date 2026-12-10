from types import SimpleNamespace
import json

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.agent_contract import GenerateArgs
from backend.hermes_edit_runtime import (EDIT_TOOL_NAMES, HermesEditRuntime, _stage_args,
                                         allowed_edit_tools, missing_edit_tools, required_edit_tools)
from backend.hermes_agent import NoEditToolCallError, OutOfScopeEditToolError
from backend.config import Settings
from backend.service import DemoService, RunContext, operation_proposal_feedback


def test_confirmed_task_exposes_only_the_edit_tools_its_scope_allows():
    assert allowed_edit_tools(GenerateArgs(
        task_type='describe', requirements='生成描述并重新排版', relayout_after=True,
    )) == {'generate', 'reformat'}
    assert allowed_edit_tools(GenerateArgs(
        task_type='relayout', requirements='整页重新排版',
    )) == {'reformat'}
    assert allowed_edit_tools(GenerateArgs(
        task_type='modify', requirements='扩写并调整模块布局', scoped_layout_after=True,
        target_selector='#overview', layout_target_selector='#overview',
    )) == {'modify', 'reformat'}
    assert required_edit_tools(GenerateArgs(
        task_type='describe', requirements='生成并重排', relayout_after=True,
    )) == {'generate', 'reformat'}
    assert EDIT_TOOL_NAMES == {'generate', 'modify', 'reformat'}


@pytest.mark.asyncio
async def test_retry_feedback_is_context_not_a_failed_current_tool(monkeypatch):
    runtime = HermesEditRuntime()
    source = '<html><body><p id="intro">Original</p></body></html>'
    repair = {
        'previous_candidate': '<html><body><section><p>broken',
        'previous_errors': ['HTML 结构不完整'],
        'viewport_width': 640,
        'responsive_widths': [390],
    }
    args = GenerateArgs(task_type='describe', requirements='Rewrite the introduction',
                        content_scope='whole_page')
    context = RunContext(source=source, emit=lambda event: None, authorized=args.model_dump(),
                         viewport_width=640, responsive_widths=[390], initial_repair=repair)

    class RepairService:
        seen_repair = None

        async def execute(self, stage_context, stage_args):
            self.seen_repair = stage_context.initial_repair
            stage_context.candidate = source.replace('Original', 'Repaired copy')
            stage_context.report = {'valid': True, 'errors': []}

    service = RepairService()
    runtime.register('retry-job', service, context, args, initial_html=source,
                     initial_errors=repair['previous_errors'])

    result = await runtime.dispatch('retry-job', 'generate', source)

    assert result['status'] == 'success', result
    assert 'Repaired copy' in result['html']
    assert service.seen_repair['previous_candidate'] == repair['previous_candidate']
    assert service.seen_repair['previous_errors'] == repair['previous_errors']
    assert runtime.current_html('retry-job') != repair['previous_candidate']


def test_new_description_layout_guidance_does_not_require_a_second_reformat_tool():
    args = GenerateArgs(
        task_type='describe', requirements='生成一份产品介绍',
        layout_requirements='标题、概述、特点和参数分区',
    )

    assert allowed_edit_tools(args) == {'generate'}

    combined = args.model_copy(update={
        'relayout_after': True,
        'layout_change_required': True,
    })
    assert allowed_edit_tools(combined) == {'generate', 'reformat'}


def test_copy_generation_fields_do_not_leak_into_composite_reformat_stage():
    args = GenerateArgs(
        task_type='describe', requirements='扩写指定段落并按新内容重新排版整页',
        execution_plan='先扩写指定段落，再按新内容重新排版整页。',
        content_requirements='扩写指定段落', table_template_only=True,
        table_content_editable=True, style_rules=[{'selector':'#title','style_changes':{'color':'orange'}}],
        relayout_after=True, layout_requirements='重新排版整页并保留参数数据',
    )

    stage = _stage_args('reformat', args)

    assert stage['task_type'] == 'relayout'
    assert stage['content_requirements'] == ''
    assert stage['table_template_only'] is False
    assert stage['table_content_editable'] is False
    assert stage['requirements'] == '重新排版整页并保留参数数据'
    assert stage['_confirmed_requirements'] == args.requirements
    assert stage['_confirmed_execution_plan'] == args.execution_plan


@pytest.mark.asyncio
async def test_reformat_dispatch_keeps_confirmed_contract_when_stage_requirements_are_narrowed():
    source = '<html><body><main><h1>Pump</h1><p>Original copy.</p></main></body></html>'
    request = 'Reformat the whole page and preserve all existing copy.'
    plan = 'Reformat the page while keeping its existing copy unchanged.'
    args = GenerateArgs(
        task_type='relayout', requirements=request, execution_plan=plan,
        layout_requirements='Arrange the existing modules in a clearer visual hierarchy.',
    ).model_dump()

    class StageService:
        stage_args = None

        async def execute(self, context, stage):
            self.stage_args = dict(stage)
            context.candidate = source
            context.report = {'valid': True, 'errors': []}

    stage_service = StageService()
    runtime = HermesEditRuntime()
    context = RunContext(source=source, emit=lambda event: None, authorized=args)
    runtime.register('confirmed-contract', stage_service, context, args, initial_html=source)

    result = await runtime.dispatch('confirmed-contract', 'reformat', source)

    assert result['status'] == 'success', result
    assert stage_service.stage_args['requirements'] == args['layout_requirements']
    assert stage_service.stage_args['_confirmed_requirements'] == request
    assert stage_service.stage_args['_confirmed_execution_plan'] == plan


def test_link_update_is_a_programmatic_modify_and_stays_out_of_other_stages():
    args = GenerateArgs(
        task_type='describe', requirements='Rewrite copy and update the quote link',
        content_scope='whole_page', link_updates=[
            {'selector': '#quote', 'href': 'https://example.com/quote'}
        ], relayout_after=True,
    )

    assert allowed_edit_tools(args) == {'generate', 'modify', 'reformat'}
    assert _stage_args('generate', args)['link_updates'] == []
    assert _stage_args('modify', args)['link_updates'] == [
        {'selector': '#quote', 'href': 'https://example.com/quote'}
    ]
    assert _stage_args('reformat', args)['link_updates'] == []


def test_custom_blank_table_columns_stay_in_modify_stage_only():
    args = GenerateArgs(
        task_type='describe', requirements='扩写介绍并在参数表添加空白备注列后重排',
        content_scope='whole_page', table_target_selector='#specs',
        table_column_additions=[{'header': '备注', 'position': 3}],
        relayout_after=True,
    )

    assert allowed_edit_tools(args) == {'generate', 'modify', 'reformat'}
    assert _stage_args('generate', args)['table_column_additions'] == []
    assert _stage_args('modify', args)['table_column_additions'] == [
        {'header': '备注', 'position': 3},
    ]
    assert _stage_args('reformat', args)['table_column_additions'] == []


@pytest.mark.asyncio
async def test_confirmed_link_update_uses_program_without_html_generation(monkeypatch):
    from backend.validation import parse

    source = ('<!doctype html><html><body><main><h1>Pump</h1>'
              '<a id="quote" href="/old">Request a quote</a></main></body></html>')
    args = GenerateArgs(
        task_type='modify', requirements='Update the quote link',
        link_updates=[{'selector': '#quote', 'href': 'https://example.com/quote'}],
    ).model_dump()

    async def no_responsive_errors(*_args, **_kwargs):
        return []

    async def no_local_errors(*_args, **_kwargs):
        return []

    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)
    monkeypatch.setattr('backend.generator.check_local_rendering', no_local_errors)

    async def should_not_generate(*_args, **_kwargs):
        raise AssertionError('A precise href change must use the programmatic path.')

    context = RunContext(source=source, emit=lambda _event: None, authorized=args,
                         single_pass=True, responsive_widths=[])
    service = DemoService(generator=should_not_generate)
    await service.execute(context, args, should_not_generate)

    assert not context.failure, context.failure
    assert parse(context.candidate).select_one('#quote')['href'] == 'https://example.com/quote'
    assert 'Request a quote' in context.candidate
    assert any('apply_link_updates:program' in item for item in context.trace)


def test_legacy_copy_in_modify_snapshot_routes_through_generate_and_preserves_composition():
    legacy_copy = GenerateArgs(
        task_type='modify', requirements='扩写产品介绍', content_requirements='补充适用价值',
        content_scope='target', target_selector='#overview',
    )
    assert allowed_edit_tools(legacy_copy) == {'generate'}
    generation_stage = _stage_args('generate', legacy_copy)
    assert generation_stage['task_type'] == 'describe'
    assert generation_stage['requirements'] == '扩写产品介绍'
    assert generation_stage['content_requirements'] == '补充适用价值'

    mixed = GenerateArgs(
        task_type='modify', requirements='扩写产品介绍', content_requirements='补充适用价值',
        content_scope='target', target_selector='#overview',
        style_rules=[{'selector': '#title', 'style_changes': {'color': 'orange'}}],
        relayout_after=True,
    )
    assert allowed_edit_tools(mixed) == {'generate', 'modify', 'reformat'}
    assert _stage_args('generate', mixed)['style_rules'] == []
    modification_stage = _stage_args('modify', mixed)
    assert modification_stage['task_type'] == 'modify'
    assert modification_stage['content_requirements'] == ''
    assert modification_stage['style_rules'][0]['selector'] == '#title'
    assert _stage_args('reformat', mixed)['task_type'] == 'relayout'


def test_scoped_description_reformat_remains_local_and_preserves_range_metadata():
    args = GenerateArgs(
        task_type='describe', requirements='扩写并只调整 Product Overview 模块',
        scoped_layout_after=True, content_requirements='扩写介绍',
        layout_requirements='标题在左，正文在右', target_selector='#overview-copy',
        layout_target_selector='#overview', layout_range_start_selector='#overview-title',
        layout_range_end_selector='#overview-copy',
    )

    stage = _stage_args('reformat', args)

    assert stage['task_type'] == 'modify'
    assert stage['target_selector'] == '#overview'
    assert stage['scoped_layout_after'] is True
    assert stage['layout_range_start_selector'] == '#overview-title'
    assert stage['layout_range_end_selector'] == '#overview-copy'


def test_pure_relayout_target_selector_remains_a_scoped_reformat():
    args = GenerateArgs(
        task_type='relayout', requirements='只调整产品优势模块的左右图文布局',
        layout_target_selector='#advantages', layout_change_required=True,
    )

    stage = _stage_args('reformat', args)

    assert stage['task_type'] == 'modify'
    assert stage['target_selector'] == '#advantages'
    assert stage['scoped_layout_after'] is True
    assert stage['_local_range_relayout'] is True


def test_whole_page_relayout_with_body_target_stays_a_page_reformat():
    args = GenerateArgs(
        task_type='relayout', requirements='整页重新排版',
        content_scope='whole_page', layout_target_selector='body',
        layout_change_required=True,
    )

    stage = _stage_args('reformat', args)

    assert stage['task_type'] == 'relayout'
    assert stage['scoped_layout_after'] is False
    assert stage.get('_local_range_relayout') is not True


def test_primary_content_container_is_not_inferred_as_local_relayout():
    image_url = '/uploads/' + 'a' * 32 + '.png'
    args = GenerateArgs(
        task_type='relayout', requirements='Use the reference style for the whole page.',
        layout_target_selector='main', layout_change_required=True,
        image_intent='mixed', image_insertions=[{'src': image_url, 'alt': ''}],
        image_target_selector='main > p:nth-of-type(2)',
    )

    stage = _stage_args('reformat', args)

    assert stage['task_type'] == 'relayout'
    assert stage['scoped_layout_after'] is False
    assert stage.get('_local_range_relayout') is not True
    assert stage['image_insertions'] == [{'src': image_url, 'alt': ''}]


def test_unresolved_local_layout_scope_is_replanned_before_confirmation():
    source = ('<html><body><main><h1>Pump</h1><p id="p2">Second paragraph.</p>'
              '<img id="old" src="/old.png"><p>More copy.</p></main></body></html>')
    reference = '/uploads/' + 'a' * 32 + '.png'
    insertion = '/uploads/' + 'b' * 32 + '.png'
    replacement = '/uploads/' + 'c' * 32 + '.png'
    args = GenerateArgs(
        task_type='relayout', requirements='Apply the reference style, insert and replace images.',
        image_intent='mixed', reference_image_urls=[reference],
        image_insertions=[{'src': insertion, 'alt': ''}],
        image_replacements=[{'selector': '#old', 'src': replacement}],
        image_target_selector='#p2', scoped_layout_after=True,
    ).model_dump()
    uploads = [
        {'url': reference, 'visual_analysis_status': 'available', 'visual_notes': 'Dark cards'},
        {'url': insertion, 'visual_analysis_status': 'available', 'visual_notes': 'Product photo'},
        {'url': replacement, 'visual_analysis_status': 'available', 'visual_notes': 'Replacement photo'},
    ]

    feedback = operation_proposal_feedback(
        args, source,
        '参考图一风格，把图二插到第二段下方，用图三替换原正文第一张图。',
        uploads,
    )

    assert feedback
    assert '局部排版' in feedback
    assert '整页' in feedback


@pytest.mark.asyncio
async def test_no_tool_response_falls_back_to_only_the_confirmed_tool_set():
    source = '<html><body><p>Original.</p></body></html>'
    generated = '<html><body><h1>New description</h1><p>Editable draft.</p></body></html>'
    args = GenerateArgs(task_type='describe', requirements='Generate a product description',
                        content_scope='whole_page')
    runtime = HermesEditRuntime()

    class Service:
        calls = []

        async def execute(self, stage_context, stage_args):
            self.calls.append(stage_args['task_type'])
            stage_context.candidate = generated
            stage_context.report = {'valid': True, 'errors': []}

    class SilentHermes:
        calls = 0

        async def execute_edit_tools(self, messages, system_prompt, allowed):
            self.calls += 1
            assert allowed == {'generate'}
            raise NoEditToolCallError()

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = SilentHermes()
    ctx = RunContext(source=source, emit=lambda event: None, authorized=args.model_dump())
    execution_calls = []

    async def execute_stage(stage_context, stage_args):
        execution_calls.append(stage_args['task_type'])
        stage_context.candidate = generated
        stage_context.report = {'valid': True, 'errors': []}

    service.execute = execute_stage
    # Keep the completed runtime state visible for assertions after the normal
    # task cleanup hook has run.
    runtime.unregister = lambda _job_id: None

    result = await service.execute_with_hermes_tools(
        ctx, args.model_dump(), 'no-tool-job', runtime,
    )

    assert result['kind'] == 'execution'
    assert service.hermes_agent.calls == 2
    assert execution_calls == ['describe']
    assert runtime.successful_tools('no-tool-job') == ['generate']
    assert runtime.current_html('no-tool-job') == generated
    assert ctx.candidate == generated


@pytest.mark.asyncio
async def test_empty_tool_result_completes_confirmed_composite_stages_in_order():
    source = '<html><body><p>Original copy.</p></body></html>'
    generated = '<html><body><h1>Rewritten copy</h1><p>Latest copy.</p></body></html>'
    reformatted = '<html><body><section><h1>Rewritten copy</h1><p>Latest copy.</p></section></body></html>'
    args = GenerateArgs(task_type='describe', requirements='Rewrite the copy and reformat the page',
                        content_scope='whole_page', relayout_after=True,
                        layout_change_required=True)
    runtime = HermesEditRuntime()

    class SilentHermes:
        calls = 0

        async def execute_edit_tools(self, messages, system_prompt, allowed):
            self.calls += 1
            assert allowed == {'generate', 'reformat'}
            task = json.loads(messages[0].content)
            if self.calls == 1:
                return {'kind': 'execution', 'tools': [], 'text': '已完成。'}
            assert task['completed_tools'] == ['generate']
            assert task['current_html'] == generated
            assert task['repair_errors']
            result = await runtime.dispatch(task['job_id'], 'reformat', task['current_html'])
            assert result['status'] == 'success', result.get('error')
            return {'kind': 'execution', 'tools': ['reformat'], 'text': '已完成。'}

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = SilentHermes()
    stage_calls = []
    reformat_attempts = 0

    async def execute_stage(stage_context, stage_args):
        nonlocal reformat_attempts
        stage = 'reformat' if stage_args['task_type'] == 'relayout' else 'generate'
        stage_calls.append((stage, stage_context.source))
        if stage == 'generate':
            stage_context.candidate = generated
        else:
            reformat_attempts += 1
            if reformat_attempts == 1:
                stage_context.failure = '布局阶段返回内容未通过结构校验'
            else:
                stage_context.candidate = reformatted
        stage_context.report = {'valid': True, 'errors': []}

    service.execute = execute_stage
    runtime.unregister = lambda _job_id: None
    ctx = RunContext(source=source, emit=lambda event: None, authorized=args.model_dump())

    result = await service.execute_with_hermes_tools(
        ctx, args.model_dump(), 'empty-composite-job', runtime,
    )

    assert result['kind'] == 'execution'
    assert service.hermes_agent.calls == 2
    assert [stage for stage, _ in stage_calls] == ['generate', 'reformat', 'reformat']
    assert stage_calls[0][1] == source
    assert stage_calls[1][1] == generated
    assert stage_calls[2][1] == generated
    assert runtime.successful_tools('empty-composite-job') == ['generate', 'reformat']
    assert runtime.current_html('empty-composite-job') == reformatted
    assert ctx.candidate == reformatted


@pytest.mark.asyncio
async def test_terminal_missing_tool_call_retries_the_failed_confirmed_stage():
    source = '<html><body><p>Original copy.</p></body></html>'
    generated = '<html><body><h1>Rewritten copy</h1><p>Corrected draft.</p></body></html>'
    args = GenerateArgs(task_type='describe', requirements='Rewrite the product description',
                        content_scope='whole_page')
    runtime = HermesEditRuntime()

    class HermesStopsCalling:
        calls = 0

        async def execute_edit_tools(self, messages, system_prompt, allowed):
            self.calls += 1
            task = json.loads(messages[0].content)
            if self.calls == 1:
                result = await runtime.dispatch(task['job_id'], 'generate', task['current_html'])
                assert result['status'] == 'error'
                return {'kind': 'execution', 'tools': ['generate'], 'text': '正在修复。'}
            raise NoEditToolCallError()

    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = HermesStopsCalling()
    stage_calls = 0

    async def execute_stage(stage_context, stage_args):
        nonlocal stage_calls
        stage_calls += 1
        if stage_calls == 1:
            stage_context.failure = '原文占位符未保留'
        else:
            assert stage_context.initial_repair['previous_errors'] == ['原文占位符未保留']
            stage_context.candidate = generated
        stage_context.report = {'valid': True, 'errors': []}

    service.execute = execute_stage
    runtime.unregister = lambda _job_id: None
    ctx = RunContext(source=source, emit=lambda event: None, authorized=args.model_dump())

    result = await service.execute_with_hermes_tools(
        ctx, args.model_dump(), 'terminal-missing-call-job', runtime,
    )

    assert result['kind'] == 'execution'
    assert service.hermes_agent.calls == 2
    assert stage_calls == 2
    assert runtime.successful_tools('terminal-missing-call-job') == ['generate']
    assert runtime.current_html('terminal-missing-call-job') == generated


@pytest.mark.asyncio
async def test_service_preserves_deferred_completion_review_for_confirmed_composite_stage(monkeypatch):
    source = '<html><body><h1>Pump</h1><p>Overview.</p></body></html>'
    args = GenerateArgs(task_type='describe', requirements='Rewrite and reformat the page',
                        content_scope='whole_page', relayout_after=True,
                        layout_change_required=True)
    stage = _stage_args('reformat', args)
    received = {}

    async def generator(html, stage_args, repair):
        received['defer'] = stage_args.get('_defer_completion_review')
        return '<html><body><section><h1>Pump</h1><p>Overview.</p></section></body></html>'

    async def no_responsive_errors(*_args, **_kwargs):
        return []

    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)
    monkeypatch.setattr('backend.service.validate_document',
                        lambda *_args, **_kwargs: {'valid': True, 'errors': []})
    service = DemoService(generator=generator)
    context = RunContext(source=source, emit=lambda _event: None,
                         authorized=stage, single_pass=True, responsive_widths=[])

    await service.execute(context, stage, generator)

    assert not context.failure, context.failure
    assert received['defer'] is True


def test_proposal_scope_feedback_does_not_override_an_explicit_module_target():
    source = '<html><body><section id="overview"><h2>Overview</h2><p>Copy.</p></section></body></html>'
    target = GenerateArgs(
        task_type='relayout', requirements='Reformat the Overview module',
        layout_target_selector='#overview', scoped_layout_after=True,
    )
    uploads = []

    feedback = operation_proposal_feedback(target.model_dump(), source,
                                           'Reformat the Overview module.', uploads)

    assert not feedback


def test_every_hermes_tool_stage_defers_whole_task_completion_review():
    args = GenerateArgs(
        task_type='describe', requirements='Rewrite the overview and reformat the page',
        content_scope='whole_page', relayout_after=True,
    )

    for tool_name in ('generate', 'reformat'):
        assert _stage_args(tool_name, args)['_defer_completion_review'] is True


def test_whole_page_reformat_does_not_inherit_the_description_target_range():
    args = GenerateArgs(
        task_type='describe', requirements='改写介绍文案，再重新排版整页',
        content_scope='target', target_selector='body > main > section',
        content_target_is_layout_range=True,
        layout_range_start_selector='body > main > p:nth-of-type(1)',
        layout_range_end_selector='body > main > p:nth-of-type(3)',
        relayout_after=True, scoped_layout_after=False,
        layout_requirements='重新排版整页，统一章节标题与留白。',
    )

    stage = _stage_args('reformat', args)

    assert stage['task_type'] == 'relayout'
    assert stage['target_selector'] == ''
    assert stage['layout_range_start_selector'] == ''
    assert stage['layout_range_end_selector'] == ''
    assert stage['content_target_is_layout_range'] is False
    assert stage.get('_local_range_relayout') is not True


def test_local_relayout_with_inserted_asset_runs_media_edit_before_scoped_reformat():
    reference_url = '/uploads/' + 'a' * 32 + '.png'
    product_url = '/uploads/' + 'b' * 32 + '.png'
    args = GenerateArgs(
        task_type='relayout',
        requirements='参考图片调整指定区域，并在该区域插入产品图',
        image_intent='mixed',
        reference_image_urls=[reference_url],
        image_insertions=[{'src': product_url, 'alt': ''}],
        image_target_selector='#features',
        layout_range_start_selector='#features-title',
        layout_range_end_selector='#feature-copy',
        layout_change_required=True,
    )

    assert allowed_edit_tools(args) == {'reformat'}
    layout_stage = _stage_args('reformat', args)

    assert layout_stage['image_insertions'] == [{'src': product_url, 'alt': ''}]
    assert layout_stage['image_target_selector'] == '#features'
    assert layout_stage['reference_image_urls'] == [reference_url]
    assert layout_stage['_local_range_relayout'] is True
    assert layout_stage['task_type'] == 'modify'


@pytest.mark.parametrize('local_range', [False, True])
def test_reformat_does_not_repeat_an_image_deletion_already_owned_by_modify(local_range):
    args = GenerateArgs(
        task_type='relayout', requirements='删除指定图片并重新排版', image_intent='delete',
        image_deletions=[{'selector': '#old-image'}], layout_change_required=True,
        layout_range_start_selector='#section-title' if local_range else '',
        layout_range_end_selector='#section-copy' if local_range else '',
        scoped_layout_after=local_range,
    )

    assert allowed_edit_tools(args) == {'modify', 'reformat'}
    media_stage = _stage_args('modify', args)
    layout_stage = _stage_args('reformat', args)

    assert media_stage['image_deletions'] == [{'selector': '#old-image'}]
    assert layout_stage['image_deletions'] == []


@pytest.mark.asyncio
async def test_scoped_description_stage_resolves_range_against_its_own_html(monkeypatch):
    from backend.local_edit import local_payload
    from backend.validation import parse

    source = ('<html><head></head><body><div><h1>Pump</h1>'
              '<h2 id="features-title">Key Features</h2>'
              '<p id="feature-copy">Stable operation.</p>'
              '<h2 id="specs-title">Specifications</h2>'
              '<p id="specs-copy">Voltage: Configurable</p></div></body></html>')
    layout_selector = 'body > div:nth-of-type(1) > section:nth-of-type(1)'
    confirmed = GenerateArgs(
        task_type='describe', requirements='扩写 Key Features 模块并参考图片调整该模块布局',
        content_scope='target', target_selector=layout_selector,
        scoped_layout_after=True, layout_requirements='按参考图重新组织 Key Features 模块',
        layout_range_start_selector='#features-title',
        layout_range_end_selector='#feature-copy', layout_target_selector=layout_selector,
        content_target_is_layout_range=True,
    )
    stage = _stage_args('generate', confirmed)
    seen = {}

    async def no_responsive_errors(*args, **kwargs):
        return []

    async def generator(html, args, repair):
        payload = local_payload(html, args, repair)
        seen['target'] = payload['targets'][0]['html']
        seen['selector'] = args['target_selector']
        return html.replace('Stable operation.', 'Stable and dependable operation.')

    monkeypatch.setattr('backend.service.check_responsive_layout', no_responsive_errors)
    monkeypatch.setattr('backend.validation.validate_description',
                        lambda *args, **kwargs: {'valid': True, 'errors': []})
    service = DemoService(generator=generator)
    ctx = RunContext(source=source, emit=lambda event: None, authorized=stage,
                     single_pass=True, responsive_widths=[])

    await service.execute(ctx, stage, generator)

    assert not ctx.failure, ctx.failure
    assert 'Key Features' in seen['target']
    assert 'Specifications' not in seen['target']
    assert parse(ctx.candidate).select_one('[data-uee-local-range="active"]') is not None
    assert 'Voltage: Configurable' in ctx.candidate


def test_scoped_generation_does_not_use_synthetic_layout_selector_as_content_target():
    args = GenerateArgs(
        task_type='describe', requirements='扩写 Key Features 并调整局部布局',
        content_scope='target', target_selector='body > div > section',
        scoped_layout_after=True,
        layout_range_start_selector='#features-title',
        layout_range_end_selector='#feature-copy',
        layout_target_selector='body > div > section',
        content_target_is_layout_range=True,
    )

    stage = _stage_args('generate', args)

    assert stage['target_selector'] == ''
    assert stage['content_target_is_layout_range'] is True


def test_combined_tool_order_requires_reformat_after_last_content_change():
    args = GenerateArgs(task_type='describe', requirements='扩写并重新排版', relayout_after=True)

    assert missing_edit_tools(args, ['reformat', 'generate']) == {'reformat'}
    assert missing_edit_tools(args, ['reformat', 'generate', 'reformat']) == set()


@pytest.mark.asyncio
async def test_relayout_with_authorized_text_edits_runs_modify_before_reformat():
    runtime = HermesEditRuntime()
    original = '<html><body><h3 id="feature">01 Durable construction</h3></body></html>'
    context = SimpleNamespace(
        source=original, authorized=None, viewport_width=1920, responsive_widths=[],
        product_info={}, product_fields={}, user_context=[], uploaded_images=[],
        trace=[], emit=lambda event: None, failure='', report=None,
        agent_repair_count=0,
    )
    args = GenerateArgs(
        task_type='relayout', requirements='Remove the prefix from the feature heading, then reformat.',
        target_selector='#feature',
        text_edits=[{'old': '01 ', 'new': ''}],
        layout_change_required=True,
    )

    class ExactEditService(FakeService):
        async def execute(self, ctx, stage_args):
            self.sources.append(ctx.source)
            ctx.trace.append(stage_args['task_type'])
            if stage_args['task_type'] == 'modify':
                from backend.validation import apply_authorized_edits, parse
                ctx.candidate = str(apply_authorized_edits(
                    parse(ctx.source), stage_args['target_selector'], stage_args['text_edits']))
            else:
                ctx.candidate = (ctx.source.replace('<body>', '<body><article>')
                                 .replace('</body>', '</article></body>'))

    service = ExactEditService()
    runtime.register('authorized-copy-layout', service, context, args)

    with pytest.raises(ValueError, match='先完成已确认的内容操作'):
        await runtime.dispatch('authorized-copy-layout', 'reformat', original)

    modified = await runtime.dispatch('authorized-copy-layout', 'modify', original)
    reformatted = await runtime.dispatch('authorized-copy-layout', 'reformat', modified['html'])

    assert modified['status'] == reformatted['status'] == 'success'
    assert 'Durable construction' in reformatted['html']
    assert '01 Durable' not in reformatted['html']
    assert service.sources == [original, modified['html']]


def test_page_relayout_can_place_an_authorized_image_without_a_local_modify_target():
    image_url = '/uploads/' + 'a' * 32 + '.png'
    args = GenerateArgs(
        task_type='relayout', requirements='将上传图片放到最合适的模块并调整整页构图',
        image_intent='insert', image_insertions=[{'src': image_url, 'alt': ''}],
        layout_change_required=True,
    )

    assert allowed_edit_tools(args) == {'reformat'}
    stage = _stage_args('reformat', args)
    assert stage['image_insertions'] == [{'src': image_url, 'alt': ''}]
    assert stage['image_target_selector'] == ''


class FakeService:
    def __init__(self):
        self.sources = []

    async def execute(self, ctx, args):
        self.sources.append(ctx.source)
        ctx.trace.append(args['task_type'])
        if args['task_type'] == 'describe':
            ctx.candidate = ctx.source.replace(
                '<p id="intro">Original</p>', '<p id="intro">Expanded copy</p>')
        elif args['task_type'] == 'modify':
            from backend.local_edit import apply_style_rules
            ctx.candidate = apply_style_rules(ctx.source, args.get('style_rules') or [])
        else:
            # Reformat changes the page structure while preserving the copy.
            ctx.candidate = (ctx.source.replace('<body>', '<body><article>')
                             .replace('</body>', '</article></body>'))


@pytest.mark.asyncio
async def test_confirmed_agent_tools_pass_previous_html_to_next_tool():
    runtime = HermesEditRuntime()
    original = '<html><body><p id="intro">Original</p></body></html>'
    context = SimpleNamespace(
        source=original, authorized=None, viewport_width=1920, responsive_widths=[390],
        product_info={'name': 'Pump'}, product_fields={}, user_context=['Generate and reformat'],
        uploaded_images=[], trace=[], emit=lambda event: None, failure='', report=None,
        agent_repair_count=0,
    )
    args = GenerateArgs(task_type='describe', requirements='Generate product copy and reformat', relayout_after=True)
    service = FakeService()
    runtime.register('confirmed-job', service, context, args)

    generated = await runtime.dispatch('confirmed-job', 'generate', original)
    reformatted = await runtime.dispatch('confirmed-job', 'reformat', generated['html'])

    assert generated['status'] == 'success'
    assert reformatted['status'] == 'success'
    assert 'Expanded copy' in reformatted['html']
    assert '<article>' in reformatted['html']
    assert service.sources == [original, generated['html']]
    assert context.trace == ['describe', 'relayout']
    assert context.candidate == reformatted['html']


@pytest.mark.asyncio
async def test_confirmed_generate_modify_reformat_tools_chain_latest_html(monkeypatch):
    async def skip_render(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.local_edit.check_rendered_styles', skip_render)
    monkeypatch.setattr('backend.service.check_responsive_layout', skip_render)
    runtime = HermesEditRuntime()
    original = '<html><body><h2 id="title">Pump</h2><p id="intro">Original</p></body></html>'
    context = SimpleNamespace(
        source=original, authorized=None, viewport_width=1920, responsive_widths=[390],
        product_info={}, product_fields={}, user_context=['Expand, style, then reformat'],
        uploaded_images=[], trace=[], emit=lambda event: None, failure='', report=None,
        agent_repair_count=0,
    )
    args = GenerateArgs(
        task_type='describe', requirements='Expand the intro, make the title orange, then reformat.',
        content_scope='target', target_selector='#intro',
        style_rules=[{'selector': '#title', 'style_changes': {'color': 'orange'}}],
        relayout_after=True,
    )
    service = FakeService()
    runtime.register('three-stage-job', service, context, args)

    generated = await runtime.dispatch('three-stage-job', 'generate', original)
    modified = await runtime.dispatch('three-stage-job', 'modify', generated['html'])
    reformatted = await runtime.dispatch('three-stage-job', 'reformat', modified['html'])

    assert [generated['status'], modified['status'], reformatted['status']] == ['success'] * 3, (
        generated, modified, reformatted)
    assert 'Expanded copy' in reformatted['html']
    from backend.validation import parse
    from backend.local_edit import style_maps_agree
    title = parse(reformatted['html']).select_one('#title')
    assert title is not None
    declarations = dict(part.split(':', 1) for part in title.get('style', '').split(';') if ':' in part)
    assert style_maps_agree({'color': 'orange'}, declarations)
    assert service.sources == [original, generated['html'], modified['html']]
    assert runtime.tool_trace('three-stage-job') == ['generate', 'modify', 'reformat']


@pytest.mark.asyncio
async def test_confirmed_style_survives_reformat_that_rebuilds_markup(monkeypatch):
    from bs4 import BeautifulSoup

    source = ('<html><body><main><h2>Product Highlights</h2>'
              '<p id="intro">Original copy.</p></main></body></html>')
    style_rule = {'selector': 'body > main > h2:nth-of-type(1)',
                  'style_changes': {'color': '#ff7a00'}}
    args = GenerateArgs(
        task_type='describe', requirements='Expand the intro and restyle Product Highlights, then reformat.',
        content_scope='target', target_selector='#intro', content_requirements='Expand the intro.',
        style_rules=[style_rule], relayout_after=True, layout_change_required=True,
        layout_requirements='Reformat the full page and keep the Product Highlights text orange.',
    )
    service = DemoService()
    calls = []

    async def skip_render(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.local_edit.check_rendered_styles', skip_render)
    monkeypatch.setattr('backend.generator.check_local_rendering', skip_render)
    monkeypatch.setattr('backend.service.check_responsive_layout', skip_render)

    async def execute(stage_context, stage_args):
        calls.append((stage_args['task_type'], stage_context.source))
        if stage_args['task_type'] == 'describe':
            stage_context.candidate = stage_context.source.replace('Original copy.', 'Expanded copy.')
        elif stage_args['task_type'] == 'modify':
            from backend.local_edit import apply_style_rules
            stage_context.candidate = apply_style_rules(stage_context.source, stage_args['style_rules'])
        else:
            assert 'Expanded copy.' in stage_context.source
            stage_context.candidate = (
                '<html><body><article><section><h2>Product Highlights</h2>'
                '<p id="intro">Expanded copy.</p></section></article></body></html>')
        stage_context.report = {'valid': True, 'errors': []}

    service.execute = execute
    context = RunContext(source=source, emit=lambda event: None, authorized=args.model_dump(),
                         viewport_width=640, responsive_widths=[390])
    runtime = HermesEditRuntime()
    runtime.register('style-after-layout', service, context, args.model_dump())

    for tool in ('generate', 'modify', 'reformat'):
        result = await runtime.dispatch('style-after-layout', tool)
        assert result['status'] == 'success', result

    final = BeautifulSoup(runtime.current_html('style-after-layout'), 'html.parser')
    heading = final.find('h2', string='Product Highlights')
    assert heading is not None
    assert '#ff7a00' in heading.get('style', '').lower()
    assert [task_type for task_type, _ in calls] == ['describe', 'modify', 'relayout']
    assert 'Expanded copy.' in calls[-1][1]


@pytest.mark.asyncio
async def test_exact_style_rules_are_applied_after_pure_page_reformat(monkeypatch):
    from backend.validation import parse

    source = ('<html><body><main><h1>Industrial Pump</h1>'
              '<a id="quote" href="mailto:sales@example.com">Request a Quote</a>'
              '</main></body></html>')
    args = GenerateArgs(
        task_type='relayout',
        requirements='保留现有内容并重做页面视觉样式。',
        execution_plan='整页改为浅灰背景和白色内容卡片，询价按钮使用橙色背景白字。',
        content_scope='whole_page', layout_change_required=True,
        style_rules=[{'selector': '#quote', 'style_changes': {
            'background-color': '#ff8622', 'color': '#ffffff',
        }}],
    )

    async def skip_render(*_args, **_kwargs):
        return None

    monkeypatch.setattr('backend.local_edit.check_rendered_styles', skip_render)
    monkeypatch.setattr('backend.generator.check_local_rendering', skip_render)
    monkeypatch.setattr('backend.service.check_responsive_layout', skip_render)

    class ReformatService:
        async def execute(self, stage_context, stage_args):
            if stage_args['task_type'] == 'modify':
                from backend.local_edit import apply_style_rules
                stage_context.candidate = apply_style_rules(
                    stage_context.source, stage_args['style_rules'])
            else:
                assert stage_args['task_type'] == 'relayout'
                # The HTML generator may rebuild wrappers and omit a precise
                # inline property; the confirmed structured rule is applied
                # afterwards to the uniquely remapped target.
                stage_context.candidate = (
                    '<html><body><article><h1>Industrial Pump</h1>'
                    '<a href="mailto:sales@example.com">Request a Quote</a>'
                    '</article></body></html>')
            stage_context.report = {'valid': True, 'errors': []}

    context = RunContext(source=source, emit=lambda _event: None, authorized=args.model_dump(),
                         viewport_width=1280, responsive_widths=[390])
    runtime = HermesEditRuntime()
    runtime.register('pure-reformat-style-contract', ReformatService(), context, args)

    modified = await runtime.dispatch('pure-reformat-style-contract', 'modify', source)
    assert modified['status'] == 'success', modified
    result = await runtime.dispatch('pure-reformat-style-contract', 'reformat', modified['html'])

    assert result['status'] == 'success', result
    button = parse(result['html']).find('a', string='Request a Quote')
    assert button is not None
    assert 'background-color:#ff8622' in button.get('style', '').replace(' ', '')
    assert 'color:#ffffff' in button.get('style', '').replace(' ', '')


@pytest.mark.asyncio
async def test_followup_reformat_is_a_terminal_stage_after_confirmed_content_tools():
    runtime = HermesEditRuntime()
    original = '<html><body><p>Original</p></body></html>'
    context = SimpleNamespace(
        source=original, authorized=None, viewport_width=1920, responsive_widths=[390],
        product_info={}, product_fields={}, user_context=[], uploaded_images=[],
        trace=[], emit=lambda event: None, failure='', report=None,
        agent_repair_count=0,
    )
    runtime.register('ordered-job', FakeService(), context, GenerateArgs(
        task_type='describe', requirements='Rewrite the copy and then reformat the page',
        relayout_after=True,
    ))

    with pytest.raises(ValueError, match='先完成已确认的内容操作'):
        await runtime.dispatch('ordered-job', 'reformat', original)
    generated = await runtime.dispatch('ordered-job', 'generate', original)
    reformatted = await runtime.dispatch('ordered-job', 'reformat', generated['html'])
    with pytest.raises(ValueError, match='整页排版已完成'):
        await runtime.dispatch('ordered-job', 'generate', reformatted['html'])

    assert generated['status'] == reformatted['status'] == 'success'
    assert reformatted['html'] == '<html><body><article><p>Original</p></article></body></html>'
    assert runtime.tool_trace('ordered-job') == ['generate', 'reformat']


@pytest.mark.asyncio
async def test_tool_dispatch_rejects_unconfirmed_job_wrong_scope_and_stale_html():
    runtime = HermesEditRuntime()
    with pytest.raises(ValueError, match='没有已确认的任务'):
        await runtime.dispatch('not-confirmed', 'generate', '<p>old</p>')

    context = SimpleNamespace(
        source='<p>source</p>', authorized=None, viewport_width=1920, responsive_widths=[390],
        product_info={}, product_fields={}, user_context=[], uploaded_images=[], trace=[],
        emit=lambda event: None, failure='', report=None, agent_repair_count=0,
    )
    runtime.register('job', FakeService(), context,
                     GenerateArgs(task_type='relayout', requirements='重排'))
    with pytest.raises(ValueError, match='不在本次确认范围'):
        await runtime.dispatch('job', 'generate', '<p>source</p>')
    with pytest.raises(ValueError, match='HTML 与当前任务快照不一致'):
        await runtime.dispatch('job', 'reformat', '<p>changed</p>')


@pytest.mark.asyncio
async def test_failed_tool_allows_at_most_one_agent_repair():
    class FailingService:
        async def execute(self, ctx, args):
            ctx.failure = '校验失败'

    runtime = HermesEditRuntime()
    context = SimpleNamespace(
        source='<p>source</p>', viewport_width=1920, responsive_widths=[390],
        product_info={}, product_fields={}, user_context=[], uploaded_images=[], trace=[],
        emit=lambda event: None, failure='', report=None, candidate=None, agent_repair_count=0,
    )
    runtime.register('job', FailingService(), context,
                     GenerateArgs(task_type='relayout', requirements='整页重排'))

    first = await runtime.dispatch('job', 'reformat')
    second = await runtime.dispatch('job', 'reformat')
    with pytest.raises(ValueError, match='修复次数上限'):
        await runtime.dispatch('job', 'reformat')

    assert [first['status'], second['status']] == ['error'] * 2
    state = runtime._jobs['job']
    assert state.tool_repair_counts == {'reformat': 1}
    assert context.agent_repair_count == 0


@pytest.mark.asyncio
async def test_combined_tool_stages_have_independent_bounded_validation_repairs():
    class StageService:
        calls = []

        async def execute(self, ctx, args):
            self.calls.append((args['task_type'], ctx.initial_repair))
            if len(self.calls) in {1, 3}:
                ctx.failure = f"{args['task_type']} 校验失败"
                ctx.last_repair = {
                    'previous_candidate': f"<html><body><p>failed {args['task_type']}</p></body></html>",
                    'previous_errors': [f"{args['task_type']} 校验失败"],
                }
                return
            ctx.candidate = ("<html><body><h1>Rewritten copy</h1></body></html>"
                             if args['task_type'] == 'describe'
                             else "<html><body><main><h1>Rewritten copy</h1></main></body></html>")

    source = '<html><body><p>Source copy</p></body></html>'
    context = SimpleNamespace(
        source=source, authorized=None, viewport_width=1920, responsive_widths=[390],
        product_info={}, product_fields={}, user_context=[], uploaded_images=[], trace=[],
        emit=lambda event: None, failure='', report=None, candidate=None,
        agent_repair_count=0, last_repair=None,
    )
    runtime = HermesEditRuntime()
    service = StageService()
    runtime.register('multi-stage-repair', service, context, GenerateArgs(
        task_type='describe', requirements='Rewrite copy and reformat the page', relayout_after=True,
    ))

    failed_generate = await runtime.dispatch('multi-stage-repair', 'generate')
    generated = await runtime.dispatch('multi-stage-repair', 'generate')
    failed_reformat = await runtime.dispatch('multi-stage-repair', 'reformat')
    reformatted = await runtime.dispatch('multi-stage-repair', 'reformat')

    assert [failed_generate['status'], generated['status'],
            failed_reformat['status'], reformatted['status']] == [
                'error', 'success', 'error', 'success',
            ]
    assert service.calls[1][1]['previous_errors'] == ['describe 校验失败']
    assert service.calls[3][1]['previous_errors'] == ['relayout 校验失败']
    assert runtime.tool_trace('multi-stage-repair') == ['generate', 'generate', 'reformat', 'reformat']
    assert runtime.successful_tools('multi-stage-repair') == ['generate', 'reformat']
    assert context.agent_repair_count == 0


@pytest.mark.asyncio
async def test_failed_dispatch_records_tool_and_stage_trace_for_job_snapshot():
    class FailingService:
        async def execute(self, ctx, args):
            ctx.trace.append('validate_html:mandatory')
            ctx.failure = 'HTML 校验失败'
            ctx.last_repair = {'previous_candidate': '<p>candidate</p>',
                               'previous_errors': ['overflow']}

    runtime = HermesEditRuntime()
    context = SimpleNamespace(
        source='<p>source</p>', viewport_width=1920, responsive_widths=[390],
        product_info={}, product_fields={}, user_context=[], uploaded_images=[], trace=[],
        emit=lambda event: None, failure='', report=None, candidate=None,
        agent_repair_count=0, last_repair=None,
    )
    runtime.register('trace-job', FailingService(), context,
                     GenerateArgs(task_type='relayout', requirements='整页排版'))

    result = await runtime.dispatch('trace-job', 'reformat')

    assert result['status'] == 'error'
    assert runtime.tool_trace('trace-job') == ['reformat']
    assert context.trace == ['validate_html:mandatory']
    assert context.last_repair['previous_candidate'] == '<p>candidate</p>'


@pytest.mark.asyncio
async def test_reformat_retry_receives_the_failed_candidate_and_errors():
    class FailingService:
        repairs = []
        async def execute(self, ctx, args):
            self.repairs.append(ctx.initial_repair)
            ctx.failure = 'HTML 校验失败'
            ctx.last_repair = {
                'previous_candidate': '<html><body><h3></h3><p>copy</p></body></html>',
                'previous_errors': ['新增空标题'],
            }

    service = FailingService()
    runtime = HermesEditRuntime()
    context = SimpleNamespace(
        source='<html><body><h3>Title</h3></body></html>', viewport_width=1920,
        responsive_widths=[390], product_info={}, product_fields={}, user_context=[],
        uploaded_images=[], trace=[], emit=lambda event: None, failure='', report=None,
        candidate=None, agent_repair_count=0, last_repair=None,
    )
    runtime.register('repair-context-job', service, context,
                     GenerateArgs(task_type='relayout', requirements='整页重排'))

    await runtime.dispatch('repair-context-job', 'reformat')
    await runtime.dispatch('repair-context-job', 'reformat')

    assert service.repairs[0] is None
    assert service.repairs[1]['previous_candidate'] == (
        '<html><body><h3></h3><p>copy</p></body></html>')
    assert service.repairs[1]['previous_errors'] == ['新增空标题']


@pytest.mark.asyncio
async def test_confirmed_execution_reasks_after_out_of_scope_tool_and_keeps_completed_html():
    source = '<html><body></body></html>'
    generated = '<html><body><h1>Industrial Pump</h1><p>Editable draft.</p></body></html>'
    args = GenerateArgs(task_type='describe', requirements='Generate a complete product description')

    class FakeRuntime:
        completed = []
        html = source

        def register(self, *args):
            return None

        def unregister(self, *args):
            return None

        def current_html(self, job_id):
            return self.html

        def intermediate_html(self, job_id):
            return None

        def successful_tools(self, job_id):
            return list(self.completed)

        def errors(self, job_id):
            return []

        def tool_trace(self, job_id):
            return list(self.completed)

    class FakeHermes:
        def __init__(self, runtime):
            self.runtime = runtime
            self.calls = []

        async def execute_edit_tools(self, messages, system_prompt, allowed):
            self.calls.append((messages, system_prompt, allowed))
            assert allowed == {'generate'}
            task = json.loads(messages[0].content)
            if len(self.calls) == 1:
                # The authorized generate stage completed before Hermes tried
                # to call an extra, unconfirmed reformat stage.
                self.runtime.html = generated
                self.runtime.completed.append('generate')
                raise OutOfScopeEditToolError(
                    'Hermes 编辑工具超出本次确认范围。',
                    details='reformat 未包含在已确认操作允许的工具中。',
                )
            assert task['completed_tools'] == ['generate']
            assert task['current_html'] == generated
            assert 'reformat' in task['repair_errors'][0]
            return {'kind': 'execution', 'tools': [], 'text': '已完成。'}

    runtime = FakeRuntime()
    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes(runtime)
    ctx = RunContext(source=source, emit=lambda event: None, authorized=args.model_dump())

    result = await service.execute_with_hermes_tools(ctx, args.model_dump(), 'scope-job', runtime)

    assert result['kind'] == 'execution'
    assert len(service.hermes_agent.calls) == 2
    assert ctx.candidate == generated
    assert ctx.trace == ['generate:hermes']


@pytest.mark.asyncio
async def test_out_of_scope_retry_falls_back_to_remaining_confirmed_tools():
    from backend.agent_contract import GenerateArgs

    source = '<html><body><p>Overview</p><img src="/uploads/original.png"></body></html>'
    completed_html = ('<html><body><p>Overview</p><img src="/uploads/replacement.png">'
                      '<section style="background:#111"><p>Overview</p></section></body></html>')
    args = GenerateArgs(
        task_type='relayout',
        requirements='Replace the image and reformat the page.',
        image_replacements=[{'selector': 'img', 'src': '/uploads/replacement.png'}],
        layout_change_required=True,
    ).model_dump()

    class FakeRuntime:
        def __init__(self):
            self.completed = []
            self.html = source
            self.dispatched = []

        def register(self, *args):
            return None

        def unregister(self, *args):
            return None

        def successful_tools(self, _job_id):
            return list(self.completed)

        def current_html(self, _job_id):
            return self.html

        def intermediate_html(self, _job_id):
            return None

        def errors(self, _job_id):
            return []

        def tool_trace(self, _job_id):
            return list(self.dispatched)

        async def dispatch(self, _job_id, tool_name):
            self.dispatched.append(tool_name)
            self.completed.append(tool_name)
            self.html = completed_html
            return {'name': tool_name, 'status': 'success', 'html': self.html}

    class FakeHermes:
        calls = 0

        async def execute_edit_tools(self, _messages, system_prompt, allowed):
            self.calls += 1
            assert allowed == {'modify', 'reformat'}
            assert '先完成本次全部 generate/modify 内容操作' in system_prompt
            assert '从原始 HTML 快照重新开始' in system_prompt
            raise OutOfScopeEditToolError(
                'Unconfirmed tool rejected.', details='Tried to call generate.'
            )

    runtime = FakeRuntime()
    service = DemoService(settings=Settings(api_key='test-key', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes()
    context = RunContext(source=source, emit=lambda _event: None,
                         authorized=args, responsive_widths=[])

    result = await service.execute_with_hermes_tools(
        context, args, 'fallback-job', runtime,
    )

    assert result['kind'] == 'execution'
    assert runtime.dispatched == ['modify', 'reformat']
    assert context.candidate == completed_html


@pytest.mark.asyncio
async def test_hermes_modify_tool_reuses_programmatic_style_path(monkeypatch):
    source = '<html><body><h1 id="title" style="color:black">Pump</h1><p>Keep</p></body></html>'
    runtime = HermesEditRuntime()

    class FakeHermes:
        async def execute_edit_tools(self, messages, system_prompt, allowed):
            assert allowed == {'modify'}
            task = json.loads(messages[0].content)
            assert 'modify' in system_prompt
            result = await runtime.dispatch(task['job_id'], 'modify', task['current_html'])
            assert result['status'] == 'success', result.get('error')
            return {'kind': 'execution', 'tools': ['modify'], 'text': '已修改。'}

    async def skip_rendered(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.generator.check_rendered_styles', skip_rendered)
    monkeypatch.setattr('backend.generator.check_local_rendering', skip_rendered)
    monkeypatch.setattr('backend.service.check_responsive_layout', skip_rendered)
    service = DemoService(settings=Settings(api_key='test', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes()
    args = GenerateArgs(task_type='modify', requirements='把标题改成蓝色', target_selector='#title',
                        style_only=True, style_changes={'color': 'blue'})
    ctx = RunContext(source=source, emit=lambda event: None, authorized=args.model_dump())

    report = await service.execute_hermes_task(ctx, args.model_dump(), 'confirmed-job', runtime)

    assert report['valid']
    assert 'color:blue' in ctx.candidate
    assert '<p>Keep</p>' in ctx.candidate
    assert 'modify:hermes' in ctx.trace


@pytest.mark.asyncio
@pytest.mark.parametrize('table_action,expected_headers,expected_trace', [
    ({'table_columns': 3}, ['Parameter', 'Value', 'Unit'], 'resize_table_columns:program'),
    ({'table_column_additions': [{'header': 'Notes', 'position': 3}]},
     ['Parameter', 'Value', 'Notes'], 'add_table_columns:program'),
])
async def test_hermes_table_structure_edits_use_program_path_without_html_generation(
        monkeypatch, table_action, expected_headers, expected_trace):
    from backend.validation import parse

    source = ('<html><body><table id="specs"><thead><tr><th>Parameter</th><th>Value</th></tr></thead>'
              '<tbody><tr><td>Voltage</td><td>220 V</td></tr></tbody></table></body></html>')
    runtime = HermesEditRuntime()

    class FakeHermes:
        async def execute_edit_tools(self, messages, system_prompt, allowed):
            assert allowed == {'modify'}
            task = json.loads(messages[0].content)
            result = await runtime.dispatch(task['job_id'], 'modify', task['current_html'])
            assert result['status'] == 'success', result.get('error')
            return {'kind': 'execution', 'tools': ['modify'], 'text': '已完成。'}

    async def skip_rendered(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.service.check_responsive_layout', skip_rendered)
    service = DemoService(settings=Settings(api_key='test', agent_runtime='hermes'))
    service.hermes_agent = FakeHermes()
    args = GenerateArgs(task_type='modify', requirements='调整规格表列结构',
                        table_target_selector='#specs', **table_action)
    ctx = RunContext(source=source, emit=lambda event: None, authorized=args.model_dump())

    report = await service.execute_hermes_task(ctx, args.model_dump(), 'table-edit-job', runtime)

    assert report['valid'], report['errors']
    assert [cell.get_text(strip=True) for cell in parse(ctx.candidate).select('#specs thead th')] == expected_headers
    assert expected_trace in ctx.trace
    assert 'modify:hermes' in ctx.trace


def test_internal_edit_tool_requires_gateway_key_and_confirmed_job(monkeypatch):
    service = DemoService(settings=Settings(api_key='test', agent_runtime='hermes',
                                            hermes_api_key='test-internal-key'))
    monkeypatch.setattr(main, 'service', service)
    monkeypatch.setattr(main, 'hermes_edit_runtime', HermesEditRuntime())
    with TestClient(main.app) as client:
        payload = {'tool': 'generate', 'job_id': 'unconfirmed', 'current_html': '<p>Keep</p>'}
        assert client.post('/internal/hermes-edit-tool', json=payload).status_code == 401
        response = client.post('/internal/hermes-edit-tool', json=payload,
                               headers={'X-Hermes-Tool-Key': 'test-internal-key'})

    assert response.json()['status'] == 'error'
    assert '没有已确认的任务' in response.json()['error']
