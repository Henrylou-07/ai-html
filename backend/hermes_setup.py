"""Configure an isolated Hermes profile for the local smart-edit Demo."""

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

from .config import ROOT, Settings


def configure_hermes_profile(home, settings, project_root=ROOT):
    """Write the Qwen route and the single proposal-only MCP toolset."""
    home = Path(home).expanduser().resolve()
    project_root = Path(project_root).resolve()
    if not settings.api_key:
        raise ValueError('项目 .env 尚未配置 CPA_API_KEY（或兼容的 DASHSCOPE_API_KEY）。')
    if not settings.hermes_api_key:
        raise ValueError('项目 .env 尚未配置 HERMES_API_KEY；请先设置本地 API Server Bearer Key。')

    config_path = home / 'config.yaml'
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if config_path.exists():
        config = yaml.safe_load(config_path.read_text(encoding='utf-8')) or {}
    else:
        config = {}
    model = dict(config.get('model') or {})
    model.update({
        'default': settings.model,
        'provider': 'custom',
        'base_url': settings.base_url,
        'api_key': '${DASHSCOPE_API_KEY}',
        'extra_body': {'enable_thinking': False},
    })
    config['model'] = model
    agent = dict(config.get('agent') or {})
    agent['max_turns'] = 12
    agent['disabled_toolsets'] = ['web', 'browser', 'terminal', 'file', 'code_execution',
                                  'vision', 'video', 'image_gen', 'video_gen', 'x_search',
                                  'tts', 'stt', 'skills', 'todo', 'kanban', 'memory',
                                  'session_search', 'connections', 'clarify', 'delegation',
                                  'cronjob', 'discord', 'discord_admin', 'computer_use', 'a2a']
    config['agent'] = agent
    # This profile exposes only the four smart-edit MCP tools. Keep them as
    # native function calls instead of wrapping them in tool_call(calls="..."):
    # the extra JSON-in-JSON layer is brittle for long HTML editing proposals.
    tools = dict(config.get('tools') or {})
    tool_search = dict(tools.get('tool_search') or {})
    tool_search.update({'enabled': 'off', 'defer': []})
    tools['tool_search'] = tool_search
    config['tools'] = tools
    platform_toolsets = dict(config.get('platform_toolsets') or {})
    platform_toolsets['api_server'] = ['smart_edit']
    config['platform_toolsets'] = platform_toolsets
    mcp_servers = dict(config.get('mcp_servers') or {})
    project_python = project_root / '.venv' / 'Scripts' / 'python.exe'
    if os.name != 'nt':
        project_python = project_root / '.venv' / 'bin' / 'python'
    if not project_python.exists():
        raise ValueError(f'找不到项目 Python 环境：{project_python}')
    bootstrap = (f"import sys;sys.path.insert(0,{str(project_root)!r});"
                 'from backend.hermes_proposal_mcp import main;main()')
    mcp_servers['smart_edit'] = {
        'command': str(project_python),
        'args': ['-c', bootstrap],
        'env': {'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8',
                'DEMO_INTERNAL_TOOL_URL': os.getenv(
                    'DEMO_INTERNAL_TOOL_URL',
                    'http://127.0.0.1:18762/internal/hermes-edit-tool'),
                'DEMO_INTERNAL_TOOL_KEY': settings.hermes_api_key,
                'DEMO_INTERNAL_TOOL_TIMEOUT': os.getenv('DEMO_INTERNAL_TOOL_TIMEOUT', '540')},
        'enabled': True,
    }
    config['mcp_servers'] = mcp_servers
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding='utf-8')

    profile_env = home / '.env'
    old_lines = profile_env.read_text(encoding='utf-8').splitlines() if profile_env.exists() else []
    managed = {'API_SERVER_ENABLED': 'true', 'API_SERVER_HOST': '127.0.0.1',
               'API_SERVER_KEY': settings.hermes_api_key}
    output, seen = [], set()
    for line in old_lines:
        key = line.split('=', 1)[0].strip() if '=' in line else ''
        if key in managed:
            if key not in seen:
                output.append(f'{key}={managed[key]}')
                seen.add(key)
        else:
            output.append(line)
    output.extend(f'{key}={value}' for key, value in managed.items() if key not in seen)
    profile_env.write_text('\n'.join(output).rstrip() + '\n', encoding='utf-8')
    return config_path


def main():
    load_dotenv(ROOT / '.env')
    home = os.getenv('HERMES_HOME', '').strip()
    if not home:
        raise SystemExit('请在项目 .env 设置 HERMES_HOME，指向专供此 Demo 使用的 Hermes profile 目录。')
    path = configure_hermes_profile(home, Settings())
    print(f'Hermes Demo profile configured: {path}')


if __name__ == '__main__':
    main()
