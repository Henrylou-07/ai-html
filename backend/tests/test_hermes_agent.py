import json
from io import BytesIO

import pytest
import httpx

from backend.hermes_agent import (HermesAgentClient, InvalidProposalError, OutOfScopeEditToolError,
                                  parse_agent_response, parse_execution_response)
from backend.agent_contract import GenerateArgs
from backend.config import Settings
from backend.hermes_proposal_mcp import execute_edit_tool, handle_request
from backend.service import DemoService


def test_unexpected_agent_tool_is_reported_as_a_correctable_proposal_error():
    response = {'output': [{
        'type': 'function_call', 'name': 'mcp__smart_edit__modify',
        'arguments': '{}', 'call_id': 'unexpected-tool',
    }]}

    with pytest.raises(InvalidProposalError, match='不允许的工具'):
        parse_agent_response(response)


@pytest.mark.asyncio
async def test_hermes_read_timeout_is_reported_as_processing_timeout_not_connection_failure():
    async def timeout_request(request):
        raise httpx.ReadTimeout("upstream still processing", request=request)

    client = HermesAgentClient(
        "http://hermes.test/v1", timeout=420,
        client=httpx.AsyncClient(transport=httpx.MockTransport(timeout_request)),
    )

    with pytest.raises(ValueError, match="等待 Hermes 响应超时") as exc:
        await client.respond("session-1", [], "system")

    assert "网关可能仍在处理" in str(exc.value)
    assert "无法连接 Hermes Agent 服务" not in str(exc.value)
    await client.client.aclose()


@pytest.mark.asyncio
async def test_hermes_connect_error_is_reported_as_connection_failure():
    async def failed_connection(request):
        raise httpx.ConnectError("connection refused", request=request)

    client = HermesAgentClient(
        "http://hermes.test/v1", client=httpx.AsyncClient(transport=httpx.MockTransport(failed_connection)),
    )

    with pytest.raises(ValueError, match="无法连接 Hermes Agent 服务"):
        await client.respond("session-1", [], "system")

    await client.client.aclose()


@pytest.mark.asyncio
async def test_malformed_dynamic_clarification_is_repaired_once_without_failing_the_turn():
    bad = {
        'type': 'clarification', 'question': '希望怎么处理这段内容？',
        'options': [{'label': '改写', 'recommended': True}],
    }
    good = {
        'type': 'clarification', 'question': '希望怎么处理这段内容？',
        'options': [
            {'label': '改写成更简洁的介绍', 'recommended': True},
            {'label': '补充使用场景', 'recommended': False},
            {'label': '只调整语气，保留内容', 'recommended': False},
        ],
    }
    responses = [
        {'output': [{'type': 'message', 'role': 'assistant', 'content': [
            {'type': 'output_text', 'text': json.dumps(bad, ensure_ascii=False)}]}]},
        {'output': [{'type': 'message', 'role': 'assistant', 'content': [
            {'type': 'output_text', 'text': json.dumps(good, ensure_ascii=False)}]}]},
    ]
    request_bodies = []

    async def respond(request):
        request_bodies.append(json.loads(request.content))
        return httpx.Response(200, json=responses.pop(0))

    client = HermesAgentClient(
        'http://hermes.test/v1', client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    result = await client.respond('session', [{'role': 'user', 'content': '帮我改一下'}], 'system')

    assert result['kind'] == 'clarification'
    assert result['clarification']['question'] == good['question']
    assert len(result['clarification']['options']) == 3
    assert len(request_bodies) == 2
    assert '仅修正输出' in request_bodies[1]['input'][-1]['content']
    await client.client.aclose()


def test_demo_service_uses_hermes_specific_timeout():
    service = DemoService(settings=Settings(timeout=120, hermes_timeout=420, agent_runtime="hermes"))

    assert service.hermes_agent.timeout == 420


def test_hermes_response_returns_edit_proposal_from_allowlisted_mcp_tool():
    proposal = {"task_type": "modify", "requirements": "将标题改为橙色"}
    normalized = GenerateArgs.model_validate(proposal).model_dump()
    response = {
        "output": [
            {"type": "function_call", "name": "tool_search", "call_id": "search-1", "arguments": json.dumps({"queries": ["smart_edit propose_edit"]})},
            {"type": "function_call_output", "call_id": "search-1", "output": "tool search result"},
            {"type": "function_call", "name": "tool_call", "call_id": "bad-call", "arguments": json.dumps({"calls": [{"arguments": proposal}]})},
            {"type": "function_call_output", "call_id": "bad-call", "output": '{"error":"tool_call calls[0] requires a name"}'},
            {"type": "function_call", "name": "tool_call", "call_id": "call-1", "arguments": json.dumps({"calls": [{"name": "mcp__smart_edit__propose_edit", "arguments": proposal}]})},
            {"type": "function_call_output", "call_id": "call-1", "output": json.dumps({"result": json.dumps({"proposal": normalized})})},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "将标题调整为橙色。"}]},
        ]
    }

    result = parse_agent_response(response)

    assert result["kind"] == "proposal"
    assert result["proposal"] == GenerateArgs.model_validate(proposal).model_dump()
    assert result["text"] == "将标题调整为橙色。"


