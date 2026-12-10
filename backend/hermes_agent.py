"""HTTP client and response parser for the Hermes Agent runtime."""

import json
import re
from urllib.parse import urljoin

import httpx

from .agent_contract import GenerateArgs, generate_args_contract_version


HERMES_PROPOSAL_TOOL = 'mcp__smart_edit__propose_edit'


class InvalidProposalError(ValueError):
    """The model tried to propose an edit, but its tool payload was malformed."""

    def __init__(self, message, *, details=''):
        super().__init__(message)
        self.details = details


class InvalidClarificationPayload(ValueError):
    """The Agent selected clarification but returned an invalid UI payload."""


class ProposalToolContractError(ValueError):
    """The MCP proposal worker and backend did not exchange the same contract payload."""


class ConflictingProposalsError(InvalidProposalError):
    """The Agent returned multiple individually valid but inconsistent proposals."""


class OutOfScopeEditToolError(ValueError):
    """The Agent attempted an edit tool not authorized by the confirmed task."""

    def __init__(self, message, *, details=''):
        super().__init__(message)
        self.details = details


class NoEditToolCallError(ValueError):
    """Hermes returned an answer without calling a confirmed edit tool."""

    def __init__(self, message='Hermes 未调用编辑工具，没有生成结果。', *, details=''):
        super().__init__(message)
        self.details = details


def _proposal_validation_details(error):
    """Translate schema failures into actionable field feedback without echoing raw input."""
    try:
        validation_errors = error.errors(include_input=False, include_url=False)
    except (AttributeError, TypeError):
        return '请检查工具参数字段名、类型及允许值后重新提交。'

    details = []
    for item in validation_errors[:5]:
        location = '.'.join(str(part) for part in item.get('loc', ())) or '参数'
        message = str(item.get('msg', '参数格式无效'))
        field_name = location.split('.')[0]
        field = GenerateArgs.model_fields.get(field_name)
        hint = f'字段说明：{field.description}' if field and field.description else ''
        if field_name == 'table_columns':
            hint = ('该参数仅用于将已有两列表格转换为三列，不表示新生成表格的列数；'
                    '未明确要求此项现有表格转换时应省略。')
        details.append(f'{location}：{message}' + (f'。{hint}' if hint else ''))
    return '；'.join(details) if details else '请检查工具参数字段名、类型及允许值后重新提交。'


def _proposal_style_validation_feedback(proposal):
    """Validate CSS value semantics before a proposal reaches service execution."""
    from .validation import validate_style_changes

    groups = [('style_changes', proposal.get('style_changes') or {})]
    groups.extend((f'style_rules[{index}].style_changes', rule.get('style_changes') or {})
                  for index, rule in enumerate(proposal.get('style_rules') or []))
    feedback = []
    for path, changes in groups:
        for property_name, value in changes.items():
            try:
                validate_style_changes({property_name: value})
            except (TypeError, ValueError) as exc:
                feedback.append(
                    f'{path}.{property_name}：{exc} 每个属性请单独作为一个键，值只保留该属性的 CSS 值。'
                )
                if len(feedback) >= 5:
                    return '；'.join(feedback)
    return '；'.join(feedback)


def _raise_for_invalid_proposal_styles(proposal):
    feedback = _proposal_style_validation_feedback(proposal)
    if feedback:
        raise InvalidProposalError(
            'Hermes 编辑方案中的样式参数无效；没有创建编辑操作。',
            details=feedback,
        )


def _proposal_diff_paths(left, right, prefix=''):
    """Return changed field paths without logging or exposing field values."""
    if isinstance(left, dict) and isinstance(right, dict):
        paths = []
        for key in sorted(set(left) | set(right)):
            path = f'{prefix}.{key}' if prefix else str(key)
            if key not in left or key not in right:
                paths.append(path)
            else:
                paths.extend(_proposal_diff_paths(left[key], right[key], path))
            if len(paths) >= 8:
                return paths[:8]
        return paths
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return [f'{prefix}.length' if prefix else 'length']
        paths = []
        for index, (first, second) in enumerate(zip(left, right)):
            paths.extend(_proposal_diff_paths(first, second, f'{prefix}[{index}]'))
            if len(paths) >= 8:
                return paths[:8]
        return paths
    if type(left) is not type(right) or left != right:
        return [prefix or 'proposal']
    return []


def _output_text(response):
    parts = []
    for item in response.get('output', []):
        if item.get('type') != 'message' or item.get('role') != 'assistant':
            continue
        for part in item.get('content', []):
            if part.get('type') == 'output_text' and isinstance(part.get('text'), str):
                parts.append(part['text'])
    return '\n'.join(part for part in parts if part.strip()).strip()


