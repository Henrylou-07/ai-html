"""Deterministic inline style changes and scoped fragment replacement."""
import asyncio
import json
import logging
import shutil
from pathlib import Path

from bs4 import BeautifulSoup, Comment, NavigableString

from .validation import parse, safety_errors, validate_document, validate_scope, validate_style_rules, apply_style_rules_to_doc

logger = logging.getLogger(__name__)


def style_maps_agree(left, right):
    from tinycss2.color3 import parse_color
    from .validation import css_value
    if not isinstance(left, dict) or not isinstance(right, dict) or set(left) != set(right):
        return False
    for key, value in left.items():
        other = right[key]
        if not isinstance(key, str) or not isinstance(value, str) or not isinstance(other, str):
            return False
        first, second = css_value(value), css_value(other)
        if first == second:
            continue
        if key in {'color', 'background-color'}:
            a, b = parse_color(first), parse_color(second)
            if a is not None and a == b:
                continue
        if key == 'font-weight' and {first, second} in ({'bold', '700'}, {'normal', '400'}):
            continue
        return False
    return True


def apply_styles(source, selector, changes):
    return apply_style_rules(source, [{'selector': selector, 'style_changes': changes}])


def apply_style_rules(source, rules):
    validate_style_rules(source, rules)
    candidate = str(apply_style_rules_to_doc(parse(source), rules))
    first = rules[0]
    multi = len(rules) > 1
    selector = '' if multi else first['selector']
    changes = {} if multi else first['style_changes']
    style_rules = rules if multi else None
    report = validate_document(source, candidate, 'modify', selector, [], changes, style_rules)
    if not report['valid']:
        raise ValueError('样式修改未通过校验：' + '；'.join(report['errors']))
    return candidate


async def check_rendered_styles(candidate, selector, changes, width, style_rules=None):
    node = shutil.which('node')
    if not node:
        logger.warning('Rendered style check skipped because Node.js is unavailable.')
        return
    try:
        process = await asyncio.create_subprocess_exec(node, str(Path(__file__).with_name('style_measure.mjs')),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as exc:
        logger.warning('Rendered style check could not start; relying on deterministic CSS validation: %s',
                       type(exc).__name__)
        return
    try:
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(json.dumps({'html': candidate, 'selector': selector,
                'changes': changes, 'style_rules': style_rules or [], 'width': width}, ensure_ascii=False).encode()), timeout=30)
        except (asyncio.TimeoutError, OSError) as exc:
            logger.warning('Rendered style check unavailable; relying on deterministic CSS validation: %s',
                           type(exc).__name__)
            return
        if process.returncode:
            logger.warning('Rendered style check exited unsuccessfully; relying on deterministic CSS validation.')
            return
        try:
            report = json.loads(stdout)
        except (TypeError, ValueError):
            logger.warning('Rendered style check returned invalid data; relying on deterministic CSS validation.')
            return
        if not report['valid']:
            raise ValueError('样式无法正确显示：' + '；'.join(report['errors']))
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def local_payload(source, args, repair):
    doc = parse(source)
    selector = args.get('target_selector', '')
    if args['task_type'] == 'modify':
        if args.get('style_rules'):
            validate_style_rules(source, args['style_rules'])
        else:
            validate_scope(source, 'modify', selector, args.get('style_changes'))
    try:
        targets = doc.select(selector)
    except Exception as exc:
        raise ValueError('目标范围无效，请重新说明修改位置。') from exc
    if not targets or any(parent in targets for target in targets for parent in target.parents):
        raise ValueError('目标范围不存在或相互重叠。')
    if args['task_type'] == 'describe' and len(targets) != 1:
        raise ValueError('扩写目标必须唯一。')
    result = []
    for index, target in enumerate(targets):
        parent = target.parent
        siblings = [s.get_text(' ', strip=True)[:300] for s in parent.find_all(recursive=False) if s is not target][:4] if parent else []
        result.append({'index': index, 'html': str(target), 'parent_tag': parent.name if parent else '',
                       'parent_style': (parent.get('style', '') if parent else '')[:1000], 'neighbor_text': siblings})
    layout_only_modify = (
        args['task_type'] == 'modify'
        and any(args.get(key) for key in ('scoped_layout_after', '_local_range_relayout',
                                           '_scoped_layout_stage'))
        and not args.get('text_edits')
        and not args.get('content_requirements')
        and not args.get('table_content_editable')
        and not args.get('table_template_only')
    )
    locked_copy = {}
    locked_source = ''
    if layout_only_modify:
        # Local layout edits need the same machine-enforced copy protection as
        # full-page relayout. Lock only the selected target nodes, so the model
        # can rearrange their layout without rewriting visible text.
        marker = 'data-uee-internal-layout-copy-target'
        while marker in source:
            marker += '-x'
        fragments = ''.join(
            f'<div {marker}="{index}">{str(target)}</div>'
            for index, target in enumerate(targets)
        )
        from .content_lock import lock_text
        locked_source, locked_copy = lock_text(
            '<!doctype html><html><body>' + fragments + '</body></html>'
        )
        locked_doc = parse(locked_source)
        locked_targets = locked_doc.select(f'[{marker}]')
        if len(locked_targets) != len(result):
            raise ValueError('无法保护局部排版范围中的现有文案。')
        for item, holder in zip(result, locked_targets):
            item['html'] = ''.join(str(child) for child in holder.contents)
    safe_task = dict(args)
    payload = {'task': safe_task, 'targets': result, 'viewport_width': repair.get('viewport_width', 640),
               'previous_errors': repair.get('previous_errors', []),
               'task_context': args.get('task_context') or {}}
    if locked_copy:
        # These fields are consumed by the executor and removed before the
        # payload is sent to the model.
        payload['_locked_copy'] = locked_copy
        payload['_locked_source'] = locked_source
    if args.get('reference_images'):
        payload['reference_images'] = [
            {'name': image.get('name', ''),
             'visual_notes': image.get('visual_notes', ''),
             'visual_analysis_status': image.get('visual_analysis_status', 'unknown')}
            for image in args.get('reference_images', []) if isinstance(image, dict)
        ]
    if args['task_type'] == 'describe':
        # Expansions often rely on facts elsewhere in the current page (for
        # example, a quote CTA referring to parameters listed in the FAQ).
        # Supply visible copy as evidence while keeping the model's output
        # restricted to the selected fragment.
        payload['document_context'] = ' '.join(doc.body.stripped_strings)[:12_000]
    return payload


