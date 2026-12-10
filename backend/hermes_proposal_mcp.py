"""MCP server for edit proposals and the three confirmed edit tools."""

import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .agent_contract import GenerateArgs, generate_args_contract_version
from .hermes_edit_runtime import EDIT_TOOL_NAMES


TOOL_NAME = 'propose_edit'
TOOL_DESCRIPTION = (
    '提出一项待用户确认的 HTML 编辑操作。此工具只返回结构化操作提案，不会读取、写入或修改任何文件或 HTML。'
)
EDIT_TOOL_DESCRIPTIONS = {
    'generate': '根据已确认需求和产品资料新建、补充或扩写富文本；在已有内容上只改指定范围。',
    'modify': '根据已确认需求修改指定文案、图片、样式或局部结构，未指定内容保持不变。',
    'reformat': '根据已确认需求调整整页或指定区域的图文结构、布局和视觉样式，默认保留内容。',
}
EDIT_TOOL_TIMEOUT = float(os.getenv('DEMO_INTERNAL_TOOL_TIMEOUT', '540'))


def _edit_tool_schema():
    return {
        'type': 'object',
        'properties': {
            'job_id': {'type': 'string', 'description': '确认后创建的任务编号'},
            'current_html': {'type': 'string', 'description': '可选。仅用于校验；省略时由后端读取此任务的最新 HTML'},
        },
        'required': ['job_id'],
        'additionalProperties': False,
    }


def execute_edit_tool(tool_name, arguments):
    """Forward a confirmed edit tool call to the local FastAPI job runtime."""
    if tool_name not in EDIT_TOOL_NAMES:
        raise ValueError('Unknown editing tool.')
    url = os.getenv('DEMO_INTERNAL_TOOL_URL', 'http://127.0.0.1:18762/internal/hermes-edit-tool')
    key = os.getenv('DEMO_INTERNAL_TOOL_KEY', '')
    payload = {'tool': tool_name, **arguments}
    request = Request(url, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                      headers={'Content-Type': 'application/json',
                               'X-Hermes-Tool-Key': key}, method='POST')
    try:
        with urlopen(request, timeout=EDIT_TOOL_TIMEOUT) as response:
            result = json.loads(response.read().decode('utf-8'))
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        return {'status': 'error', 'html': arguments.get('current_html', ''),
                'error': f'编辑工具执行失败：{type(exc).__name__}。'
                          if not isinstance(exc, TimeoutError) else
                          f'编辑工具执行超过 {EDIT_TOOL_TIMEOUT:g} 秒仍未返回；请先检查任务状态再重试。'}
    if not isinstance(result, dict) or result.get('status') not in {'success', 'error'}:
        return {'status': 'error', 'html': arguments.get('current_html', ''),
                'error': '编辑工具返回格式无效。'}
    return {'status': result['status'], 'html': result.get('html', arguments.get('current_html', '')),
            'error': result.get('error', ''), 'trace': result.get('trace', [])}


def handle_request(request):
    method = request.get('method')
    request_id = request.get('id')
    if method == 'notifications/initialized':
        return None
    if method == 'initialize':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {
            'protocolVersion': '2024-11-05',
            'capabilities': {'tools': {}},
            'serverInfo': {'name': 'ueeshop-smart-edit-tools',
                           'version': f'1.0.0+{generate_args_contract_version()}'},
        }}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {}}
    if method == 'tools/list':
        contract_version = generate_args_contract_version()
        tools = [{'name': TOOL_NAME,
                  'description': f'{TOOL_DESCRIPTION} 参数协议版本：{contract_version}。',
                  'inputSchema': GenerateArgs.model_json_schema()}]
        tools.extend({'name': name, 'description': description,
                      'inputSchema': _edit_tool_schema()}
                     for name, description in EDIT_TOOL_DESCRIPTIONS.items())
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {'tools': tools}}
    if method == 'tools/call':
        params = request.get('params', {})
        name = params.get('name')
        if name in EDIT_TOOL_NAMES:
            arguments = params.get('arguments', {})
            if not isinstance(arguments, dict):
                arguments = {}
            result = execute_edit_tool(name, arguments)
            return {'jsonrpc': '2.0', 'id': request_id, 'result': {
                'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
                'structuredContent': result,
            }}
        if name != TOOL_NAME:
            return {'jsonrpc': '2.0', 'id': request_id,
                    'error': {'code': -32602, 'message': 'Unknown smart_edit tool.'}}
        try:
            proposal = GenerateArgs.model_validate(params.get('arguments', {})).model_dump()
        except Exception as exc:
            return {'jsonrpc': '2.0', 'id': request_id,
                    'result': {'isError': True, 'content': [{'type': 'text', 'text': f'Invalid proposal: {exc}'}]}}
        echo = {'proposal': proposal, 'contract_version': generate_args_contract_version()}
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {
            'content': [{'type': 'text', 'text': json.dumps(echo, ensure_ascii=False)}],
            'structuredContent': echo,
        }}
    if request_id is None:
        return None
    return {'jsonrpc': '2.0', 'id': request_id,
            'error': {'code': -32601, 'message': f'Method not found: {method}'}}


def main():
    for line in sys.stdin:
        try:
            request = json.loads(line)
            response = handle_request(request)
        except Exception as exc:
            response = {'jsonrpc': '2.0', 'id': None,
                        'error': {'code': -32603, 'message': str(exc)}}
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + '\n')
            sys.stdout.flush()


if __name__ == '__main__':
    main()