def parse_clarification_payload(text):
    """Parse the Agent's structured clarification response, if present."""
    if not isinstance(text, str):
        return None
    candidate = text.strip()
    decoder = json.JSONDecoder()
    payload = None
    # Hermes may add a short natural-language preface or wrap the structured
    # object in a Markdown code fence. Extract only a valid JSON object, rather
    # than requiring it to occupy the entire assistant message.
    for match in re.finditer(r'\{', candidate):
        try:
            parsed, _ = decoder.raw_decode(candidate[match.start():])
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict) and parsed.get('type') == 'clarification':
            payload = parsed
            break
    if payload is None:
        return None
    question = payload.get('question')
    options = payload.get('options')
    if not isinstance(question, str) or not question.strip() or len(question.strip()) > 300:
        raise InvalidClarificationPayload('澄清问题格式无效。')
    if not isinstance(options, list) or len(options) != 3:
        raise InvalidClarificationPayload('澄清选项必须为三个。')
    normalized = []
    for option in options:
        if not isinstance(option, dict):
            raise InvalidClarificationPayload('澄清选项格式无效。')
        label = option.get('label')
        recommended = option.get('recommended', False)
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > 120 or not isinstance(recommended, bool):
            raise InvalidClarificationPayload('澄清选项格式无效。')
        normalized.append({'label': label.strip(), 'recommended': recommended})
    if len({item['label'].casefold() for item in normalized}) != 3:
        raise InvalidClarificationPayload('澄清选项不能重复。')
    if sum(item['recommended'] for item in normalized) != 1 or not normalized[0]['recommended']:
        raise InvalidClarificationPayload('推荐选项必须且只能有一个，并排在第一位。')
    return {'question': question.strip(), 'options': normalized}


def _normalize_tool_call_envelope(value, allow_incomplete=False):
    """Normalize Hermes tool_call payload variants to a list of named calls."""
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise ValueError('Hermes 工具调用参数必须是对象。')
    calls = value.get('calls')
    if calls is None and value.get('name'):
        calls = [value]  # Legacy Hermes single-call envelope.
    elif isinstance(calls, str):
        calls = json.loads(calls)
    elif isinstance(calls, dict):
        calls = [calls]
    if not isinstance(calls, list):
        raise ValueError('Hermes 工具调用缺少 calls。')
    normalized = []
    for item in calls:
        if not isinstance(item, dict):
            raise ValueError('Hermes 工具调用缺少工具名称。')
        if not isinstance(item.get('name', ''), str) or (not item.get('name') and not allow_incomplete):
            raise ValueError('Hermes 工具调用缺少工具名称。')
        arguments = item.get('arguments', {})
        if arguments in (None, ''):
            arguments = {}
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        if not isinstance(arguments, dict):
            raise ValueError('Hermes 工具调用参数必须是对象。')
        normalized.append({'name': item.get('name', ''), 'arguments': arguments})
    return normalized