def merge_fragments(source, args, content, expected_count):
    response = BeautifulSoup(content, 'html.parser')
    wrappers = response.find_all('div', attrs={'data-uee-edit-fragments': 'true'})
    roots = [node for node in response.contents
             if isinstance(node, (BeautifulSoup,)) or
             (getattr(node, 'name', None) is not None) or
             (isinstance(node, NavigableString) and str(node).strip())]
    if len(wrappers) != 1 or roots != [wrappers[0]]:
        raise ValueError('局部编辑必须返回一个包含确认目标的 HTML 片段容器，不能返回整篇文档。')
    wrapper = wrappers[0]
    fragments = []
    for node in wrapper.contents:
        if isinstance(node, Comment):
            raise ValueError('HTML 编辑结果不能包含注释节点。')
        if isinstance(node, NavigableString):
            if str(node).strip():
                raise ValueError('HTML 编辑结果容器只能包含目标 HTML 节点。')
            continue
        fragments.append(node)
    if len(fragments) != expected_count:
        raise ValueError('返回的目标区域数量不正确。')
    doc = parse(source)
    targets = doc.select(args['target_selector'])
    if len(targets) != expected_count:
        raise ValueError('目标区域已发生变化。')
    for old, replacement in zip(targets, fragments):
        if (not getattr(replacement, 'name', None) or replacement.name != old.name
                or safety_errors(replacement)):
            raise ValueError('目标区域必须是安全且与原标签一致的单个 HTML 节点。')
        protected_attrs = {'id', 'class', 'data-uee-media', 'href', 'src'}
        if any(old.get(name) != replacement.get(name) for name in protected_attrs
               if old.has_attr(name) or replacement.has_attr(name)):
            raise ValueError('目标节点的定位标识或媒体地址发生未授权变化。')
        if args['task_type'] == 'describe':
            old.clear()
            for child in list(replacement.contents):
                old.append(child.extract())
        else:
            old.replace_with(replacement)
    return str(doc)
