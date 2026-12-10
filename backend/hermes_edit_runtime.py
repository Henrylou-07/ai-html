"""Authorize and execute the three confirmed Hermes HTML editing tools."""

from dataclasses import dataclass, field
import asyncio
import re

from .agent_contract import GenerateArgs


EDIT_TOOL_NAMES = {'generate', 'modify', 'reformat'}


def _has_structured_modifications(args):
    if isinstance(args, GenerateArgs):
        args = args.model_dump()
    return any(args.get(name) for name in (
        'text_edits', 'link_updates', 'style_changes', 'style_rules', 'table_columns',
        'table_column_additions',
        'image_replacements', 'image_insertions', 'image_deletions',
    ))


def _requires_generation(args):
    # Current proposals use describe for all AI-authored copy. Keep old,
    # already-confirmed modify snapshots executable by routing their copy
    # stage through Generate without authorizing a second copy mutation.
    return (args.task_type == 'describe' or bool(args.table_template_only)
            or (args.task_type == 'modify' and bool(args.content_requirements)))


def allowed_edit_tools(args):
    args = GenerateArgs.model_validate(args)
    tools = set()
    legacy_modify_copy = (args.task_type == 'modify'
                          and bool(args.content_requirements or args.table_template_only))
    if _requires_generation(args):
        tools.add('generate')
    non_layout_modifications = any(getattr(args, name) for name in (
        'text_edits', 'link_updates', 'style_changes', 'style_rules', 'table_columns',
        'table_column_additions',
        'image_replacements', 'image_deletions',
    ))
    if (args.task_type == 'modify' and not legacy_modify_copy) or (
            args.task_type != 'relayout' and _has_structured_modifications(args)) or (
            args.task_type == 'relayout' and non_layout_modifications):
        tools.add('modify')
    if args.task_type == 'relayout':
        tools.add('reformat')
    # A blank-page description already includes its own layout. Layout notes
    # describe that generation; they do not authorize an extra model pass.
    # Reformat is required only when the confirmed operation explicitly asks
    # for a follow-up layout stage.
    if args.relayout_after or args.scoped_layout_after:
        tools.add('reformat')
    if not tools:
        tools.add({'describe': 'generate', 'modify': 'modify', 'relayout': 'reformat'}[args.task_type])
    return tools


def required_edit_tools(args):
    args = GenerateArgs.model_validate(args)
    return allowed_edit_tools(args)


def missing_edit_tools(args, successful_tools):
    """Return required stages not completed, including a stale final layout stage."""
    required = required_edit_tools(args)
    successful_tools = list(successful_tools or [])
    missing = required - set(successful_tools)
    if 'reformat' in required and successful_tools:
        last_content = max((i for i, name in enumerate(successful_tools)
                            if name in {'generate', 'modify'}), default=-1)
        last_layout = max((i for i, name in enumerate(successful_tools)
                           if name == 'reformat'), default=-1)
        if last_content > last_layout:
            missing.add('reformat')
    return missing


