"""Load a task prompt with the shared capability boundary."""
from pathlib import Path

PROMPTS = Path(__file__).parent / 'prompts'


def load_prompt(role):
    if role not in {'agent', 'html', 'relayout', 'design', 'description', 'local'}:
        raise ValueError('Unknown prompt role')
    rules = (PROMPTS / 'rules.md').read_text(encoding='utf-8')
    if role == 'relayout':
        html = (PROMPTS / 'html.md').read_text(encoding='utf-8')
        return '\n\n'.join((rules, html))
    return rules + '\n\n' + (PROMPTS / f'{role}.md').read_text(encoding='utf-8')