def parse_agent_response(response):
    """Return a direct reply or one validated, non-mutating edit proposal."""
    output = response.get('output') if isinstance(response, dict) else None
    if not isinstance(output, list):
        raise ValueError('Hermes 没有返回有效结果。')
    calls = [item for item in output if item.get('type') == 'function_call']
    text = _output_text(response)
    unexpected = [item.get('name') for item in calls
                  if item.get('name') not in {'tool_search', 'tool_describe', 'tool_call', HERMES_PROPOSAL_TOOL}]
    if unexpected:
        names = ', '.join(str(name) for name in unexpected[:3] if name)
        raise InvalidProposalError(
            'Hermes 调用了不允许的工具；没有创建编辑操作。',
            details=('当前回合只允许直接回复、澄清，或调用唯一的编辑提案工具。'
                     + (f' 意外调用：{names}。' if names else '')),
        )
    direct_proposals = [item for item in calls if item.get('name') == HERMES_PROPOSAL_TOOL]
    tool_calls = [item for item in calls if item.get('name') == 'tool_call']
    if not tool_calls and not direct_proposals:
        if not text:
            raise ValueError('Hermes 未返回有效回复，请重试。')
        clarification = parse_clarification_payload(text)
        if clarification:
            return {'kind': 'clarification', 'clarification': clarification}
        return {'kind': 'reply', 'text': text}
    successful = []
    for direct_call in direct_proposals:
        call_id = direct_call.get('call_id')
        tool_results = [item for item in output
                        if item.get('type') == 'function_call_output' and item.get('call_id') == call_id]
        if not call_id or len(tool_results) != 1:
            raise InvalidProposalError('Hermes 编辑提案工具未成功返回；没有创建编辑操作。')
        try:
            raw = direct_call.get('arguments', {})
            if isinstance(raw, str):
                raw = json.loads(raw)
            proposal = GenerateArgs.model_validate(raw).model_dump()
            echoed_payload = _find_echoed_proposal_payload(tool_results[0].get('output', ''))
            if echoed_payload is None:
                raise ValueError('提案工具没有回传规范化参数。')
            echoed = GenerateArgs.model_validate(echoed_payload['proposal']).model_dump()
        except Exception as exc:
            if isinstance(exc, ProposalToolContractError):
                raise
            raise InvalidProposalError(
                'Hermes 编辑方案参数无效；没有创建编辑操作。',
                details=_proposal_validation_details(exc),
            ) from exc
        echoed_version = echoed_payload.get('contract_version')
        current_version = generate_args_contract_version()
        if echoed_version and echoed_version != current_version:
            raise ProposalToolContractError(
                'Hermes 提案工具与后端加载了不同版本的参数定义；请同时重启 Hermes Gateway 和编辑服务。'
            )
        if proposal != echoed:
            changed = ', '.join(_proposal_diff_paths(proposal, echoed)) or '未知字段'
            if not echoed_version:
                raise ProposalToolContractError(
                    f'Hermes 提案工具未报告参数版本，且回显字段不一致（{changed}）；'
                    '请同时重启 Hermes Gateway 和编辑服务。'
                )
            raise ProposalToolContractError(
                f'Hermes 提案工具回显与本次调用不一致（{changed}）；没有创建编辑操作。'
            )
        _raise_for_invalid_proposal_styles(proposal)
        successful.append(proposal)
    for tool_call in tool_calls:
        call_id = tool_call.get('call_id')
        tool_results = [item for item in output
                        if item.get('type') == 'function_call_output' and item.get('call_id') == call_id]
        if not call_id or len(tool_results) != 1:
            raise ValueError('Hermes 编辑提案工具未成功返回；没有创建编辑操作。')
        try:
            underlying_calls = _normalize_tool_call_envelope(tool_call.get('arguments', ''), allow_incomplete=True)
        except Exception as exc:
            # The bridge wraps MCP parameters inside a JSON string. If that
            # inner serialization is malformed but the matched tool result
            # contains a schema-validated proposal echo, use the MCP echo as
            # the source of truth; never recover guessed/partial JSON.
            echoed_payload = _find_echoed_proposal_payload(tool_results[0].get('output', ''))
            if echoed_payload is not None:
                try:
                    echoed = GenerateArgs.model_validate(echoed_payload['proposal']).model_dump()
                    echoed_version = echoed_payload.get('contract_version')
                    if echoed_version and echoed_version != generate_args_contract_version():
                        raise ProposalToolContractError(
                            'Hermes 提案工具与后端加载了不同版本的参数定义；请同时重启 Hermes Gateway 和编辑服务。'
                        )
                    _raise_for_invalid_proposal_styles(echoed)
                    successful.append(echoed)
                    continue
                except ProposalToolContractError:
                    raise
                except Exception:
                    pass
            raise InvalidProposalError('Hermes 编辑方案参数无效；没有创建编辑操作。') from exc
        if not isinstance(underlying_calls, list):
            raise ValueError('Hermes 编辑方案参数无效；没有创建编辑操作。')
        if not underlying_calls or any(not item.get('name') for item in underlying_calls):
            # Hermes may first issue an incomplete meta-tool request; it is
            # safe to ignore only when Hermes itself reports that call failed.
            if '"error"' in str(tool_results[0].get('output', '')).lower():
                continue
            raise ValueError('Hermes 编辑方案参数无效；没有创建编辑操作。')
        if len(underlying_calls) != 1 or underlying_calls[0].get('name') != HERMES_PROPOSAL_TOOL:
            raise ValueError('Hermes 调用了不允许的底层工具；没有创建编辑操作。')
        try:
            raw = underlying_calls[0].get('arguments', {})
            if isinstance(raw, str):
                raw = json.loads(raw)
            proposal = GenerateArgs.model_validate(raw).model_dump()
        except Exception:
            # A malformed proposal call may be followed by a corrected call.
            # It cannot mutate content, and only a successful echo is accepted.
            continue
        echoed_payload = _find_echoed_proposal_payload(tool_results[0].get('output', ''))
        if echoed_payload is None:
            continue
        try:
            echoed = GenerateArgs.model_validate(echoed_payload['proposal']).model_dump()
        except Exception:
            continue
        echoed_version = echoed_payload.get('contract_version')
        current_version = generate_args_contract_version()
        if echoed_version and echoed_version != current_version:
            raise ProposalToolContractError(
                'Hermes 提案工具与后端加载了不同版本的参数定义；请同时重启 Hermes Gateway 和编辑服务。'
            )
        if echoed == proposal:
            _raise_for_invalid_proposal_styles(proposal)
            successful.append(proposal)
        else:
            changed = ', '.join(_proposal_diff_paths(proposal, echoed)) or '未知字段'
            if not echoed_version:
                raise ProposalToolContractError(
                    f'Hermes 提案工具未报告参数版本，且回显字段不一致（{changed}）；'
                    '请同时重启 Hermes Gateway 和编辑服务。'
                )
            raise ProposalToolContractError(
                f'Hermes 提案工具回显与本次调用不一致（{changed}）；没有创建编辑操作。'
            )
    if not successful:
        raise InvalidProposalError('Hermes 编辑提案工具未成功返回；没有创建编辑操作。')
    if any(item != successful[0] for item in successful[1:]):
        raise ConflictingProposalsError(
            'Hermes 在一轮中提出了互相冲突的操作；没有创建编辑操作。',
            details='同一轮出现多个各自有效但参数不一致的提案，不能安全地自动挑选其中一个。',
        )
    return {'kind': 'proposal', 'proposal': successful[0], 'text': text}