def test_hermes_accepts_direct_validated_proposal_tool_call():
    proposal = GenerateArgs.model_validate({
        'task_type': 'modify', 'requirements': '在介绍段落后插入已上传图片',
        'target_selector': '#intro',
        'image_insertions': [{'src': '/uploads/' + 'a' * 32 + '.png', 'alt': ''}],
    }).model_dump()
    response = {'output': [
        {'type': 'function_call', 'name': 'mcp__smart_edit__propose_edit', 'call_id': 'direct-1',
         'arguments': json.dumps(proposal, ensure_ascii=False)},
        {'type': 'function_call_output', 'call_id': 'direct-1',
         'output': json.dumps({'result': {'structuredContent': {'proposal': proposal}}}, ensure_ascii=False)},
    ]}

    result = parse_agent_response(response)

    assert result == {'kind': 'proposal', 'proposal': proposal, 'text': ''}


def test_hermes_setup_keeps_project_edit_tools_eager_to_avoid_nested_bridge_json(tmp_path):
    import yaml
    from backend.hermes_setup import configure_hermes_profile

    project = tmp_path / 'project'
    python = project / '.venv' / 'Scripts' / 'python.exe'
    python.parent.mkdir(parents=True)
    python.write_bytes(b'')
    profile = tmp_path / 'hermes-profile'
    settings = Settings(api_key='test-api-key', hermes_api_key='test-hermes-key')

    config_path = configure_hermes_profile(profile, settings, project_root=project)
    config = yaml.safe_load(config_path.read_text(encoding='utf-8'))

    assert config['tools']['tool_search']['enabled'] == 'off'
    assert config['tools']['tool_search']['defer'] == []


def test_hermes_setup_uses_configured_internal_tool_callback_url(tmp_path, monkeypatch):
    import yaml
    from backend.hermes_setup import configure_hermes_profile

    project = tmp_path / 'project'
    python = project / '.venv' / 'Scripts' / 'python.exe'
    python.parent.mkdir(parents=True)
    python.write_bytes(b'')
    profile = tmp_path / 'hermes-profile'
    settings = Settings(api_key='test-api-key', hermes_api_key='test-hermes-key')
    callback_url = 'http://127.0.0.1:18764/internal/hermes-edit-tool'
    monkeypatch.setenv('DEMO_INTERNAL_TOOL_URL', callback_url)

    config_path = configure_hermes_profile(profile, settings, project_root=project)
    config = yaml.safe_load(config_path.read_text(encoding='utf-8'))

    assert config['mcp_servers']['smart_edit']['env']['DEMO_INTERNAL_TOOL_URL'] == callback_url


@pytest.mark.parametrize("tool_arguments", [
    lambda proposal: {"name": "mcp__smart_edit__propose_edit", "arguments": proposal},
    lambda proposal: {"calls": {"name": "mcp__smart_edit__propose_edit", "arguments": proposal}},
    lambda proposal: {"calls": json.dumps([{
        "name": "mcp__smart_edit__propose_edit",
        "arguments": json.dumps(proposal, ensure_ascii=False),
    }], ensure_ascii=False)},
])
def test_hermes_response_accepts_supported_single_tool_call_envelopes(tool_arguments):
    proposal = {"task_type": "modify", "requirements": "将标题改为蓝色"}
    normalized = GenerateArgs.model_validate(proposal).model_dump()
    response = {"output": [
        {"type": "function_call", "name": "tool_call", "call_id": "call-1",
         "arguments": json.dumps(tool_arguments(proposal), ensure_ascii=False)},
        {"type": "function_call_output", "call_id": "call-1",
         "output": json.dumps({"result": {"proposal": normalized}}, ensure_ascii=False)},
    ]}

    result = parse_agent_response(response)

    assert result["kind"] == "proposal"
    assert result["proposal"] == normalized


