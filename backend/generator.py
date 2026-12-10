import json
import hashlib
import logging
import re
import html5lib
from bs4.element import Comment, NavigableString, Tag

from langchain_core.messages import HumanMessage, SystemMessage
from .prompting import load_prompt
from .content_lock import (lock_text, restore_text, placeholder_errors,
                           restore_missing_plain_blocks, deduplicate_text_placeholders,
                           lock_media, restore_media, retokenize_plain_copy,
                           restore_semantic_blocks, semantic_block_errors)
from .design_references import select_design_reference
from .validation import parse, validate_document, has_content, safety_errors, apply_authorized_edits, apply_image_operations, relayout_requires_layout_change, task_requires_layout_change, should_preserve_target_copy
from .layout_check import check_layout, LayoutValidationError, SoftValidationError, VisualCheckUnavailable
from .html_normalization import (inline_body_reset, fit_description_box_sizing,
                                 fit_relayout_flex_overflow, preserve_table_row_associations,
                                 expand_standalone_tables, repair_rich_text_presentation,
                                 populate_explicit_side_by_side_columns, start_disclosures_collapsed,
                                 preserve_requested_disclosures, remove_generated_empty_blocks)
from .local_edit import apply_style_rules, check_rendered_styles, local_payload, merge_fragments


HTML_PROMPT = load_prompt('html')
RELAYOUT_PROMPT = load_prompt('relayout')
DESCRIPTION_PROMPT = load_prompt('description')
LOCAL_PROMPT = load_prompt('local')
COMPLETION_REVIEW_PROMPT = (
    '你是已确认编辑任务的语义结果核对器。结合 confirmed_operation.user_task_context 中的原始目标、澄清回答及确认前补充，'
    '以及 confirmed_operation.requirements 和 execution_plan 检查任务是否完成；用户明确目标和回答优先，方案摘要用于说明执行方向。'
    'confirmed_operation.programmatically_verified_operations 中的操作已经由程序按授权参数逐项校验通过；'
    '不得再次根据 DOM outline 推测这些操作是否发生，也不得报告与程序结果相矛盾的问题。'
    'DOM outline 会隐藏图片和链接的实际地址，因为它们不是可读的语义证据；图片及链接数量、目标、位置和地址由程序检查。'
    '不得把 content_requirements、layout_requirements 等生成指导、未展示的参数或参考图未要求的细节扩展成验收条件。'
    '不得自行增加章节、事实、组件、数量或风格标准；不因非关键资料不足判失败，也不评判主观审美。'
    '如果用户目标本身有关键歧义，这应在确认前澄清；这里不重新解释或扩大任务。'
    '将问题分为 blocking_issues 与 warnings。只有用户主要目标未完成、明确要求完全缺失或关键内容明显错误才属于阻断问题；'
    '轻微样式差异、间距/阴影/字号程度、不同但合理的视觉实现均属于 warnings，不得阻断结果。'
    '只返回 JSON：{"complete":true,"blocking_issues":[],"warnings":[]} 或 '
    '{"complete":false,"blocking_issues":["具体且重要的未完成要求"],"warnings":[]}。'
    '确定性校验通过后，语义复核的阻断问题最多触发一次修复；再次出现时保留候选结果并记录警告。'
)
logger = logging.getLogger(__name__)