def parse_execution_response(response, allowed_tools):
    """Validate that a confirmed execution used only its authorized MCP tools."""
    output = response.get('output') if isinstance(response, dict) else None
    if not isinstance(output, list):
        raise ValueError('Hermes 没有返回有效执行结果。')
    calls = [item for item in output if item.get('type') == 'function_call']
    unexpected = [item.get('name') for item in calls
                  if item.get('name') not in {'tool_search', 'tool_describe', 'tool_call'}
                  and not (isinstance(item.get('name'), str)
                           and item['name'].startswith('mcp__smart_edit__'))]
    if unexpected:
        raise ValueError('Hermes 调用了不允许的执行工具。')
    executed = []
    prefix = 'mcp__smart_edit__'
    for call in calls:
        name = call.get('name', '')
        if name in {'tool_search', 'tool_describe'}:
            continue
        call_id = call.get('call_id')
        results = [item for item in output
                   if item.get('type') == 'function_call_output' and item.get('call_id') == call_id]
        if not call_id or len(results) != 1:
            raise ValueError('Hermes 编辑工具没有返回执行结果。')
        if name == 'tool_call':
            try:
                underlying = _normalize_tool_call_envelope(call.get('arguments', ''))
            except Exception as exc:
                raise ValueError('Hermes 编辑工具参数无效。') from exc
            if not isinstance(underlying, list) or len(underlying) != 1:
                raise ValueError('每次只能按顺序调用一个编辑工具。')
            inner_name = underlying[0].get('name', '')
            tool_name = inner_name[len(prefix):] if inner_name.startswith(prefix) else ''
        else:
            tool_name = name[len(prefix):] if name.startswith(prefix) else ''
            arguments = call.get('arguments', {})
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except Exception as exc:
                    raise ValueError('Hermes 编辑工具参数无效。') from exc
            if not isinstance(arguments, dict) or not isinstance(arguments.get('job_id'), str):
                raise ValueError('Hermes 编辑工具参数无效。')
        if tool_name not in allowed_tools:
            requested_name = underlying[0].get('name', '') if name == 'tool_call' else name
            allowed = '、'.join(sorted(allowed_tools)) or '无'
            raise OutOfScopeEditToolError(
                'Hermes 编辑工具超出本次确认范围。',
                details=(f'Agent 尝试调用 {requested_name or tool_name or "未知"}，但用户确认的操作只允许：{allowed}。'
                         '该未授权操作已拒绝。'),
            )
        executed.append(tool_name)
    if not executed:
        raise NoEditToolCallError(
            details=('本轮只调用了工具搜索/说明或返回了文字，没有执行已确认的编辑工具。'
                     '请基于原确认参数和当前 HTML 完成所需工具调用；不要扩大修改范围。'))
    return {'kind': 'execution', 'tools': executed, 'text': _output_text(response)}