def test_hermes_response_returns_direct_reply_without_proposal():
    response = {"output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "你好。"}]}]}

    assert parse_agent_response(response) == {"kind": "reply", "text": "你好。"}


def test_hermes_response_extracts_clarification_after_explanatory_text():
    clarification = {
        'type': 'clarification',
        'question': '你希望页面介绍哪款产品？',
        'options': [
            {'label': '提供产品名称后生成介绍', 'recommended': True},
            {'label': '先生成通用内容框架', 'recommended': False},
            {'label': '先不生成，稍后补充资料', 'recommended': False},
        ],
    }
    response = {'output': [{
        'type': 'message', 'role': 'assistant', 'content': [{
            'type': 'output_text',
            'text': '我需要先确认产品对象。\n\n' + json.dumps(clarification, ensure_ascii=False),
        }],
    }]}

    assert parse_agent_response(response) == {
        'kind': 'clarification',
        'clarification': {key: value for key, value in clarification.items() if key != 'type'},
    }


@pytest.mark.parametrize("tool_name", ["terminal", "mcp__smart_edit__execute_html", "mcp__other__propose_edit"])
def test_hermes_response_rejects_any_non_allowlisted_tool(tool_name):
    response = {"output": [{"type": "function_call", "name": tool_name, "arguments": "{}"}]}

    with pytest.raises(ValueError):
        parse_agent_response(response)


def test_hermes_response_rejects_invalid_proposal_payload():
    response = {"output": [{"type": "function_call", "name": "tool_call", "call_id": "call-1",
                            "arguments": json.dumps({"calls": [{"name": "mcp__smart_edit__propose_edit", "arguments": "not-json"}]})},
                            {"type": "function_call_output", "call_id": "call-1", "output": "{}"}]}

    with pytest.raises(ValueError):
        parse_agent_response(response)


def test_hermes_malformed_tool_call_is_marked_retryable_without_accepting_partial_args():
    response = {"output": [
        {"type": "function_call", "name": "tool_call", "call_id": "call-1",
         "arguments": json.dumps({"calls": "{\"name\":\"mcp__smart_edit__propose_edit\", bad-json"})},
        {"type": "function_call_output", "call_id": "call-1", "output": "{}"},
    ]}

    with pytest.raises(InvalidProposalError, match="参数无效"):
        parse_agent_response(response)


def test_hermes_conflicting_valid_proposals_are_retryable_and_never_silently_selected():
    first = GenerateArgs.model_validate({
        'task_type': 'describe',
        'requirements': 'Rewrite the copy and preserve the current layout.',
        'content_scope': 'whole_page',
    }).model_dump()
    second = GenerateArgs.model_validate({
        'task_type': 'relayout',
        'requirements': 'Rewrite the copy and reorganize the full page layout.',
        'layout_change_required': True,
    }).model_dump()
    response = {'output': []}
    for index, proposal in enumerate((first, second), start=1):
        call_id = f'proposal-{index}'
        response['output'].extend([
            {'type': 'function_call', 'name': 'mcp__smart_edit__propose_edit',
             'call_id': call_id, 'arguments': proposal},
            {'type': 'function_call_output', 'call_id': call_id,
             'output': json.dumps({'proposal': proposal}, ensure_ascii=False)},
        ])

    with pytest.raises(InvalidProposalError, match='互相冲突'):
        parse_agent_response(response)


def test_hermes_can_use_mcp_validated_echo_when_nested_bridge_json_is_malformed():
    proposal = GenerateArgs.model_validate({
        'task_type': 'modify', 'requirements': '在介绍段落后插入已上传图片',
        'target_selector': '#intro',
        'image_insertions': [{'src': '/uploads/' + 'a' * 32 + '.png', 'alt': ''}],
    }).model_dump()
    response = {'output': [
        {'type': 'function_call', 'name': 'tool_call', 'call_id': 'call-1',
         'arguments': json.dumps({'calls': '{ malformed nested json'})},
        {'type': 'function_call_output', 'call_id': 'call-1',
         'output': json.dumps({'result': {'structuredContent': {'proposal': proposal}}})},
    ]}

    result = parse_agent_response(response)

    assert result['kind'] == 'proposal'
    assert result['proposal'] == proposal


def test_proposal_mcp_only_echoes_validated_parameters_without_mutating_html():
    proposal = {"task_type": "relayout", "requirements": "保留原文并重新组织构图"}
    response = handle_request({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "propose_edit", "arguments": proposal},
    })

    assert response["result"]["structuredContent"]["proposal"] == GenerateArgs.model_validate(proposal).model_dump()
    assert "HTML" in response["result"]["content"][0]["text"] or "proposal" in response["result"]["content"][0]["text"]


def test_hermes_response_rejects_an_underlying_tool_outside_the_mcp_allowlist():
    response = {"output": [{"type": "function_call", "name": "tool_call", "call_id": "call-1",
                            "arguments": json.dumps({"calls": [{"name": "terminal", "arguments": {}}]})}]}

    with pytest.raises(ValueError):
        parse_agent_response(response)