def _review_outline(html, max_nodes=700):
    """Create a compact DOM/style outline for task-result comparison."""
    doc = parse(html)
    lines = []
    layout_style_names = {
        'display', 'grid-template-columns', 'grid-template-rows', 'flex-direction',
        'flex-wrap', 'justify-content', 'align-items', 'gap', 'column-gap', 'row-gap',
        'position', 'order', 'width', 'max-width', 'min-width', 'padding', 'margin',
        'background', 'background-color', 'border', 'border-bottom', 'border-radius',
        'color', 'font-size', 'font-weight', 'line-height', 'text-align', 'list-style',
    }

    def walk(node, depth=0):
        if len(lines) >= max_nodes or not isinstance(node, Tag):
            return
        attrs = []
        if node.get('id'):
            attrs.append('#' + str(node.get('id'))[:80])
        classes = node.get('class') or []
        if classes:
            attrs.append('.' + '.'.join(str(value)[:40] for value in classes[:3]))
        style = str(node.get('style') or '').strip()
        if style:
            # Keep the rendered properties useful for layout review while
            # avoiding unrelated or very long declarations in the review input.
            selected = []
            for declaration in style.split(';'):
                name, separator, value = declaration.partition(':')
                if separator and name.strip().lower() in layout_style_names:
                    selected.append(f'{name.strip()}:{value.strip()[:90]}')
            if selected:
                attrs.append('style="' + ';'.join(selected[:12]) + '"')
        direct_text = ''.join(
            str(child) for child in node.children if isinstance(child, NavigableString)
            and not isinstance(child, Comment)
        )
        direct_text = re.sub(r'\s+', ' ', direct_text).strip()
        if len(direct_text) > 180:
            direct_text = direct_text[:177] + '...'
        suffix = ' ' + ' '.join(attrs) if attrs else ''
        text = ' ' + direct_text if direct_text else ''
        # Resource locators are not semantic evidence. Exact URLs, replacement
        # identity, and media placement are checked against the authorized
        # operation before this model review runs.
        suffix = ' ' + ' '.join(attrs) if attrs else ''
        lines.append('  ' * min(depth, 16) + f'<{node.name}{suffix}>{text}')
        for child in node.children:
            if isinstance(child, Tag):
                walk(child, depth + 1)
                if len(lines) >= max_nodes:
                    return

    if doc.body:
        for child in doc.body.children:
            if isinstance(child, Tag):
                walk(child)
                if len(lines) >= max_nodes:
                    break
    if len(lines) >= max_nodes:
        lines.append('… DOM outline truncated …')
    return '\n'.join(lines)


def _parse_completion_review(content):
    if isinstance(content, list):
        content = '\n'.join(str(part.get('text', '')) for part in content
                             if isinstance(part, dict) and part.get('type') == 'text')
    if not isinstance(content, str):
        return None
    value = content.strip()
    if value.startswith('```'):
        value = value.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    try:
        result = json.loads(value)
    except (TypeError, ValueError):
        match = re.search(r'\{.*\}', value, flags=re.S)
        if not match:
            return None
        try:
            result = json.loads(match.group(0))
        except (TypeError, ValueError):
            return None
    if not isinstance(result, dict) or not isinstance(result.get('complete'), bool):
        return None
    blocking = result.get('blocking_issues', result.get('critical_issues'))
    warnings = result.get('warnings')
    # Legacy reviewers only returned `issues`; treat those as advisory rather
    # than letting an old response schema hard-block a safe result.
    if blocking is None:
        blocking = []
        warnings = [*(warnings if isinstance(warnings, list) else []),
                    *(result.get('issues') if isinstance(result.get('issues'), list) else [])]
    if not isinstance(blocking, list) or not isinstance(warnings, list):
        return None
    return {
        'complete': not any(isinstance(issue, str) and issue.strip() for issue in blocking),
        'blocking_issues': [issue.strip() for issue in blocking
                            if isinstance(issue, str) and issue.strip()],
        'warnings': [issue.strip() for issue in warnings
                     if isinstance(issue, str) and issue.strip()],
    }


