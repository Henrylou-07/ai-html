"""Load a task prompt with the shared capability boundary."""
from pathlib import Path

PROMPTS = Path(__file__).parent / 'prompts'


def load_prompt(role):
    if role not in {'agent', 'html', 'relayout', 'description', 'local'}:
        raise ValueError('Unknown prompt role')
    task_role = 'html' if role == 'relayout' else role
    # The Agent only replies, clarifies, or proposes a confirmed operation.
    # HTML output instructions belong to the execution prompts, not its
    # conversation/tool-selection prompt.
    if task_role == 'agent':
        return (PROMPTS / 'agent.md').read_text(encoding='utf-8')
    rules = (PROMPTS / 'rules.md').read_text(encoding='utf-8')
    parts = [rules]
    if task_role in {'html', 'description'}:
        parts.append((PROMPTS / 'design.md').read_text(encoding='utf-8'))
    parts.append((PROMPTS / f'{task_role}.md').read_text(encoding='utf-8'))
    return '\n\n'.join(parts)