def _stage_args(tool_name, args):
    raw_args = args.model_dump() if isinstance(args, GenerateArgs) else dict(args or {})
    confirmed_requirements = raw_args.get(
        '_confirmed_requirements', raw_args.get('requirements', ''))
    confirmed_execution_plan = (
        raw_args.get('_confirmed_execution_plan')
        or raw_args.get('execution_plan') or raw_args.get('summary', '')
    )
    args = GenerateArgs.model_validate(raw_args).model_dump()
    args['_confirmed_requirements'] = confirmed_requirements
    args['_confirmed_execution_plan'] = confirmed_execution_plan
    defer_completion_review = len(allowed_edit_tools(args)) > 1
    original_task_type = args['task_type']
    layout_target = re.sub(r'\s+', ' ', str(args.get('layout_target_selector') or '')).strip().casefold()
    document_root_targets = {
        'html', 'body', 'html body', 'body > *', ':root',
        # These semantic containers represent the primary editable document.
        # Treating them as a local module when content_scope is omitted sends
        # whole-page reformatting into the scoped-layout execution path.
        'main', 'article', 'body > main', 'body > article',
    }
    local_range_reformat = bool(
        tool_name == 'reformat'
        and original_task_type == 'relayout'
        and args.get('content_scope') != 'whole_page'
        and ((args.get('layout_range_start_selector')
              and args.get('layout_range_end_selector'))
             or (layout_target and layout_target not in document_root_targets))
    )
    has_structured_modifications = _has_structured_modifications(args)
    composite_copy_and_modify = bool(
        has_structured_modifications and (
            original_task_type == 'describe'
            or (original_task_type == 'modify'
                and (args.get('content_requirements') or args.get('table_template_only')))))
    if tool_name == 'generate':
        # For a describe-then-page-reformat job, insert authorized images in
        # the final reformat stage. Adding them during copy generation would
        # make the later stage either duplicate them or lose the authorization.
        image_insertions = [] if (args.get('relayout_after') or has_structured_modifications) else args.get('image_insertions', [])
        args.update(task_type='describe',
                    relayout_after=False, scoped_layout_after=False,
                    layout_requirements='', layout_target_selector='',
                    style_only=False, image_insertions=image_insertions)
        if args.get('content_target_is_layout_range'):
            # A range wrapper only exists in the execution HTML. Never pass
            # its synthetic selector to a Generate stage that receives the
            # original, unwrapped document.
            args['target_selector'] = ''
        if has_structured_modifications:
            args.update(text_edits=[], link_updates=[], style_changes={}, style_rules=[], table_columns=None,
                        table_column_additions=[],
                        image_replacements=[], image_deletions=[])
    elif tool_name == 'modify':
        args.update(task_type='modify', scoped_layout_after=False,
                    relayout_after=False, layout_change_required=False,
                    requirements=args['requirements'])
        if original_task_type == 'relayout':
            args['image_insertions'] = []
        if composite_copy_and_modify:
            # Generate owns copy/template output; Modify applies only the
            # separately confirmed structured edit parameters.
            args['content_requirements'] = ''
            args['table_template_only'] = False
            args['table_content_editable'] = False
    elif tool_name == 'reformat':
        # A copy range may be represented by these same boundary selectors.
        # It must not accidentally scope a confirmed whole-page reformat to
        # the paragraph range used by the preceding Generate stage.
        whole_page_after_copy = (original_task_type == 'describe'
                                 and bool(args.get('relayout_after'))
                                 and not args.get('scoped_layout_after'))
        if whole_page_after_copy:
            args.update(layout_range_start_selector='', layout_range_end_selector='',
                        content_target_is_layout_range=False)
        # Copy-generation controls belong to the preceding Generate stage.
        # Carrying them into the layout stage makes the generator reject a
        # valid composite job as a non-describe task before it can reformat.
        args.update(content_requirements='', table_template_only=False,
                    table_content_editable=False)
        if local_range_reformat:
            # A confirmed range or unique module selector means this is a
            # module reformat. Ranges resolve against the latest HTML; a
            # supplied unique module selector remains the exact scope.
            has_range = bool(args.get('layout_range_start_selector')
                             and args.get('layout_range_end_selector'))
            args.update(scoped_layout_after=True, layout_change_required=False)
            if has_range:
                args.update(target_selector='', layout_target_selector='')
            else:
                args['target_selector'] = args['layout_target_selector']
        if args.get('scoped_layout_after') or (
                args['task_type'] == 'modify' and not args.get('relayout_after')):
            local_range_insertions = (args.get('image_insertions', [])
                                      if local_range_reformat else [])
            args.update(task_type='modify',
                        requirements=args.get('layout_requirements') or args['requirements'],
                        target_selector=args.get('layout_target_selector') or args['target_selector'],
                        text_edits=[], link_updates=[], style_changes={}, style_rules=[],
                        image_replacements=[], image_insertions=local_range_insertions,
                        image_deletions=[], table_columns=None, table_column_additions=[],
                        style_only=False, scoped_layout_after=bool(args.get('scoped_layout_after')),
                        relayout_after=False, layout_change_required=False)
        else:
            # A whole-page reformat is authorized for pure relayout, copy
            # generation followed by relayout, and content modification
            # followed by relayout.
            image_insertions = (args.get('image_insertions', [])
                                if args['task_type'] == 'relayout'
                                or not has_structured_modifications else [])
            image_insertions = (image_insertions
                                if args['task_type'] in {'relayout', 'modify'} or args.get('relayout_after')
                                else [])
            args.update(task_type='relayout',
                        requirements=args.get('layout_requirements') or args['requirements'],
                        target_selector='', text_edits=[], link_updates=[], style_changes={}, style_rules=[],
                        image_replacements=[], image_insertions=image_insertions,
                        image_deletions=[], table_columns=None, table_column_additions=[],
                        style_only=False, scoped_layout_after=False, relayout_after=False)
    else:
        raise ValueError('未知的编辑工具。')
    normalized = GenerateArgs.model_validate(args).model_dump()
    normalized['_confirmed_requirements'] = confirmed_requirements
    normalized['_confirmed_execution_plan'] = confirmed_execution_plan
    if local_range_reformat:
        normalized['_local_range_relayout'] = True
    normalized['_defer_completion_review'] = defer_completion_review
    return normalized