def design_conformance_errors(layout_report, require_layout_change=False, candidate_html='', requirements=''):
    """Verify the rendered page made a meaningful composition change when requested."""
    errors = []
    if require_layout_change and not (layout_report or {}).get('meaningfulCompositionChange', False):
        # Treat the browser metric as an advisory repair signal. The workflow
        # may retry once, then continue to mandatory structural/content checks.
        errors.append('整体构图变化不明显。')
    side_by_side = bool(re.search(
        r'(?:左侧.{0,80}右侧|右侧.{0,80}左侧|左右.{0,16}(?:并列|并排|分栏|两列|布局)|'
        r'(?:left|right).{0,80}(?:right|left).{0,24}(?:side[- ]by[- ]side|two[- ]column|columns?))',
        requirements or '', re.I,
    ))
    if side_by_side and candidate_html:
        doc = parse(candidate_html)
        def content_columns(container):
            children = [child for child in container.find_all(True, recursive=False)
                        if ''.join(str(item) for item in child.find_all(string=True)
                                   if not isinstance(item, Comment)
                                   and not any(parent.name in {'a', 'button'} for parent in item.parents)).strip()
                        or child.find(['img', 'table'])]
            return len(children)

        target_titles = [title.strip() for title in re.findall(r'[“\"「](.+?)[”\"」]', requirements or '')]
        requirement_text = (requirements or '').casefold()
        for node in doc.body.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']):
            title = re.sub(r'^\s*\d+[.)、-]\s*', '', node.get_text(' ', strip=True))
            if title and title.casefold() in requirement_text and title not in target_titles:
                target_titles.append(title)
        layout_containers = [node for node in doc.body.find_all(True)
                             if re.search(r'(?i)(?:^|;)\s*display\s*:\s*(?:flex|grid)\b', node.get('style', ''))]
        relevant_containers = []
        for title in target_titles:
            heading = next((node for node in doc.body.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'strong'])
                            if title.casefold() in node.get_text(' ', strip=True).casefold()), None)
            if heading:
                ancestor = heading.parent
                while ancestor is not None and ancestor is not doc.body:
                    scoped = [node for node in layout_containers if node is ancestor or ancestor in node.parents]
                    if scoped:
                        relevant_containers = scoped
                        break
                    scoped = [node for node in ancestor.find_all(True)
                              if node in layout_containers]
                    if scoped:
                        relevant_containers = scoped
                        break
                    ancestor = ancestor.parent
                if relevant_containers:
                    break
        if not relevant_containers:
            # Without a named module, inspect the last layout container: explicit
            # left/right instructions generally refer to the requested final area.
            relevant_containers = layout_containers[-1:]
        has_two_content_columns = any(content_columns(node) >= 2 for node in relevant_containers)
        if not has_two_content_columns:
            errors.append('用户明确要求左右并列布局，但结果没有形成左右两侧都有内容的并列区域。请将对应内容拆分到两个有实际内容的布局项中。')
    return errors


def visual_design_reference(html):
    """Compactly describe the previous visual language so consecutive layouts can vary deliberately."""
    doc = parse(html)
    colors, fonts, surfaces, structures = [], [], [], []
    for node in doc.body.find_all(True):
        style = node.get('style', '')
        if not style:
            continue
        if re.search(r'(?i)(?:^|;)\s*(?:color|background(?:-color)?|border[^:]*):', style):
            for value in re.findall(r'#[0-9a-fA-F]{3,8}', style):
                if value.lower() not in colors:
                    colors.append(value.lower())
        font = re.search(r'(?i)(?:^|;)\s*font-family\s*:\s*([^;]+)', style)
        if font and font.group(1).strip() not in fonts:
            fonts.append(font.group(1).strip())
        if re.search(r'(?i)(?:^|;)\s*background(?:-color)?\s*:', style):
            surfaces.append(node.name)
        if re.search(r'(?i)(?:^|;)\s*display\s*:\s*(?:flex|grid|inline-flex|inline-grid)', style):
            structures.append(node.name)
    return {'colors': colors[:8], 'font_families': fonts[:4],
            'surface_elements': surfaces[:8], 'layout_containers': structures[:8]}


async def check_local_rendering(source, candidate, width):
    try:
        report = await check_layout(source, candidate, width)
    except VisualCheckUnavailable as exc:
        logger.warning('Local browser rendering check skipped; relying on HTML validation: %s', exc)
        return
    try:
        before, after = report['before'], report['after']
        errors = []
        if after.get('overflow') and (not before.get('overflow') or after.get('scrollWidth', 0) > before.get('scrollWidth', 0) + 2):
            errors.append('修改后出现新的横向溢出。')
        for key, label in [('brokenWords', '英文单词异常拆行'), ('hiddenText', '内容被隐藏'),
                           ('clippedText', '内容被裁切'), ('distortedImages', '图片比例发生变形')]:
            added = [item for item in after.get(key, []) if item not in before.get(key, [])]
            if added:
                details = '、'.join(_format_visual_diagnostic(item) for item in added[:3])
                errors.append(label + '：' + details)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        # Browser diagnostics are advisory. A report shape mismatch must not
        # abort the edit pipeline; mandatory HTML/content checks still run.
        logger.warning('Malformed local rendering report; skipping optional visual findings: %s', exc)
        return
    if errors:
        raise SoftValidationError(candidate, errors)