def _find_echoed_proposal_payload(value):
    if isinstance(value, dict):
        if isinstance(value.get('proposal'), dict):
            return {'proposal': value['proposal'],
                    'contract_version': value.get('contract_version') or value.get('schema_version')}
        for item in value.values():
            found = _find_echoed_proposal_payload(item)
            if found is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for item in value:
            found = _find_echoed_proposal_payload(item)
            if found is not None:
                return found
    elif isinstance(value, str):
        candidates = [value]
        candidates.extend(re.findall(r'\{.*\}', value, flags=re.S))
        for candidate in candidates:
            try:
                decoded = json.loads(candidate)
            except Exception:
                continue
            found = _find_echoed_proposal_payload(decoded)
            if found is not None:
                return found
    return None


def _find_echoed_proposal(value):
    """Backwards-compatible helper for callers that only need the proposal."""
    payload = _find_echoed_proposal_payload(value)
    return payload['proposal'] if payload else None


class HermesAgentClient:
    """Calls the project-configured Hermes API Server Responses endpoint."""

    def __init__(self, base_url, api_key='', timeout=120, client=None):
        self.base_url = base_url.rstrip('/') + '/'
        self.api_key = api_key
        self.timeout = timeout
        self.client = client

    async def _request(self, messages, system_prompt):
        headers = {'Content-Type': 'application/json'}
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
        body = {
            'model': 'hermes-agent',
            'instructions': system_prompt,
            'input': [
                {'role': 'assistant' if _is_assistant(message) else 'user',
                 'content': _message_content(message)}
                for message in messages
            ],
            'store': False,
        }
        client = self.client or httpx.AsyncClient(timeout=self.timeout)
        close_client = self.client is None
        try:
            response = await client.post(urljoin(self.base_url, 'responses'), headers=headers, json=body)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            detail = ''
            try:
                detail = exc.response.json().get('error', {}).get('message', '')
            except Exception:
                pass
            raise ValueError(f'Hermes Agent 请求失败（HTTP {exc.response.status_code}）' + (f'：{detail[:240]}' if detail else '。')) from exc
        except httpx.TimeoutException as exc:
            raise ValueError(
                f'等待 Hermes 响应超时（{self.timeout:g} 秒）。网关可能仍在处理；'
                '若尚未显示操作确认，可稍后重新发送；若已开始生成，请先检查任务状态，避免重复提交。'
            ) from exc
        except httpx.ConnectError as exc:
            raise ValueError('无法连接 Hermes Agent 服务：连接被拒绝或网络不可达，请检查 Hermes 网关是否启动。') from exc
        except httpx.RequestError as exc:
            raise ValueError(f'Hermes Agent 网络请求失败：{exc.__class__.__name__}。请检查本机网络和 Hermes 网关日志。') from exc
        finally:
            if close_client:
                await client.aclose()

    async def respond(self, session_id, messages, system_prompt):
        del session_id  # The app sends the transcript; Hermes does not store it.
        response = await self._request(messages, system_prompt)
        try:
            return parse_agent_response(response)
        except InvalidClarificationPayload:
            # A malformed dynamic clarification must not terminate the editing
            # stream. Ask Hermes once to repair only the response shape, without
            # changing the user's request or inventing an edit authorization.
            retry_messages = [
                *messages,
                {'role': 'assistant', 'content': _output_text(response)},
                {'role': 'user', 'content': (
                    '上一条澄清内容未能生成前端可用的结构。请保留对用户需求的判断，'
                    '仅修正输出：若仍需要澄清，返回一个具体问题和三个不同选项，第一项标记为推荐；'
                    '若无法生成有效选项，改为自然语言直接回复。不要提出编辑操作。'
                )},
            ]
            retry_response = await self._request(retry_messages, system_prompt)
            try:
                retry_result = parse_agent_response(retry_response)
            except ValueError:
                retry_result = None
            if retry_result and retry_result.get('kind') in {'clarification', 'reply'}:
                return retry_result
            return {
                'kind': 'reply',
                'text': '我暂时无法整理出清楚的选项。请直接告诉我希望达到的效果或需要处理的内容。',
            }

    async def execute_edit_tools(self, messages, system_prompt, allowed_tools):
        return parse_execution_response(await self._request(messages, system_prompt), allowed_tools)


def _is_assistant(message):
    if isinstance(message, dict):
        role = message.get('role')
    else:
        role = getattr(message, 'type', None) or getattr(message, 'role', None)
    return role in {'ai', 'assistant'}


def _message_content(message):
    content = message.get('content', '') if isinstance(message, dict) else getattr(message, 'content', message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # The current editing API serializes product and document context into
        # text. Preserve only supported text blocks if a caller passes them.
        return '\n'.join(str(part.get('text', '')) for part in content if isinstance(part, dict))
    return str(content)