def _confirmed_style_rules(args):
    rules = args.get('style_rules') or []
    if rules:
        return rules
    changes = args.get('style_changes') or {}
    selector = args.get('target_selector') or ''
    return ([{'selector': selector, 'style_changes': changes}]
            if selector and changes else [])


def _style_rules_after_relayout(source, candidate, rules):
    """Resolve confirmed style targets again after Reformat changes the DOM tree."""
    from .validation import parse, selector_for_node

    before = parse(source)
    after = parse(candidate)
    resolved = []
    stable_attrs = {'id', 'title', 'alt', 'href', 'src', 'name', 'aria-label'}
    for rule in rules:
        try:
            old_nodes = before.select(rule['selector'])
        except Exception as exc:
            raise ValueError('无法恢复已确认的样式目标；原内容已保留。') from exc
        if len(old_nodes) != 1:
            raise ValueError('重排前的样式目标不唯一；原内容已保留。')
        old = old_nodes[0]
        matches = []

        for attr in stable_attrs | {name for name in old.attrs if name.startswith('data-')}:
            value = old.get(attr)
            if value is None or isinstance(value, list):
                continue
            candidates = [node for node in after.find_all(old.name)
                          if str(node.get(attr, '')) == str(value)]
            if len(candidates) == 1:
                matches = candidates
                break

        old_text = re.sub(r'\s+', ' ', old.get_text(' ', strip=True)).strip()
        if not matches and old_text:
            matches = [node for node in after.find_all(old.name)
                       if re.sub(r'\s+', ' ', node.get_text(' ', strip=True)).strip() == old_text]
        if not matches and old.name in {'body', 'main', 'article'}:
            candidates = after.find_all(old.name)
            if len(candidates) == 1:
                matches = candidates
        if not matches:
            # Keep the original selector only when it still identifies one
            # element with the same tag and unchanged text. A positional path
            # alone is not enough after a layout rewrite.
            try:
                candidates = after.select(rule['selector'])
            except Exception:
                candidates = []
            if (len(candidates) == 1 and candidates[0].name == old.name
                    and re.sub(r'\s+', ' ', candidates[0].get_text(' ', strip=True)).strip() == old_text):
                matches = candidates
        if len(matches) != 1:
            label = old_text[:60] or old.name
            raise ValueError(f'整页排版后无法唯一识别已确认的样式目标“{label}”；原内容已保留。')
        resolved.append({'selector': selector_for_node(candidate, matches[0]),
                         'style_changes': dict(rule.get('style_changes') or {})})
    return resolved


def _style_rules_missing_from_candidate(candidate, rules):
    """Return only requested inline style values that Reformat did not retain."""
    import tinycss2
    from .local_edit import style_maps_agree
    from .validation import parse

    doc = parse(candidate)
    missing = []
    for rule in rules:
        try:
            targets = doc.select(rule['selector'])
        except Exception as exc:
            raise ValueError('无法复核重排后的样式目标；原内容已保留。') from exc
        if len(targets) != 1:
            raise ValueError('重排后的样式目标不唯一；原内容已保留。')
        actual = {}
        for declaration in tinycss2.parse_declaration_list(
                targets[0].get('style', ''), skip_whitespace=True, skip_comments=True):
            if declaration.type == 'declaration':
                actual[declaration.lower_name] = tinycss2.serialize(declaration.value).strip()
        changes = rule.get('style_changes') or {}
        pending = {
            name: value for name, value in changes.items()
            if not style_maps_agree({name: value}, {name: actual.get(name, '')})
        }
        if pending:
            missing.append({'selector': rule['selector'], 'style_changes': pending})
    return missing


@dataclass
class _Execution:
    service: object
    context: object
    args: dict
    latest_html: str
    calls: list = field(default_factory=list)
    successful_calls: list = field(default_factory=list)
    last_errors: list[str] = field(default_factory=list)
    initial_errors: list[str] = field(default_factory=list)
    last_error_tool: str | None = None
    tool_repair_counts: dict[str, int] = field(default_factory=dict)
    intermediate_html: str | None = None
    dispatch_lock: object = field(default_factory=asyncio.Lock)
    revision: int = 0
    tool_success_revision: dict[str, int] = field(default_factory=dict)
    tool_success_result: dict[str, dict] = field(default_factory=dict)


