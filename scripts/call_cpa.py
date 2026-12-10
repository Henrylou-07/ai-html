"""Send a small OpenAI-compatible chat request using the project's CPA config."""

import argparse
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import ROOT, Settings


def main():
    load_dotenv(ROOT / '.env', override=True)
    settings = Settings()
    if not settings.api_key:
        raise SystemExit('CPA_API_KEY is missing; add it to the project .env file.')

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--message', default='Reply with exactly: CPA_OK')
    parser.add_argument('--model', help='Override CPA_MODEL for this request')
    args = parser.parse_args()

    client = OpenAI(api_key=settings.api_key, base_url=settings.base_url,
                    timeout=settings.timeout, max_retries=0)
    started = time.perf_counter()
    try:
        response = client.chat.completions.create(
            model=args.model or settings.model,
            messages=[{'role': 'user', 'content': args.message}],
            temperature=0,
            max_tokens=64,
        )
    except Exception as exc:
        # Do not print request headers or environment values that may contain secrets.
        raise SystemExit(f'CPA request failed: {exc.__class__.__name__}: {exc}') from None

    elapsed = time.perf_counter() - started
    print(f'model: {response.model or args.model or settings.model}')
    print(f'elapsed: {elapsed:.2f}s')
    print(f'reply: {response.choices[0].message.content or ""}')
    if response.usage:
        print(f'tokens: prompt={response.usage.prompt_tokens}, '
              f'completion={response.usage.completion_tokens}, total={response.usage.total_tokens}')


if __name__ == '__main__':
    main()
