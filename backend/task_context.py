"""Canonical user-authored context for one confirmed editing task."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from uuid import uuid4


def new_task_context(original_request: str, source_html: str = '', source_version: int | None = None) -> dict:
    return {
        'schema_version': 1,
        'task_id': str(uuid4()),
        'original_request': str(original_request or '').strip(),
        'clarifications': [],
        'clarification_count': 0,
        'revisions': [],
        'proposal': None,
        'confirmed_operation': None,
        'source_digest': sha256(str(source_html or '').encode('utf-8')).hexdigest(),
        'source_version': source_version,
    }


def record_clarification(context: dict | None, clarification: dict, answer: str) -> dict:
    result = deepcopy(context or new_task_context(''))
    pending = result.get('pending_clarification') or {}
    result['clarification_count'] = clarification_count(result)
    clarification = clarification if isinstance(clarification, dict) else {}
    question = str(clarification.get('question') or pending.get('question') or '').strip()
    options = clarification.get('options') or pending.get('options') or []
    result.setdefault('clarifications', []).append({
        'question': question,
        'options': [
            {'label': str(item.get('label') or '').strip(),
             'recommended': bool(item.get('recommended'))}
            for item in options if isinstance(item, dict)
        ],
        'answer': str(answer or '').strip(),
    })
    result.pop('pending_clarification', None)
    return result


def clarification_count(context: dict | None) -> int:
    """Return clarifications already shown for this editing request, including legacy context."""
    if not isinstance(context, dict):
        return 0
    try:
        stored = max(0, int(context.get('clarification_count', 0) or 0))
    except (TypeError, ValueError):
        stored = 0
    answered = len(context.get('clarifications') or [])
    pending = 1 if context.get('pending_clarification') else 0
    return max(stored, answered, pending)


def record_pending_question(context: dict | None, clarification: dict, *, increment: bool = True) -> dict:
    result = deepcopy(context or new_task_context(''))
    count = clarification_count(result)
    result['clarification_count'] = count + (1 if increment else 0)
    result['pending_clarification'] = {
        'question': str(clarification.get('question') or '').strip(),
        'options': [
            {'label': str(item.get('label') or '').strip(),
             'recommended': bool(item.get('recommended'))}
            for item in clarification.get('options', []) if isinstance(item, dict)
        ],
    }
    return result


def record_proposal(context: dict | None, operation: dict) -> dict:
    result = deepcopy(context or new_task_context(''))
    result.pop('pending_clarification', None)
    result['proposal'] = deepcopy(operation)
    return result


def record_revision(context: dict | None, user_text: str, previous_proposal: dict | None = None) -> dict:
    result = deepcopy(context or new_task_context(''))
    result.setdefault('revisions', []).append({
        'request': str(user_text or '').strip(),
        'previous_proposal': deepcopy(previous_proposal or result.get('proposal')),
    })
    result['proposal'] = None
    result.pop('pending_clarification', None)
    return result


def record_confirmation(context: dict | None, operation: dict) -> dict:
    result = record_proposal(context, operation)
    result['confirmed_operation'] = deepcopy(operation)
    return result


def render_task_context(context: dict | None) -> str:
    """Serialize context without dropping the initial goal, answers or revisions."""
    if not isinstance(context, dict):
        return ''
    return '\n'.join(part for part in (
        f"原始用户目标：{context.get('original_request', '')}" if context.get('original_request') else '',
        f"已回答的澄清：{context.get('clarifications', [])}" if context.get('clarifications') else '',
        f"用户对方案的后续修订：{context.get('revisions', [])}" if context.get('revisions') else '',
        f"当前方案：{context.get('proposal')}" if context.get('proposal') else '',
        f"已确认方案：{context.get('confirmed_operation')}" if context.get('confirmed_operation') else '',
    )).strip()


def user_task_instructions(context: dict | None) -> str:
    """Return only user-authored goals and answers for authorization checks."""
    if not isinstance(context, dict):
        return ''
    parts = []
    original = str(context.get('original_request') or '').strip()
    if original:
        parts.append('原始用户目标：' + original)
    for item in context.get('clarifications') or []:
        if not isinstance(item, dict):
            continue
        question = str(item.get('question') or '').strip()
        answer = str(item.get('answer') or '').strip()
        if answer:
            parts.append((f'澄清问题：{question}\n' if question else '') + '用户回答：' + answer)
    for item in context.get('revisions') or []:
        if isinstance(item, dict) and str(item.get('request') or '').strip():
            parts.append('用户后续补充：' + str(item['request']).strip())
    return '\n'.join(parts)


def layout_resolution_request(user_request: str = '', *context_parts: str) -> str:
    """Combine every user-facing instruction used to resolve a local layout scope."""
    unique = []
    for value in (user_request, *context_parts):
        text = str(value or '').strip()
        if text and text not in unique:
            unique.append(text)
    return '\n'.join(unique)