class HermesEditRuntime:
    """Only a live, confirmed job can dispatch tools; each success advances HTML."""

    def __init__(self):
        self._jobs = {}

    def register(self, job_id, service, context, args, initial_html=None, initial_errors=None):
        raw_args = args.model_dump() if isinstance(args, GenerateArgs) else dict(args or {})
        confirmed_requirements = raw_args.get(
            '_confirmed_requirements', raw_args.get('requirements', ''))
        confirmed_execution_plan = (
            raw_args.get('_confirmed_execution_plan')
            or raw_args.get('execution_plan') or raw_args.get('summary', '')
        )
        args = GenerateArgs.model_validate(raw_args).model_dump()
        args['_confirmed_requirements'] = confirmed_requirements
        args['_confirmed_execution_plan'] = confirmed_execution_plan
        source = initial_html if initial_html is not None else context.source
        state = _Execution(service, context, args, source)
        state.initial_errors = list(initial_errors or [])
        if state.initial_errors and not isinstance(getattr(context, 'initial_repair', None), dict):
            context.initial_repair = {'previous_errors': list(state.initial_errors)}
        self._jobs[job_id] = state

    def unregister(self, job_id):
        self._jobs.pop(job_id, None)

    def current_html(self, job_id):
        state = self._jobs.get(job_id)
        if state is None:
            raise ValueError('没有已确认的任务，工具不能执行。')
        return state.latest_html

    def tool_trace(self, job_id):
        state = self._jobs.get(job_id)
        return list(state.calls) if state else []

    def successful_tools(self, job_id):
        state = self._jobs.get(job_id)
        return list(state.successful_calls) if state else []

    def errors(self, job_id):
        state = self._jobs.get(job_id)
        return list(state.last_errors) if state else []

    def intermediate_html(self, job_id):
        state = self._jobs.get(job_id)
        return state.intermediate_html if state else None

    async def dispatch(self, job_id, tool_name, current_html=None):
        state = self._jobs.get(job_id)
        if state is None:
            raise ValueError('没有已确认的任务，工具不能执行。')
        async with state.dispatch_lock:
            return await self._dispatch_locked(state, tool_name, current_html)

    async def _dispatch_locked(self, state, tool_name, current_html=None):
        if tool_name not in EDIT_TOOL_NAMES or tool_name not in allowed_edit_tools(state.args):
            raise ValueError('该编辑工具不在本次确认范围内。')
        required_tools = allowed_edit_tools(state.args)
        content_tools = required_tools & {'generate', 'modify'}
        if 'reformat' in required_tools and content_tools:
            completed = set(state.successful_calls)
            if tool_name == 'reformat' and not content_tools.issubset(completed):
                raise ValueError('请先完成已确认的内容操作，再执行最后的排版。')
            if tool_name in content_tools and 'reformat' in completed:
                raise ValueError('整页排版已完成；不要再调用内容工具覆盖排版结果。')
        # Repeated calls against the same snapshot are idempotent. If another
        # tool changed HTML since this tool last succeeded, allow it to run
        # again so the Agent can satisfy a dependency such as reformat-after-copy.
        if state.tool_success_revision.get(tool_name) == state.revision:
            return dict(state.tool_success_result[tool_name])
        if current_html is None:
            current_html = state.latest_html
        if not isinstance(current_html, str) or current_html != state.latest_html:
            raise ValueError('输入 HTML 与当前任务快照不一致，工具没有执行。')
        from .service import MAX_AGENT_REPAIRS, RunContext
        if state.last_errors and tool_name != state.last_error_tool:
            raise ValueError('上一步 HTML 校验未通过；请先修复失败步骤，再继续后续编辑。')
        if state.last_errors and state.tool_repair_counts.get(tool_name, 0) >= MAX_AGENT_REPAIRS:
            raise ValueError('该编辑步骤已达到修复次数上限，请保留原内容并结束本任务。')

        stage_args = _stage_args(tool_name, state.args)
        source = state.latest_html
        saved_repair = getattr(state.context, 'last_repair', None)
        failed_repair = saved_repair if isinstance(saved_repair, dict) else {}
        retry_context = None
        if state.last_errors:
            retry_context = {
                'viewport_width': state.context.viewport_width,
                'responsive_widths': state.context.responsive_widths,
                'previous_errors': list(failed_repair.get('previous_errors') or state.last_errors),
            }
            if failed_repair.get('_soft_validation_attempted'):
                retry_context['_soft_validation_attempted'] = True
            failed_candidate = failed_repair.get('previous_candidate')
            if isinstance(failed_candidate, str) and failed_candidate.strip():
                retry_context['previous_candidate'] = failed_candidate
        elif not state.successful_calls:
            # A retry job starts with feedback from the previous job. That
            # feedback should guide the first authorized tool call; it is not
            # an error produced by the current tool step and must not block it.
            initial_repair = getattr(state.context, 'initial_repair', None)
            if isinstance(initial_repair, dict):
                retry_context = dict(initial_repair)
                retry_context.setdefault('viewport_width', state.context.viewport_width)
                retry_context.setdefault('responsive_widths', state.context.responsive_widths)
                if not retry_context.get('previous_errors') and state.initial_errors:
                    retry_context['previous_errors'] = list(state.initial_errors)
        stage_context = RunContext(
            source=source,
            emit=state.context.emit,
            authorized=stage_args,
            viewport_width=state.context.viewport_width,
            responsive_widths=state.context.responsive_widths,
            product_info=state.context.product_info,
            product_fields=state.context.product_fields,
            user_context=state.context.user_context,
            uploaded_images=state.context.uploaded_images,
            task_context=getattr(state.context, 'task_context', {}),
            agent_repair_count=state.context.agent_repair_count,
            single_pass=True,
            initial_repair=retry_context,
        )
        if state.last_errors:
            state.tool_repair_counts[tool_name] = state.tool_repair_counts.get(tool_name, 0) + 1
            state.last_errors = []
            state.last_error_tool = None
        state.calls.append(tool_name)
        try:
            await state.service.execute(stage_context, stage_args)
            if tool_name == 'reformat' and stage_context.candidate:
                confirmed_rules = _confirmed_style_rules(state.args)
                if confirmed_rules:
                    remapped_rules = _style_rules_after_relayout(
                        source, stage_context.candidate, confirmed_rules)
                    from .local_edit import apply_style_rules, check_rendered_styles
                    missing_rules = _style_rules_missing_from_candidate(
                        stage_context.candidate, remapped_rules)
                    candidate = (apply_style_rules(stage_context.candidate, missing_rules)
                                 if missing_rules else stage_context.candidate)
                    first_rule = remapped_rules[0] if len(remapped_rules) == 1 else None
                    await check_rendered_styles(
                        candidate,
                        first_rule['selector'] if first_rule else '',
                        first_rule['style_changes'] if first_rule else {},
                        state.context.viewport_width,
                        remapped_rules if len(remapped_rules) > 1 else None,
                    )
                    from .service import check_responsive_layout
                    await check_responsive_layout(
                        candidate,
                        [state.context.viewport_width, *state.context.responsive_widths],
                    )
                    stage_context.candidate = candidate
        except Exception as exc:
            stage_context.failure = stage_context.failure or str(exc) or '编辑工具执行失败。'
        finally:
            # Persist diagnostics and recovery material even when the stage
            # fails. Failed jobs previously lost both because these updates
            # happened only after a successful candidate was returned.
            state.context.trace.extend(stage_context.trace)
            if stage_context.validation_source:
                state.context.validation_source = stage_context.validation_source
            if isinstance(stage_context.report, dict):
                state.context.stage_reports[tool_name] = stage_context.report
            if stage_context.last_repair:
                state.context.last_repair = stage_context.last_repair
        if stage_context.failure or not stage_context.candidate:
            error = stage_context.failure or '工具没有返回有效 HTML。'
            state.last_errors = [error]
            state.last_error_tool = tool_name
            return {'status': 'error', 'html': source, 'error': error,
                    'trace': list(stage_context.trace)}
        state.latest_html = stage_context.candidate
        state.successful_calls.append(tool_name)
        state.revision += 1
        state.last_errors = []
        state.last_error_tool = None
        state.tool_success_revision[tool_name] = state.revision
        if tool_name == 'generate':
            state.intermediate_html = state.latest_html
        elif tool_name == 'modify' and state.args.get('task_type') == 'modify':
            state.intermediate_html = state.latest_html
        state.context.candidate = state.latest_html
        state.context.report = stage_context.report
        result = {'status': 'success', 'html': state.latest_html, 'error': '',
                  'trace': list(stage_context.trace)}
        state.tool_success_result[tool_name] = result
        return result