def _format_visual_diagnostic(item):
    """Render both legacy string findings and structured browser diagnostics."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        fields = ('text', 'word', 'alt', 'src', 'node', 'clippingAncestor', 'reason')
        parts = [str(item[key]) for key in fields if item.get(key) not in (None, '')]
        if parts:
            return '；'.join(parts)
        return json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
    return str(item)


class QwenGenerator:
    """A plain Qwen model invocation inside a tool, not another agent."""
    def __init__(self, model):
        self.model = model
        self.designs = {}

    async def _verify_task_completion(self, source, candidate, args, validation_report=None, repair=None):
        """Review the final candidate against the exact plan shown for user confirmation."""
        if args.get('_defer_completion_review'):
            return
        execution_plan = (args.get('_confirmed_execution_plan')
                          or args.get('execution_plan') or args.get('summary') or '')
        confirmed_requirements = args.get('_confirmed_requirements', args.get('requirements', ''))
        if not isinstance(execution_plan, str) or not execution_plan.strip():
            # A semantic completion review needs the user-visible acceptance
            # contract. With no confirmed plan, deterministic HTML checks are
            # authoritative; an empty review prompt only adds latency and can
            # block an otherwise valid legacy task.
            return
        operation_fields = (
            'content_scope', 'target_selector',
            'layout_target_selector', 'layout_range_start_selector',
            'layout_range_end_selector', 'layout_change_required', 'image_intent',
            'image_target_selector', 'image_replacements', 'image_insertions',
            'image_deletions', 'text_edits', 'link_updates', 'table_target_selector',
            'table_columns', 'table_column_additions', 'style_changes', 'style_rules',
        )
        structured_operations = {
            key: args[key] for key in operation_fields
            if key in args and args[key] not in (None, '', [], {})
        }
        structured_operation_types = {
            'text_edits', 'link_updates', 'image_replacements', 'image_insertions',
            'image_deletions', 'table_columns', 'table_column_additions',
            'style_changes', 'style_rules',
        }
        verified_operation_types = sorted(
            key for key in structured_operations if key in structured_operation_types
        )
        verified_structured_operations = bool(
            verified_operation_types and isinstance(validation_report, dict)
            and validation_report.get('valid') is True
        )
        # Keep one review contract for every task. Internal generation guidance
        # (content/layout requirements) can be more detailed than the confirmed
        # plan, so it must not silently become an acceptance criterion here.
        confirmed_operation = {
            'task_type': args.get('task_type'),
            'requirements': confirmed_requirements,
            'execution_plan': execution_plan,
            'user_task_context': args.get('task_context') or {},
            'programmatically_verified_operations': (
                verified_operation_types if verified_structured_operations else []
            ),
        }
        review_input = {
            'confirmed_operation': confirmed_operation,
            'deterministic_validation': ({
                'valid': bool(validation_report.get('valid')),
                'errors': validation_report.get('errors') or [],
                'verified_operation_types': verified_operation_types
                if verified_structured_operations else [],
            } if isinstance(validation_report, dict) else None),
            'source_outline': _review_outline(source),
            'result_outline': _review_outline(candidate),
        }
        try:
            response = await self.model.ainvoke([
                SystemMessage(content=COMPLETION_REVIEW_PROMPT),
                HumanMessage(content=json.dumps(review_input, ensure_ascii=False)),
            ], temperature=0)
        except Exception as exc:
            # Semantic review is an additional quality gate, not a reason to
            # strand an otherwise safe generation when the reviewer is down.
            logger.warning('Task completion review unavailable; relying on deterministic validation: %s',
                           type(exc).__name__)
            return
        report = _parse_completion_review(response.content)
        if report is None:
            logger.warning('Task completion review returned an unreadable report; relying on deterministic validation.')
            return
        if report['warnings']:
            logger.warning('Task completion review advisory notes: %s', '；'.join(report['warnings'][:5]))
        if report['complete']:
            return
        issues = report['blocking_issues']
        if issues:
            if (repair or {}).get('_soft_validation_attempted'):
                logger.warning('Completion review still has advisory findings after one repair; keeping safe candidate: %s',
                               '；'.join(issues[:5]))
                return
            raise SoftValidationError(
                candidate,
                ['确认方案未完整落实：' + '；'.join(issues[:5])],
            )
        logger.warning('Task completion review marked incomplete without actionable findings; ignoring the report.')

    async def __call__(self, source, args, repair):
        repair = dict(repair)
        task_type = args['task_type']
        if task_type != 'describe' and (
                args.get('content_requirements') or args.get('table_template_only')):
            raise ValueError('AI 文案或参数表模板生成必须使用 describe 任务类型。')
        structured_edits = bool(
            args.get('text_edits') or args.get('style_changes') or args.get('style_rules')
            or args.get('table_columns') is not None or args.get('table_column_additions')
            or args.get('image_replacements') or args.get('image_insertions')
            or args.get('image_deletions')
        )
        if (task_type == 'modify' and structured_edits
                and args.get('table_columns') is None and not args.get('table_column_additions')
                and not args.get('relayout_after') and not args.get('scoped_layout_after')):
            selector = args.get('target_selector', '')
            edits = args.get('text_edits', [])
            candidate = str(apply_authorized_edits(parse(source), selector, edits)) if edits else source
            rules = args.get('style_rules') or (
                [{'selector': selector, 'style_changes': args['style_changes']}]
                if args.get('style_changes') else [])
            if rules:
                candidate = apply_style_rules(candidate, rules)
            if args.get('image_replacements') or args.get('image_insertions') or args.get('image_deletions'):
                candidate = str(apply_image_operations(
                    parse(candidate), args.get('image_target_selector') or selector,
                    args.get('image_replacements'), args.get('image_insertions'),
                    args.get('image_deletions'), args.get('requirements', ''),
                ))
            report = validate_document(
                source, candidate, 'modify', selector, edits,
                args.get('style_changes', {}), args.get('style_rules'),
                image_replacements=args.get('image_replacements'),
                image_insertions=args.get('image_insertions'),
                image_deletions=args.get('image_deletions'),
                requirements=args.get('requirements', ''),
                image_target_selector=args.get('image_target_selector'),
            )
            if not report['valid']:
                raise LayoutValidationError(candidate, report['errors'])
            if rules:
                style_selector = rules[0]['selector'] if len(rules) == 1 else ''
                style_changes = rules[0]['style_changes'] if len(rules) == 1 else {}
                await check_rendered_styles(
                    candidate, style_selector, style_changes,
                    repair.get('viewport_width', 1920), rules if len(rules) > 1 else None,
                )
            await check_local_rendering(source, candidate, repair.get('viewport_width', 1920))
            return candidate
        local_description = (task_type == 'describe' and has_content(source)
                             and args.get('content_scope') != 'whole_page')
        if task_type == 'modify' or local_description:
            payload = local_payload(source, args, repair)
            locked_copy = payload.pop('_locked_copy', {})
            locked_source = payload.pop('_locked_source', '')
            response = await self.model.ainvoke([
                SystemMessage(content=LOCAL_PROMPT),
                HumanMessage(content=json.dumps(payload, ensure_ascii=False)),
            ])
            if response.response_metadata.get('finish_reason') == 'length':
                raise ValueError('目标区域超出生成长度限制，请缩小修改范围。')
            content = response.content
            if not isinstance(content, str):
                raise ValueError('模型没有返回目标区域。')
            content = content.strip()
            if content.startswith('```'):
                content = content.split('\n', 1)[1].rsplit('```', 1)[0].strip()
            if locked_copy:
                # Use the same recovery pipeline as the page-level generator:
                # recover exact copied text, deduplicate accidental repeats,
                # restore missing plain blocks through unique semantic ids,
                # and only then enforce the immutable-copy contract.
                content = retokenize_plain_copy(content, locked_copy)
                content = deduplicate_text_placeholders(content, locked_copy)
                content = restore_missing_plain_blocks(locked_source, content, locked_copy)
                errors = placeholder_errors(content, locked_copy)
                if errors:
                    raise LayoutValidationError(
                        content, ['局部排版无法自动恢复全部原有文案。']
                    )
                content = restore_semantic_blocks(locked_source, content, locked_copy)
                errors = placeholder_errors(content, locked_copy)
                if errors:
                    raise LayoutValidationError(
                        content, ['局部排版无法安全还原原文结构。']
                    )
                restored = parse(restore_text(content, locked_copy))
                content = ''.join(str(child) for child in restored.body.contents)
            try:
                candidate = merge_fragments(source, args, content, len(payload['targets']))
                candidate = preserve_requested_disclosures(source, candidate, args.get('requirements', ''))
                if (args.get('image_replacements') or args.get('image_insertions')
                        or args.get('image_deletions')):
                    candidate = str(apply_image_operations(
                        parse(candidate),
                        args.get('image_target_selector') or args.get('target_selector', ''),
                        args.get('image_replacements'), args.get('image_insertions'),
                        args.get('image_deletions'), args.get('requirements', ''),
                    ))
            except ValueError as exc:
                raise LayoutValidationError(content, [str(exc)]) from exc
            if (task_type == 'modify'
                    and re.search(r'折叠|展开|收起|accordion|collapsible|disclosure',
                                  args.get('requirements', ''), re.I)):
                candidate = start_disclosures_collapsed(candidate, args.get('target_selector', ''))
            candidate = repair_rich_text_presentation(candidate, args.get('target_selector', ''))
            from .validation import validate_description
            if task_type == 'describe':
                report = validate_description(
                    source, candidate, args['target_selector'],
                    preserve_target_copy=should_preserve_target_copy(args.get('requirements')),
                    allowed_image_urls=[image.get('url', '') for image in args.get('uploaded_images', [])],
                    allow_target_layout=bool(args.get('relayout_after') or args.get('scoped_layout_after')),
                    whole_page=(task_type == 'describe' and args.get('content_scope') == 'whole_page'),
                    allow_table_content_changes=bool(args.get('table_content_editable')),
                    allow_blank_table_template=bool(args.get('table_template_only')),
                    image_replacements=args.get('image_replacements'),
                    image_insertions=args.get('image_insertions'),
                    image_deletions=args.get('image_deletions'),
                    image_target_selector=args.get('image_target_selector') or args.get('target_selector'),
                    image_requirements=args.get('requirements', ''),
                )
            else:
                report = validate_document(
                    source, candidate, 'modify', args['target_selector'], args.get('text_edits', []),
                    args.get('style_changes', {}), args.get('style_rules'),
                    image_replacements=args.get('image_replacements'),
                    image_insertions=args.get('image_insertions'),
                    image_deletions=args.get('image_deletions'),
                    requirements=args.get('requirements', ''),
                    image_target_selector=args.get('image_target_selector'),
                    allow_text_reordering=bool(
                        args.get('scoped_layout_after') or args.get('_local_range_relayout')
                        or args.get('_scoped_layout_stage')
                    ),
                    allow_target_layout=bool(args.get('scoped_layout_after')
                                             or args.get('_local_range_relayout')
                                             or args.get('_scoped_layout_stage')),
                )
            if report['valid']:
                if (task_type == 'modify' and args.get('target_selector')
                        and (args.get('_scoped_layout_stage')
                             or args.get('_local_range_relayout')
                             or relayout_requires_layout_change(args.get('requirements', '')))):
                    scoped_layout = await check_layout(
                        source, candidate, repair.get('viewport_width', 1920),
                        args['target_selector'],
                    )
                    if not scoped_layout.get('before', {}).get('scopedLayout', {}).get('found'):
                        raise LayoutValidationError(candidate, ['无法在源 HTML 中定位用户指定的模块，未应用修改。'])
                    if not scoped_layout.get('after', {}).get('scopedLayout', {}).get('found'):
                        raise LayoutValidationError(candidate, ['修改后指定模块无法定位，请保留该模块结构并只调整其内部布局。'])
                    if not scoped_layout.get('scopedMeaningfulCompositionChange', False):
                        raise LayoutValidationError(candidate, ['指定模块内的布局未发生可测量变化。请调整该模块中内容的排列、分区或图文关系，并保持其他模块不变。'])
                await check_local_rendering(source, candidate, repair.get('viewport_width', 1920))
                await self._verify_task_completion(source, candidate, args)
            return candidate
        previous_candidate = repair.pop('previous_candidate', None)
        mapping = {}
        media_mapping = {}
        model_source = source
        previous_layout = None
        source_key = hashlib.sha256(str(parse(source).body).encode()).hexdigest()
        require_layout_change = task_requires_layout_change(args)
        actual_container_width = repair.get('viewport_width', 1920)
        if args['task_type'] == 'relayout':
            measurement = await check_layout(source, source, repair.get('viewport_width', 1920))
            previous_layout = measurement['before']
            responsive_widths = repair.get('responsive_widths') or []
            actual_container_width = next(
                (int(width) for width in responsive_widths if int(width) != 390),
                390 if responsive_widths else repair.get('viewport_width', 1920),
            )
            if actual_container_width == repair.get('viewport_width', 1920):
                actual_layout = previous_layout
            else:
                actual_layout = (await check_layout(source, source, actual_container_width)).get('before')
            model_source, mapping = lock_text(source)
            model_source, media_mapping = lock_media(model_source)
            doc = parse(model_source)
            # Keep product data, ids, links and images; remove only presentation styles.
            for node in doc.find_all(True):
                for attribute in ['style', 'class', 'width', 'height', 'align', 'bgcolor']:
                    node.attrs.pop(attribute, None)
            for node in list(doc.find_all(['div', 'header', 'footer'])):
                if not node.get('id'):
                    node.unwrap()
            model_source = str(doc)
            repair['source_hero_relation'] = measurement.get('heroRelation')
            repair['actual_container_width'] = actual_container_width
            repair['actual_container_layout_reference'] = actual_layout
            repair['previous_design'] = self.designs.get(source_key) or visual_design_reference(source)
        task_payload = dict(args)
        if args['task_type'] == 'describe':
            # Description generation needs the same responsive context as relayout.
            # The editor supplies its actual width alongside the mobile preview width.
            responsive_widths = repair.get('responsive_widths') or []
            repair.setdefault('actual_container_width', next(
                (int(width) for width in responsive_widths if int(width) != 390),
                repair.get('viewport_width', 1920),
            ))
        if args['task_type'] == 'relayout':
            task_payload['layout_change_required'] = require_layout_change
        generation_options = {'temperature': 0.45} if args['task_type'] == 'relayout' else {}
        style_reference = (select_design_reference(args.get('requirements'))
                           if args['task_type'] == 'relayout' else None)
        human_payload = {'source_html': model_source, 'content_reference': mapping,
                         'previous_layout_reference': previous_layout,
                         'task': task_payload,
                         **({'style_reference': style_reference} if style_reference else {}),
                         **repair}
        if (previous_candidate
                and not safety_errors(parse(previous_candidate))):
            human_payload['previous_candidate_html'] = previous_candidate
        response = await self.model.ainvoke([
            SystemMessage(content=(DESCRIPTION_PROMPT if args['task_type'] == 'describe'
                                   else RELAYOUT_PROMPT if args['task_type'] == 'relayout'
                                   else HTML_PROMPT)),
            HumanMessage(content=json.dumps(human_payload, ensure_ascii=False)),
        ], **generation_options)
        if response.response_metadata.get('finish_reason') == 'length':
            raise ValueError('生成结果超出长度限制，请缩短产品详情后重试。')
        content = response.content
        if not isinstance(content, str):
            raise ValueError('模型没有返回 HTML 文本。')
        content = content.strip()
        if content.startswith('```'):
            content = content.split('\n', 1)[1].rsplit('```', 1)[0].strip()
        if args['task_type'] == 'relayout':
            # A specification table is an indivisible source-data unit. Recover
            # its original cell slots before checking the text protocol.
            parser = html5lib.HTMLParser(strict=False)
            parser.parse(content)
            if not any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
                content = preserve_table_row_associations(model_source, content)
        if mapping:
            content = retokenize_plain_copy(content, mapping)
            content = deduplicate_text_placeholders(content, mapping)
            content = restore_missing_plain_blocks(model_source, content, mapping)
            if args['task_type'] == 'relayout':
                content = restore_semantic_blocks(model_source, content, mapping)
            errors = placeholder_errors(content, mapping)
            if errors:
                detail = '；'.join(errors[:5])
                if len(errors) > 5:
                    detail += f'；另有 {len(errors) - 5} 项'
                raise LayoutValidationError(content, ['原文占位符不完整：' + detail + '。请从 source_html 重新生成，每个占位符只放一次；不能为了模块标题和正文重复同一条原文。'])
            if args['task_type'] == 'relayout':
                semantic_errors = semantic_block_errors(model_source, content, mapping)
                if semantic_errors:
                    raise LayoutValidationError(content, semantic_errors)
        normalized_content = inline_body_reset(content)
        if args['task_type'] == 'relayout':
            normalized_content = restore_media(
                normalized_content, media_mapping,
                allowed_insertions=args.get('image_insertions'),
            )
        candidate = restore_text(normalized_content, mapping) if mapping else normalized_content
        candidate = preserve_requested_disclosures(source, candidate, args.get('requirements', ''))
        if args['task_type'] == 'describe' and not has_content(source):
            # A new description has no authorized existing links. Preserve
            # their visible text but do not introduce model-invented URLs.
            doc = parse(candidate)
            if doc.body.find('a'):
                for anchor in list(doc.body.find_all('a')):
                    anchor.unwrap()
                candidate = str(doc)
        elif args['task_type'] == 'describe' and args.get('target_selector'):
            # Apply only the approved target's contents to the source. The
            # model may accidentally reformat unrelated parts while copying a
            # long document; never accept unrelated edits or unsafe markup.
            parser = html5lib.HTMLParser(strict=False)
            parser.parse(candidate)
            errors = [code for _, code, _ in parser.errors if not code.startswith('expected-doctype')]
            before, proposed = parse(source), parse(candidate)
            if not errors and not safety_errors(proposed):
                try:
                    old, new = before.select(args['target_selector']), proposed.select(args['target_selector'])
                    if len(old) == len(new) == 1 and old[0].name == new[0].name:
                        old[0].clear()
                        for child in list(new[0].contents):
                            old[0].append(child.extract())
                        candidate = str(before)
                except Exception:
                    pass  # The mandatory validator reports an invalid selector.
        if args['task_type'] == 'relayout':
            candidate = preserve_table_row_associations(source, candidate)
            candidate = expand_standalone_tables(candidate)
        elif (args['task_type'] == 'describe' and has_content(source)
              and args.get('content_scope') != 'whole_page'
              and not args.get('table_content_editable')
              and not args.get('table_template_only')):
            # Description edits may replace copy inside a target section, but
            # must never rewrite specification rows or change parameter/value
            # associations elsewhere in the existing product document.
            candidate = preserve_table_row_associations(source, candidate)
        if args['task_type'] in {'describe', 'relayout'}:
            scope = args.get('target_selector', '') if args['task_type'] == 'describe' and has_content(source) else ''
            candidate = repair_rich_text_presentation(candidate, scope)
        if args['task_type'] == 'relayout':
            candidate = populate_explicit_side_by_side_columns(candidate, args.get('requirements', ''))
            candidate = remove_generated_empty_blocks(source, candidate)
        if args['task_type'] == 'relayout' and validate_document(
                source, candidate, 'relayout',
                allow_text_reordering=require_layout_change,
                image_insertions=args.get('image_insertions'),
                image_target_selector=args.get('image_target_selector'))['valid']:
            try:
                report = await check_layout(source, candidate, repair.get('viewport_width', 1920))
            except VisualCheckUnavailable as exc:
                logger.warning('Browser layout check skipped; continuing with HTML validation: %s', exc)
                report = None
            if report and not report['valid'] and report['after'].get('overflow'):
                fitted = fit_relayout_flex_overflow(candidate)
                if fitted != candidate and validate_document(
                        source, fitted, 'relayout',
                        image_insertions=args.get('image_insertions'),
                        image_target_selector=args.get('image_target_selector'))['valid']:
                    try:
                        fitted_report = await check_layout(source, fitted, repair.get('viewport_width', 1920))
                    except VisualCheckUnavailable as exc:
                        logger.warning('Browser layout check skipped after overflow adjustment: %s', exc)
                        fitted_report = None
                    if fitted_report and fitted_report['valid']:
                        candidate, report = fitted, fitted_report
            if report and not report['valid']:
                raise SoftValidationError(candidate, report['errors'])
            if report:
                conformance_errors = design_conformance_errors(
                    report, require_layout_change, candidate, args.get('requirements', ''))
                if conformance_errors:
                    raise SoftValidationError(candidate, conformance_errors)
            self.designs[hashlib.sha256(str(parse(candidate).body).encode()).hexdigest()] = visual_design_reference(candidate)
            if len(self.designs) > 32:
                self.designs.pop(next(iter(self.designs)))
        if args['task_type'] == 'describe' and not has_content(source):
            candidate = fit_description_box_sizing(candidate)
            await check_local_rendering(source, candidate, repair.get('viewport_width', 1920))
        await self._verify_task_completion(source, candidate, args, repair=repair)
        return candidate