def test_execution_response_accepts_multiple_confirmed_edit_tools_in_order():
    response = {'output': [
        {'type': 'function_call', 'name': 'tool_call', 'call_id': 'call-1',
         'arguments': json.dumps({'calls': [
             {'name': 'mcp__smart_edit__generate', 'arguments': {'job_id': 'j', 'current_html': '<p>x</p>'}},
         ]})},
        {'type': 'function_call_output', 'call_id': 'call-1', 'output': '{"status":"success"}'},
        {'type': 'function_call', 'name': 'tool_call', 'call_id': 'call-2',
         'arguments': json.dumps({'calls': [
             {'name': 'mcp__smart_edit__reformat', 'arguments': {'job_id': 'j', 'current_html': '<p>y</p>'}},
         ]})},
        {'type': 'function_call_output', 'call_id': 'call-2', 'output': '{"status":"success"}'},
        {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '完成。'}]},
    ]}

    result = parse_execution_response(response, {'generate', 'reformat'})

    assert result == {'kind': 'execution', 'tools': ['generate', 'reformat'], 'text': '完成。'}


def test_execution_response_rejects_tools_outside_confirmed_scope():
    response = {'output': [{
        'type': 'function_call', 'name': 'tool_call', 'call_id': 'call-1',
        'arguments': json.dumps({'calls': [
            {'name': 'mcp__smart_edit__reformat', 'arguments': {'job_id': 'j', 'current_html': '<p>x</p>'}},
        ]}),
    }, {'type': 'function_call_output', 'call_id': 'call-1', 'output': '{"status":"success"}'}]}

    with pytest.raises(OutOfScopeEditToolError, match='超出本次确认范围'):
        parse_execution_response(response, {'modify'})


def test_execution_response_accepts_legacy_single_tool_envelope():
    response = {'output': [
        {'type': 'function_call', 'name': 'tool_call', 'call_id': 'legacy-1',
         'arguments': json.dumps({'name': 'mcp__smart_edit__modify',
                                  'arguments': {'job_id': 'j', 'current_html': '<p>x</p>'}})},
        {'type': 'function_call_output', 'call_id': 'legacy-1', 'output': '{"status":"success"}'},
    ]}

    assert parse_execution_response(response, {'modify'}) == {
        'kind': 'execution', 'tools': ['modify'], 'text': ''}


def test_execution_response_accepts_confirmed_native_mcp_tool_call():
    response = {'output': [
        {'type': 'function_call', 'name': 'mcp__smart_edit__modify', 'call_id': 'native-1',
         'arguments': json.dumps({'job_id': 'j'})},
        {'type': 'function_call_output', 'call_id': 'native-1',
         'output': '{"status":"success","html":"<p>Updated</p>"}'},
        {'type': 'message', 'role': 'assistant',
         'content': [{'type': 'output_text', 'text': '已完成。'}]},
    ]}

    assert parse_execution_response(response, {'modify'}) == {
        'kind': 'execution', 'tools': ['modify'], 'text': '已完成。'}


def test_execution_response_classifies_no_edit_tool_call_for_bounded_recovery():
    from backend.hermes_agent import NoEditToolCallError

    response = {'output': [
        {'type': 'function_call', 'name': 'tool_search', 'call_id': 'search-1',
         'arguments': {'query': 'smart edit tools'}},
        {'type': 'function_call_output', 'call_id': 'search-1', 'output': 'Found edit tools.'},
        {'type': 'message', 'role': 'assistant',
         'content': [{'type': 'output_text', 'text': 'I will edit the page.'}]},
    ]}

    with pytest.raises(NoEditToolCallError):
        parse_execution_response(response, {'generate'})


def test_execution_response_rejects_native_tool_outside_confirmed_scope():
    response = {'output': [
        {'type': 'function_call', 'name': 'mcp__smart_edit__reformat', 'call_id': 'native-2',
         'arguments': json.dumps({'job_id': 'j'})},
        {'type': 'function_call_output', 'call_id': 'native-2', 'output': '{"status":"success"}'},
    ]}

    with pytest.raises(ValueError, match='超出本次确认范围'):
        parse_execution_response(response, {'modify'})


def test_proposal_mcp_does_not_expose_any_mutating_tool():
    response = handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert [tool["name"] for tool in response["result"]["tools"]] == [
        "propose_edit", "generate", "modify", "reformat",
    ]


def test_mcp_edit_tool_returns_full_html_status_and_error(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({'status': 'success', 'html': '<p>Updated</p>', 'error': ''}).encode()

    captured = {}
    def fake_urlopen(request, timeout):
        captured['payload'] = json.loads(request.data)
        return Response()

    monkeypatch.setattr('backend.hermes_proposal_mcp.urlopen', fake_urlopen)
    result = execute_edit_tool('modify', {'job_id': 'job-1', 'current_html': '<p>Original</p>'})

    assert result == {'status': 'success', 'html': '<p>Updated</p>', 'error': '', 'trace': []}
    assert captured['payload']['tool'] == 'modify'
    assert captured['payload']['job_id'] == 'job-1'
