"""Start the isolated Hermes API Server used by this Demo."""

import hashlib
import os
import shutil
import subprocess
import time
from pathlib import Path

from dotenv import load_dotenv

from .config import ROOT, Settings
from .hermes_setup import configure_hermes_profile


def _gateway_contract_fingerprint():
    digest = hashlib.sha256()
    for relative in ('backend/agent_contract.py', 'backend/hermes_proposal_mcp.py',
                     'backend/hermes_setup.py'):
        path = ROOT / relative
        digest.update(relative.encode('utf-8'))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _stop_gateway_tree(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        # The API Gateway starts an MCP stdio child. Stop only this gateway's
        # process tree so the old MCP worker cannot survive a schema reload.
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       capture_output=True, check=False)
    else:
        process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main():
    load_dotenv(ROOT / '.env')
    settings = Settings()
    home = os.getenv('HERMES_HOME', '').strip()
    if not home:
        raise SystemExit('请在项目 .env 设置 HERMES_HOME。')
    command = os.getenv('HERMES_COMMAND', '').strip() or shutil.which('hermes') or ''
    if not command:
        raise SystemExit('找不到 Hermes CLI；请设置 HERMES_COMMAND 或将 Hermes 添加到 PATH。')
    env = os.environ.copy()
    env['HERMES_HOME'] = str(Path(home).expanduser().resolve())
    env['API_SERVER_ENABLED'] = 'true'
    env['API_SERVER_HOST'] = '127.0.0.1'
    env['API_SERVER_KEY'] = settings.hermes_api_key
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    env['DASHSCOPE_API_KEY'] = settings.api_key
    # The Demo uses a named DashScope endpoint. Do not let unrelated OpenAI
    # environment values silently override Hermes provider resolution.
    env.pop('OPENAI_API_KEY', None)
    env.pop('OPENAI_BASE_URL', None)
    source = os.getenv('HERMES_SOURCE', '').strip()
    if source:
        env['PYTHONPATH'] = str(Path(source).expanduser().resolve()) + os.pathsep + env.get('PYTHONPATH', '')
    while True:
        configure_hermes_profile(home, settings)
        launched_contract = _gateway_contract_fingerprint()
        gateway = subprocess.Popen([command, 'gateway'], cwd=ROOT, env=env)
        restart_for_contract_change = False
        try:
            while gateway.poll() is None:
                time.sleep(1)
                if _gateway_contract_fingerprint() != launched_contract:
                    restart_for_contract_change = True
                    _stop_gateway_tree(gateway)
                    break
        except KeyboardInterrupt:
            _stop_gateway_tree(gateway)
            raise SystemExit(130)
        if restart_for_contract_change:
            continue
        raise SystemExit(gateway.returncode or 0)


if __name__ == '__main__':
    main()
