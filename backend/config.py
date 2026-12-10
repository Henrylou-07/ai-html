import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')


@dataclass
class Settings:
    # Prefer provider-neutral CPA settings when present; keep the old
    # DashScope/Qwen names as a backwards-compatible fallback.
    api_key: str = os.getenv('CPA_API_KEY') or os.getenv('DASHSCOPE_API_KEY', '')
    base_url: str = os.getenv('CPA_BASE_URL') or os.getenv(
        'QWEN_BASE_URL', 'https://dashscope.aliyuncs.com/compatible-mode/v1')
    model: str = os.getenv('CPA_MODEL') or os.getenv('QWEN_MODEL', 'qwen3.8-max')
    vision_model: str = os.getenv('QWEN_VISION_MODEL', 'qwen3-vl-plus')
    timeout: float = float(os.getenv('QWEN_TIMEOUT', '120'))
    agent_runtime: str = os.getenv('AGENT_RUNTIME', 'hermes').strip().lower()
    hermes_api_url: str = os.getenv('HERMES_API_URL', 'http://127.0.0.1:8642/v1')
    hermes_api_key: str = os.getenv('HERMES_API_KEY', '')
    # Hermes may orchestrate several model/tool calls in one Responses request;
    # its end-to-end latency is independent from a single Qwen API call.
    hermes_timeout: float = float(os.getenv('HERMES_TIMEOUT', '600'))


def make_model(settings, model_name=None, max_tokens=12000, streaming=True):
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=model_name or settings.model,
        temperature=0.1,
        timeout=settings.timeout,
        # Retry transient DashScope connection resets instead of failing the
        # whole Agent turn on the first dropped request.
        max_retries=2,
        max_tokens=max_tokens,
        extra_body={'enable_thinking': False},
        streaming=streaming,
    )
