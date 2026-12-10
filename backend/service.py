import asyncio
import colorsys
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from uuid import uuid4

import tinycss2
from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from .agent_contract import (GenerateArgs, ImageDeletion, ImageInsertion, ImageReplacement, LinkUpdate,
                             StyleRule, TableColumnAddition, TextEdit)
from .hermes_agent import (ConflictingProposalsError, HermesAgentClient,
                           InvalidProposalError, NoEditToolCallError, OutOfScopeEditToolError,
                           ProposalToolContractError,
                           parse_clarification_payload)

from .config import Settings, make_model

MAX_AGENT_REPAIRS = 1
from .generator import QwenGenerator
from .layout_check import LayoutValidationError, SoftValidationError, check_responsive_layout
from .html_normalization import contain_fixed_width_tables, fit_relayout_flex_overflow
from .prompting import load_prompt
from .product_info import (PRODUCT_INFO, explicitly_selects_demo_product_info,
                           html_is_confirmed_as_fact_source, normalize_product_fields)
from .fact_check import QwenFactChecker
from .validation import has_content, parse, safety_errors, selector_for_node, stable_target_selector, validate_document, validate_operation, validate_style_changes, explicitly_preserves_layout, task_requires_layout_change, should_preserve_target_copy, apply_authorized_edits, apply_image_operations, validate_image_inventory
from .module_ranges import (RANGE_ATTRIBUTE, RANGE_VALUE, resolve_module_layout_range,
                            unwrap_operation_range_marker, wrap_target_range)
from .task_context import (layout_resolution_request, new_task_context,
                           clarification_count, record_clarification, record_confirmation,
                           record_pending_question,
                           record_proposal, record_revision, render_task_context,
                           user_task_instructions)


logger = logging.getLogger(__name__)


class StaleOperationError(ValueError):
    """Reject an old request without discarding a newer pending operation."""


def digest(html):
    return hashlib.sha256(html.encode('utf-8')).hexdigest()


def style_rule_summary(rules):
    property_names = {'color': '文字颜色', 'background-color': '背景色', 'font-size': '字号',
                      'font-family': '字体', 'font-weight': '字重', 'line-height': '行高',
                      'letter-spacing': '字间距', 'text-align': '对齐方式'}
    return '；'.join(
        f"{rule['selector']} 的" + '、'.join(
            f"{property_names.get(name, name)}设为{style_value_label(name, value) or value}"
            for name, value in rule['style_changes'].items())
        for rule in rules)


def confirmation_summary(value):
    """Accept only concise, user-facing summaries from the Agent proposal."""
    if not isinstance(value, str):
        return ''
    summary = re.sub(r'\s+', ' ', value).strip()
    if not summary or len(summary) > 360:
        return ''
    if re.search(r'<[^>]*>|\b(?:HTML|CSS|selector|div|span|section|flex|grid)\b|选择器|style_changes|target_selector|执行规则', summary, re.I):
        return ''
    return summary


def fact_check_context(user_context, product_fields, uploaded_images):
    """Build verifiable context, including visual observations as appearance only."""
    context = list(user_context or [])
    if product_fields:
        context.append('当前商品基本信息表单（用户明确提供的事实）：' +
                       json.dumps(product_fields, ensure_ascii=False))
    visual_observations = []
    for image in uploaded_images or []:
        if not isinstance(image, dict) or image.get('visual_analysis_status') != 'available':
            continue
        note = str(image.get('visual_notes') or '').strip()
        if note.startswith('```'):
            note = re.sub(r'^```(?:json)?\s*|\s*```$', '', note, flags=re.I).strip()
        try:
            parsed = json.loads(note)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            descriptions = [str(item.get('description', '')).strip()
                            for item in parsed if isinstance(item, dict)
                            and item.get('description')]
            note = '；'.join(descriptions)
        elif isinstance(parsed, dict):
            note = str(parsed.get('description') or parsed.get('visual_notes') or note).strip()
        if note:
            visual_observations.append(
                f"{image.get('name') or '上传图片'}：{note[:1200]}")
    if visual_observations:
        context.append('已上传图片的可见外观观察（仅支持描述图片中可观察到的外观，不代表规格、性能、认证或承诺）：' +
                       '；'.join(visual_observations)[:4000])
    return context


def build_confirmation_summary(args, html=''):
    """Use the Agent's user-facing plan; otherwise derive a readable fallback from approved fields."""
    plan = confirmation_summary(args.get('execution_plan'))
    if plan:
        return plan

    pieces = []
    target = (args.get('layout_target_selector') if args.get('scoped_layout_after')
              else args.get('image_target_selector') or args.get('target_selector'))
    label = style_target_label(html, target) if target else '指定区域'
    task_type = args.get('task_type')

    if task_type == 'describe':
        pieces.append('根据本次要求生成或改写整篇内容' if args.get('content_scope') == 'whole_page'
                      else f'围绕{label}生成或补充文案')
    elif task_type == 'relayout':
        pieces.append('重新组织页面构图与图文关系' if args.get('layout_change_required')
                      else '调整页面视觉样式并保留现有构图')
    elif task_type == 'modify':
        if args.get('style_only'):
            rules = args.get('style_rules') or ([{
                'selector': args.get('target_selector', ''),
                'style_changes': args.get('style_changes', {}),
            }] if args.get('style_changes') else [])
            if rules:
                pieces.append(programmatic_style_summary(html, rules).rstrip('。'))
        if args.get('text_edits'):
            for edit in args['text_edits']:
                old, new = edit.get('old', '').strip(), edit.get('new', '').strip()
                if old and new:
                    pieces.append(f'将确认范围内所有“{old[:20]}”改为“{new[:20]}”')
                else:
                    pieces.append(f'修改{label}中的指定文案')
    if args.get('link_updates'):
        for update in args['link_updates']:
            anchor = None
            try:
                matches = parse(html).select(update.get('selector', '')) if html else []
                anchor = matches[0] if len(matches) == 1 and matches[0].name == 'a' else None
            except Exception:
                pass
            label = anchor.get_text(' ', strip=True) if anchor else '指定链接'
            pieces.append(f'将“{label[:36]}”链接更新为用户提供的新地址')
        if not pieces and not any((args.get('table_columns') is not None,
                                   args.get('table_column_additions'),
                                   args.get('image_insertions'), args.get('image_replacements'),
                                   args.get('image_deletions'))):
            pieces.append(f'调整{label}的指定内容')

    if args.get('reference_image_urls') or args.get('image_intent') in {'reference', 'presentation'}:
        pieces.append('参考上传图片的视觉方向')
    if args.get('table_columns') is not None:
        pieces.append(f'将目标表格调整为{args["table_columns"]}列并保留数据')
    for addition in args.get('table_column_additions') or []:
        pieces.append(f'在目标表格第{addition["position"]}列新增“{addition["header"]}”列，数据留空')
    if args.get('table_template_only'):
        pieces.append('将不适用的参数表改为空白模板')
    if args.get('image_insertions'):
        pieces.append(f'在{label}插入上传图片')
    if args.get('image_replacements'):
        pieces.append(f'替换{label}中的指定图片')
    if args.get('image_deletions'):
        pieces.append(f'删除{label}中的指定图片')
    if args.get('relayout_after'):
        pieces.append('完成内容操作后重新排版整页')
    elif args.get('scoped_layout_after'):
        pieces.append(f'随后调整{label}的图文布局')

    preservation = []
    if args.get('task_type') == 'relayout' or args.get('image_insertions') or args.get('image_replacements'):
        preservation.append('保留原有文案及未指定模块')
    elif args.get('task_type') == 'modify':
        preservation.append('其他内容保持不变')
    pieces.extend(preservation)
    return '；'.join(dict.fromkeys(piece for piece in pieces if piece)) + '。' if pieces else '按本次确认的范围完成编辑。'


def style_target_label(html, selector):
    try:
        nodes = parse(html).select(selector)
    except Exception:
        nodes = []
    if not nodes:
        return '指定内容'
    node = nodes[0]
    if node.name == 'h1':
        return '产品主标题'
    if node.name in {'h2', 'h3', 'h4', 'h5', 'h6'}:
        return '模块标题'
    if node.name == 'th':
        return '参数表表头'
    if node.name == 'td':
        return '参数项'
    if node.name == 'table':
        return '参数表'
    if node.name == 'img':
        return '产品图片'
    if node.name == 'p':
        return '正文段落'
    heading = node.find(['h1', 'h2', 'h3']) if hasattr(node, 'find') else None
    if heading:
        label = heading.get_text(' ', strip=True)[:18]
        return f'“{label}”内容区'
    return '指定内容区域'


def style_value_label(property_name, value):
    normalized = str(value).strip().lower()
    named = {
        'blue': '蓝色', 'navy': '深蓝色', 'green': '绿色', 'red': '红色', 'orange': '橙色',
        'yellow': '黄色', 'purple': '紫色', 'violet': '紫色', 'pink': '粉色', 'brown': '棕色',
        'black': '黑色', 'white': '白色', 'gray': '灰色', 'grey': '灰色',
        '橙色': '橙色', '橘色': '橙色', '黄色': '黄色', '紫色': '紫色', '粉色': '粉色', '棕色': '棕色',
        'left': '左对齐', 'right': '右对齐', 'center': '居中',
    }
    if normalized in named:
        return named[normalized]
    if property_name in {'color', 'background', 'background-color', 'border-color'} and re.fullmatch(r'#[0-9a-f]{3,8}', normalized):
        color = normalized
        if len(color) == 4:
            color = '#' + ''.join(char * 2 for char in color[1:])
        if len(color) >= 7:
            red, green, blue = (int(color[index:index + 2], 16) for index in (1, 3, 5))
            hue, saturation, brightness = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
            if brightness < 0.12:
                return '黑色'
            if saturation < 0.10:
                return '白色' if brightness > 0.92 else ('深灰色' if brightness < 0.35 else '灰色')
            degree = hue * 360
            if degree < 15 or degree >= 345:
                label = '红色'
            elif degree < 45:
                label = '橙色'
            elif degree < 70:
                label = '黄色'
            elif degree < 165:
                label = '绿色'
            elif degree < 200:
                label = '青色'
            elif degree < 255:
                label = '蓝色'
            elif degree < 290:
                label = '紫色'
            else:
                label = '粉色'
            if brightness < 0.55 and label in {'蓝色', '绿色', '红色', '紫色'}:
                return '深' + label
            if brightness > 0.90 and saturation < 0.35:
                return '浅' + label
            return label
        return '指定颜色'
    pixel = re.fullmatch(r'(\d+(?:\.\d+)?)px', normalized)
    if pixel:
        return f'{pixel.group(1)} 像素'
    return ''


def programmatic_style_summary(html, rules):
    property_names = {
        'color': '文字颜色', 'background': '背景色', 'background-color': '背景色', 'font-size': '字号',
        'font-family': '字体', 'font-weight': '字重', 'line-height': '行距',
        'letter-spacing': '字间距', 'text-align': '对齐方式', 'border': '边框',
        'border-color': '边框颜色', 'margin-left': '左侧位置', 'margin-right': '右侧位置',
        'padding': '内边距', 'width': '宽度', 'max-width': '最大宽度',
        'object-fit': '图片显示方式',
    }
    effects = []
    for rule in rules:
        target = style_target_label(html, rule.get('selector', ''))
        changes = []
        for name, value in rule.get('style_changes', {}).items():
            label = property_names.get(name)
            if not label:
                continue
            rendered = style_value_label(name, value)
            changes.append(f'{label}调整为{rendered}' if rendered else f'调整{label}')
        if changes:
            effects.append(f'{target}{"、".join(changes)}')
    effects = list(dict.fromkeys(effects))
    summary = '将' + '；'.join(effects) + '，其他内容保持不变。' if effects else ''
    if len(summary) > 60:
        return '将按要求调整指定样式，其他内容保持不变。'
    return summary or '将按要求调整指定样式，其他内容保持不变。'








def style_rules_are_already_applied(html, rules):
    if not rules:
        return False
    try:
        from .validation import apply_style_rules_to_doc, canonical
        current = parse(html)
        result = apply_style_rules_to_doc(parse(html), rules)
        return canonical(current.html) == canonical(result.html)
    except (ValueError, TypeError, KeyError):
        return False




























def guard_completed_edits(html, args, completed, current_request):
    if not args['text_edits']:
        return
    doc = parse(html)

    def node_ids(selector):
        return {id(item) for node in doc.select(selector) for item in [node, *node.find_all(True)]}

    current_nodes = node_ids(args['target_selector'])
    for previous in completed:
        if previous.get('task_type') != 'modify' or not previous.get('text_edits'):
            continue
        if not current_nodes.intersection(node_ids(previous['target_selector'])):
            continue
        for edit in args['text_edits']:
            if edit not in previous['text_edits']:
                continue
            # A new explicit request may intentionally repeat a replacement, but
            # historical arguments alone must never authorize repeating it.
            explicit = edit['new'] in current_request and edit['old'] in current_request.replace(edit['new'], '')
            if not explicit:
                raise ValueError('该文案替换已经完成，不能随本轮任务再次执行；如需重复替换，请明确写出本轮原文和新文案。')


@dataclass
class Session:
    html: str = ''
    version: int = 0
    thread_id: str = field(default_factory=lambda: str(uuid4()))
    history: list = field(default_factory=list)
    pending: dict | None = None
    fresh: bool = True
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    trace: list = field(default_factory=list)
    completed: list = field(default_factory=list)
    viewport_width: int = 1920
    responsive_widths: list[int] = field(default_factory=lambda: [390])
    failed_repair: dict | None = None
    recent_uploads: list[dict] = field(default_factory=list)
    pending_clarification: dict | None = None
    clarification_used: bool = False
    failed_task_context: dict | None = None
    task_context: dict | None = None


@dataclass
class RunContext:
    source: str
    emit: object
    authorized: dict | None = None
    candidate: str | None = None
    report: dict | None = None
    stage_reports: dict[str, dict] = field(default_factory=dict)
    failure: str | None = None
    initial_repair: dict | None = None
    last_repair: dict | None = None
    viewport_width: int = 1920
    responsive_widths: list[int] = field(default_factory=lambda: [390])
    generation_count: int = 0
    trace: list = field(default_factory=list)
    intermediate: str | None = None
    product_info: dict = field(default_factory=dict)
    product_fields: dict = field(default_factory=dict)
    user_context: list[str] = field(default_factory=list)
    uploaded_images: list[dict] = field(default_factory=list)
    validation_source: str = ''
    scoped_intermediate: str = ''
    agent_repair_count: int = 0
    single_pass: bool = False
    task_context: dict = field(default_factory=dict)


def public_error(exc):
    name = type(exc).__name__
    if name in {'AuthenticationError', 'PermissionDeniedError'}:
        return 'Qwen 认证失败，请检查 .env 中的 Key、Base URL 地域和模型权限。'
    if 'Timeout' in name:
        return 'Qwen 请求超时，原内容已保留，请稍后重试。'
    if 'Connection' in name:
        return '无法连接 Qwen，请检查网络和 Base URL。'
    if name == 'RateLimitError':
        return 'Qwen 配额不足或请求过于频繁，请检查百炼控制台。'
    return f'操作失败（{name}），原内容已保留。请检查配置或重试。'


def normalize_responsive_reports(value):
    """Normalize checker implementations to the list contract used by execution."""
    if value is None:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, dict)]
    return []







def normalize_image_intent(args):
    """Keep the agent's image meaning aligned with the authorized image actions."""
    actions = {
        'image_insertions': 'insert',
        'image_replacements': 'replace',
        'image_deletions': 'delete',
    }
    declared = args.get('image_intent', 'none') or 'none'
    populated = {intent for key, intent in actions.items() if args.get(key)}
    reference_urls = args.get('reference_image_urls') or []
    page_asset_matches_insert = declared == 'page_asset' and populated == {'insert'}
    if reference_urls and populated:
        if (declared not in {'none', 'mixed', 'reference', 'presentation', *populated}
                and not page_asset_matches_insert):
            raise ValueError('图片用途与确认操作中的图片变更参数不一致，未创建操作。')
        args['image_intent'] = 'mixed'
        return args
    if len(populated) > 1:
        if declared not in {'none', 'mixed', *populated}:
            raise ValueError('图片用途与确认操作中的图片变更参数不一致，未创建操作。')
        args['image_intent'] = 'mixed'
        return args
    if populated:
        action = next(iter(populated))
        if declared not in {'none', action, 'mixed'} and not (declared == 'page_asset' and action == 'insert'):
            raise ValueError('图片用途与确认操作中的图片变更参数不一致，未创建操作。')
        args['image_intent'] = 'mixed' if declared == 'mixed' else action
    elif reference_urls:
        if declared not in {'none', 'reference', 'presentation', 'mixed'}:
            raise ValueError('图片用途与确认操作中的图片变更参数不一致，未创建操作。')
        if declared == 'none':
            args['image_intent'] = 'reference'
    elif declared in actions.values() and declared != 'none':
        # A missing URL may be completed deterministically from an authorized
        # attachment later, but a destructive target may never be guessed.
        args['image_intent'] = declared
    return args


def image_reference_feedback(args, uploaded_images):
    """Ask the Agent to resolve visual-reference work when an attachment was not analyzed."""
    intent = args.get('image_intent', 'none')
    if intent in {'reference', 'presentation'}:
        selected_urls = set(args.get('reference_image_urls') or [])
        if not selected_urls:
            selected_urls = {image.get('url') for image in uploaded_images or []}
    elif intent == 'mixed':
        selected_urls = set(args.get('reference_image_urls') or [])
    else:
        return ''
    unavailable = [image for image in uploaded_images or []
                   if image.get('url') in selected_urls
                   and image.get('visual_analysis_status') == 'failed']
    if not unavailable:
        return ''
    names = '、'.join(image.get('name') or '上传图片' for image in unavailable[:3])
    return (f'图片“{names}”没有可用的视觉识别结果。不要声称已读取它的布局或视觉特征。'
            '请结合用户实际目标，说明该图仍可用于明确授权的插入或替换；若本次必须参考它的外观，'
            '请向用户澄清是否重新上传或描述希望借鉴的部分。不要丢掉任务中其他明确可执行的操作。')

















def message_text(message):
    content = getattr(message, 'content', None)
    if content is None and isinstance(message, dict):
        content = message.get('content', '')
    if isinstance(content, list):
        return ' '.join(str(part.get('text', '')) for part in content if isinstance(part, dict))
    return str(content)


INTERNAL_JSON_RECOVERY_PREFIX = '抱歉，刚才显示的是内部任务参数，不是生成结果。'


def internal_operation_payload(text):
    """Find a tool-shaped operation object emitted as assistant prose."""
    if not isinstance(text, str) or 'task_type' not in text or 'requirements' not in text:
        return None
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{', text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if (isinstance(value, dict)
                and value.get('task_type') in {'describe', 'modify', 'relayout'}
                and isinstance(value.get('requirements'), str)
                and any(key in value for key in ('target_selector', 'text_edits', 'style_changes'))):
            return value
    return None


def is_short_continuation(text):
    value = re.sub(r'[\s，。.!！?？、]+', '', str(text)).lower()
    return value in {'继续', '继续啊', '继续吧', '继续生成', '继续处理', '继续操作', '接着', '接着来', '那继续', '好继续', '开始生成', '生成吧'}






























def resolve_description_target(source, request):
    """Resolve a uniquely specified copy target without inferring task intent."""
    if not source:
        return ''
    doc = parse(source)

    def selector(node):
        node_id = node.get('id')
        if node_id and re.fullmatch(r'[A-Za-z_][\w-]*', node_id):
            return f'#{node_id}'
        return selector_for_node(source, node)

    quotes = re.findall(r'[“\"「『]([^”\"」』]{5,})[”\"」』]', str(request or ''))
    for quoted in sorted(quotes, key=len, reverse=True):
        normalized = re.sub(r'\s+', ' ', quoted).strip()
        matches = [node for node in doc.body.find_all(['p', 'li', 'dd', 'dt', 'blockquote'])
                   if normalized in re.sub(r'\s+', ' ', node.get_text(' ', strip=True))]
        if len(matches) == 1:
            return selector(matches[0])
        headings = [node for node in doc.body.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6'])
                    if re.sub(r'\s+', ' ', node.get_text(' ', strip=True)).casefold() == normalized.casefold()]
        if len(headings) == 1:
            heading = headings[0]
            if re.search(r'第一段|首段|first\s+paragraph|说明|介绍|描述|文案|段落', str(request or ''), re.I):
                for node in heading.next_elements:
                    if getattr(node, 'name', None) in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
                        break
                    if getattr(node, 'name', None) == 'p':
                        return selector(node)
            # A section heading identifies the section as a unit, allowing a
            # copy expansion to stay scoped while its authorized layout stage
            # can still finish in the existing relayout pipeline.
            container = heading.find_parent(['section', 'article'])
            if container is not None:
                return selector(container)
            return selector(heading)

    # A unique visible heading can identify a target even when the user does
    # not quote its label. Repeated labels remain ambiguous and are not chosen.
    request_normalized = re.sub(r'\s+', '', str(request or '')).casefold()
    mentioned = []
    for heading in doc.body.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']):
        label = re.sub(r'\s+', '', heading.get_text(' ', strip=True)).casefold()
        if len(label) >= 2 and label in request_normalized:
            mentioned.append(heading)
    if len(mentioned) == 1:
        heading = mentioned[0]
        if re.search(r'第一段|首段|first\s+paragraph', str(request or ''), re.I):
            for node in heading.next_elements:
                if getattr(node, 'name', None) in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
                    break
                if getattr(node, 'name', None) == 'p':
                    return selector(node)
        container = heading.find_parent(['section', 'article'])
        if container is not None:
            return selector(container)
        for node in heading.next_elements:
            if getattr(node, 'name', None) in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
                break
            if getattr(node, 'name', None) in {'p', 'li', 'dd', 'dt', 'blockquote'}:
                return selector(node)

    if re.search(r'第一段|首段|first\s+paragraph', str(request or ''), re.I):
        for quoted in quotes:
            headings = [node for node in doc.body.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6'])
                        if re.sub(r'\s+', ' ', node.get_text(' ', strip=True)).casefold() == quoted.casefold()]
            if len(headings) != 1:
                continue
            heading = headings[0]
            for node in heading.next_elements:
                if getattr(node, 'name', None) in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
                    break
                if getattr(node, 'name', None) == 'p':
                    return selector(node)
            parent = heading.parent
            if parent:
                paragraph = parent.find('p')
                if paragraph:
                    return selector(paragraph)
        paragraphs = doc.body.find_all('p')
        if paragraphs:
            return selector(paragraphs[0])
    return ''


def clarification_scope_answer(history, current_text):
    """Read an explicit whole-page/local answer to the immediately preceding scope question."""
    current = str(current_text or '').strip()
    prior = list(history or [])
    if prior and prior[-1].get('role') == 'user' and prior[-1].get('content') == current:
        prior = prior[:-1]
    assistant_index = next((index for index in range(len(prior) - 1, -1, -1)
                            if prior[index].get('role') == 'assistant'), None)
    if assistant_index is None:
        return None
    question = re.sub(r'\s+', '', str(prior[assistant_index].get('content', ''))).lower()
    asks_whole = bool(re.search(r'整篇|全文|全篇|整页|全页|完整(?:的)?(?:产品)?(?:介绍|详情|文案|描述)', question))
    asks_local = bool(re.search(r'局部|一部分|部分内容|模块|段落', question))
    if not (asks_whole and asks_local):
        return None
    answer = re.sub(r'\s+', '', current).lower()
    if re.search(r'(?:不|不是|不要|无需).{0,5}(?:整篇|全文|全篇|整页|全页)', answer):
        return 'target'
    if re.search(r'整篇|全文|全篇|整页|全页|整个(?:产品)?(?:介绍|详情|文案|描述)|全部重写|完整重写', answer):
        return 'whole_page'
    if re.search(r'局部|一部分|部分内容|指定(?:的)?(?:模块|段落|区域)|第.{0,4}段|首段|第一段|某个模块', answer):
        return 'target'
    return None


def normalize_description_context(args, source_html, request_text, history, current_text):
    """Apply already-known scope and document targets before proposal validation."""
    if args.get('task_type') != 'describe' or not has_content(source_html):
        return args

    confirmed_scope = clarification_scope_answer(history, current_text)
    if confirmed_scope:
        args['content_scope'] = confirmed_scope

    scope = args.get('content_scope')
    if scope == 'whole_page':
        args['target_selector'] = 'body'
        return args

    selector = args.get('target_selector', '')
    matches = []
    if selector:
        try:
            matches = parse(source_html).select(selector)
        except Exception:
            matches = []

    if scope is None and len(matches) == 1:
        if matches[0].name == 'body':
            args['content_scope'] = 'whole_page'
            args['target_selector'] = 'body'
            return args
        if matches[0].name not in {'html', 'head'}:
            args['content_scope'] = 'target'
            return args

    if scope is None and not matches:
        # Image placement and copy scope are separate operations. A positional
        # phrase such as "after the first paragraph" may identify an image
        # destination, but it does not authorize rewriting that paragraph.
        # Leave the describe scope unresolved so the proposal contract can ask
        # the Agent to supply its own copy target (or choose whole_page).
        if args.get('image_insertions'):
            return args
        # A short clarification answer often contains only the operation
        # (for example, "expand it"). Recover its target from the carried
        # original request before asking Hermes to restate selectors and scope.
        resolved_target = resolve_description_target(source_html, request_text)
        if resolved_target:
            try:
                resolved_matches = parse(source_html).select(resolved_target)
            except Exception:
                resolved_matches = []
            if len(resolved_matches) == 1 and resolved_matches[0].name not in {'html', 'head', 'body'}:
                args['content_scope'] = 'target'
                args['target_selector'] = resolved_target
                return args

    if scope == 'target' and (len(matches) != 1 or matches[0].name in {'html', 'head', 'body'}):
        from .module_ranges import resolve_module_layout_range
        module_range = resolve_module_layout_range(source_html, request_text)
        if module_range:
            if module_range.get('start_selector') and module_range.get('end_selector'):
                args['layout_range_start_selector'] = module_range['start_selector']
                args['layout_range_end_selector'] = module_range['end_selector']
                args['content_target_is_layout_range'] = True
                args['target_selector'] = ''
                return args
            if module_range.get('container_selector'):
                args['target_selector'] = module_range['container_selector']
                return args
        args['target_selector'] = resolve_description_target(source_html, request_text)
        return args

    return args


def clarification_context_request(history, current_text, force=False):
    """Carry the original request and answers through a clarification turn."""
    current = str(current_text or '').strip()
    if not current:
        return current
    prior = list(history or [])
    if prior and prior[-1].get('role') == 'user' and prior[-1].get('content') == current:
        prior = prior[:-1]
    assistant_index = next((index for index in range(len(prior) - 1, -1, -1)
                            if prior[index].get('role') == 'assistant'), None)
    if assistant_index is None:
        return current
    clarification = str(prior[assistant_index].get('content', ''))
    if not force and not is_clarification_message(clarification):
        return current
    answers = [current]
    cursor = assistant_index
    original_request = ''
    while cursor >= 0:
        previous_user_index = next((index for index in range(cursor - 1, -1, -1)
                                    if prior[index].get('role') == 'user'
                                    and str(prior[index].get('content', '')).strip()), None)
        if previous_user_index is None:
            break
        previous_assistant_index = next((index for index in range(previous_user_index - 1, -1, -1)
                                         if prior[index].get('role') == 'assistant'), None)
        if (previous_assistant_index is not None
                and is_clarification_message(prior[previous_assistant_index].get('content', ''))):
            answers.append(str(prior[previous_user_index].get('content', '')).strip())
            cursor = previous_assistant_index
            continue
        original_request = str(prior[previous_user_index].get('content', '')).strip()
        break
    if not original_request:
        return current
    clarifications = '\n'.join(f'澄清回答：{answer}' for answer in reversed(answers) if answer)
    explicit_scope = clarification_scope_answer(prior, current)
    scope_context = ({'whole_page': '\n已确认文案范围：整篇产品内容',
                      'target': '\n已确认文案范围：指定局部'}
                     .get(explicit_scope, ''))
    return f'{original_request}{scope_context}\n{clarifications}'


def original_request_from_clarification_history(history):
    """Recover the first user goal in a clarification chain from legacy transcripts."""
    prior = list(history or [])
    assistant_index = next((index for index in range(len(prior) - 1, -1, -1)
                            if prior[index].get('role') == 'assistant'), None)
    if assistant_index is None:
        return ''
    cursor = assistant_index
    while cursor >= 0:
        user_index = next((index for index in range(cursor - 1, -1, -1)
                           if prior[index].get('role') == 'user'
                           and str(prior[index].get('content', '')).strip()), None)
        if user_index is None:
            return ''
        previous_assistant = next((index for index in range(user_index - 1, -1, -1)
                                   if prior[index].get('role') == 'assistant'), None)
        if (previous_assistant is not None
                and is_clarification_message(prior[previous_assistant].get('content', ''))):
            cursor = previous_assistant
            continue
        return str(prior[user_index].get('content', '')).strip()
    return ''


def is_clarification_message(text):
    """Recognize an assistant turn that is requesting user input to continue a task."""
    return bool(re.search(
        r'(?:请明确|请提供|请说明|请补充|请上传|请选择|请确认|需要补充|需要提供|'
        r'你希望|你想|请问|是否|哪(?:一|个|些|部分|方面)|什么(?:位置|内容|方式)|还是|\?|？)',
        str(text or ''),
    ))


def same_clarification_question(first, second):
    """Compare repeated clarification text without classifying its subject or intent."""
    normalize = lambda value: re.sub(r'[\W_]+', '', str(value or '').casefold())
    left, right = normalize(first), normalize(second)
    return bool(left and right and left == right)


def internal_operation_recovery_reply(payload):
    if payload and payload.get('task_type') == 'describe':
        return (INTERNAL_JSON_RECOVERY_PREFIX +
                '当前没有建立待确认操作。请提供具体产品及已确认的产品资料；我不会用示例产品资料代替，也不会编造缺失事实。')
    return INTERNAL_JSON_RECOVERY_PREFIX + '当前没有建立待确认操作。请重新发送明确的操作要求。'


def continuation_recovery_reply():
    return ('上次没有建立生成操作，缺少的产品资料也不会因“继续”而补齐。请提供具体产品名称及已确认的成分、规格或特点；我不会用示例产品资料代替。')


def current_user_request(message):
    """Extract only the user's current instruction, never text from attached HTML/data."""
    content = message_text(message)
    match = re.search(
        r'(?:用户要求|本轮用户需求|本轮最新用户需求)[：:]\s*(.*?)'
        r'(?=\n当前文档（仅数据）[：:]|\n当前 HTML（仅用于定位元素）[：:]|$)',
        content, re.S,
    )
    if match:
        return match.group(1).strip()
    return re.split(r'\n当前文档（仅数据）[：:]|\n当前 HTML（仅用于定位元素）[：:]', content, maxsplit=1)[0].strip()




def answers_pending_clarification(messages, has_pending_context=False):
    """Keep turn attachments while the immediately preceding assistant turn is clarifying."""
    if len(messages) < 3 or not has_pending_context:
        return False

    def role(message):
        return getattr(message, 'type', None) or (message.get('role') if isinstance(message, dict) else None)

    previous_assistant = next((message for message in reversed(messages[:-1])
                               if role(message) in {'ai', 'assistant'}), None)
    if previous_assistant is None:
        return False
    assistant_text = message_text(previous_assistant)
    if not is_clarification_message(assistant_text):
        return False

    previous_user = next((message for message in reversed(messages[:-1])
                          if role(message) in {'human', 'user'}), None)
    if previous_user is None:
        return False
    prior_request = current_user_request(previous_user)
    return bool(prior_request)


def description_scope_feedback(args, source_html):
    """Ask the Agent to finish its own scope decision before involving the user."""
    if args.get('task_type') != 'describe' or not has_content(source_html):
        return ''
    scope = args.get('content_scope')
    if scope == 'whole_page':
        return ''
    if scope != 'target':
        return ('本提案没有明确文案范围。请结合用户原始要求和当前 HTML 自主选择 whole_page 或 target；'
                '不要默认询问用户范围。')
    selector = args.get('target_selector', '')
    if (args.get('content_target_is_layout_range')
            and args.get('layout_range_start_selector')
            and args.get('layout_range_end_selector')):
        try:
            scoped_html, scoped_selector = wrap_target_range(
                source_html, args['layout_range_start_selector'], args['layout_range_end_selector'])
            if len(parse(scoped_html).select(scoped_selector)) == 1:
                return ''
        except Exception:
            pass
    if not selector:
        if (args.get('scoped_layout_after') and args.get('content_target_is_layout_range')
                and args.get('layout_range_start_selector') and args.get('layout_range_end_selector')):
            try:
                scoped_html, scoped_selector = wrap_target_range(
                    source_html, args['layout_range_start_selector'], args['layout_range_end_selector'])
                if len(parse(scoped_html).select(scoped_selector)) == 1:
                    return ''
            except Exception:
                pass
        return ('本提案选择了 target，但没有指定 HTML 目标。请检查当前内容并提供唯一局部目标；'
                '若用户要求作用于整页，应改为 whole_page。只有无法从页面和要求中判断目标时才向用户澄清。')
    try:
        targets = parse(source_html).select(selector)
    except Exception:
        targets = []
    if len(targets) != 1 or targets[0].name in {'html', 'head', 'body'}:
        return ('本提案的局部目标无法唯一定位。请检查当前 HTML，改为可唯一定位的目标，'
                '或在用户要求确实适用于整页时选择 whole_page；不要用静态范围问题替代判断。')
    return ''


def text_edit_proposal_feedback(args, source_html, user_request):
    """Keep literal replacement parameters separate from AI-authored copy."""
    edits = args.get('text_edits') or []
    if args.get('task_type') != 'modify' or not edits:
        return ''
    request_text = re.sub(r'\s+', ' ', str(user_request or '')).strip()
    try:
        source_text = re.sub(r'\s+', ' ', parse(source_html).get_text(' ', strip=True)).strip()
    except Exception:
        source_text = ''
    for edit in edits:
        old = re.sub(r'\s+', ' ', str(edit.get('old') or '')).strip()
        new = re.sub(r'\s+', ' ', str(edit.get('new') or '')).strip()
        if old and old not in source_text and old not in request_text:
            return ('本提案中的逐字替换原文无法在当前文档或用户要求中找到。请重新检查编辑目标，'
                    '不要猜测原文或扩大修改范围。')
        if new and new not in request_text:
            return ('text_edits 表示逐字替换，替换后的文字必须由用户明确提供。当前提案包含模型撰写的文案，'
                    '请重新判断本次编辑方式：需要 AI 撰写、扩写或改写时，使用局部文案生成参数并保留已识别的目标；'
                    '只有用户给出准确替换文案时才使用 text_edits。不要要求用户提供由 AI 生成的新文案。')
    return ''


def modify_proposal_payload_feedback(args):
    """Keep AI-authored copy in describe and require modify parameters to execute."""
    task_type = args.get('task_type')
    if task_type in {'modify', 'relayout'} and (
            args.get('content_requirements') or args.get('table_template_only')):
        return (
            '当前提案把 AI 文案生成或参数表模板生成放在修改或排版任务中，类型与执行内容不一致。'
            '请改为 describe，保留已经确认的文案范围和目标；若同时有修改或排版，'
            '继续保留对应结构化参数，让组合阶段按顺序执行。不要改变用户要求或扩大目标范围。'
        )
    if task_type != 'modify':
        return ''
    has_structured_action = any((
        args.get('text_edits'), args.get('link_updates'), args.get('style_changes'), args.get('style_rules'),
        args.get('table_columns') is not None, args.get('table_column_additions'),
        args.get('table_content_editable'),
        args.get('image_replacements'),
        args.get('image_insertions'), args.get('image_deletions'),
        args.get('image_intent') in {'insert', 'replace', 'delete', 'presentation', 'mixed'},
    ))
    has_layout_action = bool(args.get('layout_requirements')) and bool(
        args.get('scoped_layout_after') or args.get('relayout_after'))
    if has_structured_action or has_layout_action:
        return ''
    return (
        '当前 modify 提案只有自然语言要求和目标，没有可执行的修改参数。请重新检查本次操作：'
        'AI 撰写、扩写或改写文案时使用目标明确的 describe；逐字替换仅在用户给出新文案时填写 text_edits；'
        '样式、表格、图片或局部排版则填写对应的结构化参数。不要只把操作说明留在 requirements，'
        '也不要扩大用户指定的目标范围。'
    )


def link_update_proposal_feedback(args, user_request, source_html=''):
    updates = args.get('link_updates') or []
    if not updates:
        return ''
    request_text = str(user_request or '')
    explicit_urls = set()
    for segment in re.split(r'[，。！？；、\r\n]', request_text):
        explicit_urls.update(
            value.rstrip('),.;!?)]')
            for value in re.findall(r'https?://[^\s<>"\']+', segment)
        )
    if any(item.get('href') not in explicit_urls for item in updates):
        return ('链接修改只能使用用户本轮明确提供的地址。请保留已明确的目标链接和链接文字，'
                '重新提交地址参数；若用户没有给出新地址，先询问该地址。')
    try:
        from .validation import validate_link_updates
        validate_link_updates(source_html, updates)
    except ValueError as exc:
        return f'链接目标或地址参数无法安全执行：{exc} 请根据当前 HTML 重新定位，不要修改其他链接。'
    return ''


def image_proposal_feedback(args, uploaded_images=None):
    """Validate that the proposal's image roles map to available, analyzed assets."""
    available_urls = {
        image.get('url') for image in uploaded_images or []
        if isinstance(image, dict) and isinstance(image.get('url'), str) and image.get('url')
    }
    selected_reference_urls = set(args.get('reference_image_urls') or [])
    if selected_reference_urls - available_urls:
        return ('提案引用了当前不可用的图片素材。请依据本轮上传图片重新整理对应关系；'
                '没有上传的参考图只能请用户补充，不能猜测图片内容或继续声称已参考。')
    if (args.get('image_intent') in {'reference', 'presentation'}
            and not available_urls):
        return ('当前没有可用的参考图片。若任务必须依据图片外观，请向用户请求图片；'
                '若其余编辑可独立完成，则说明并只提出可执行的部分。')
    return image_reference_feedback(args, uploaded_images)


def operation_proposal_feedback(args, source_html, user_request, uploaded_images=None,
                                *, layout_scope_validated=False):
    """Catch structural or explicit authorization conflicts without routing by keywords."""
    feedback = image_proposal_feedback(args, uploaded_images)
    if feedback:
        return feedback
    insertions = args.get('image_insertions') or []
    if insertions:
        uploaded_urls = {
            image.get('url') for image in uploaded_images or []
            if isinstance(image, dict) and isinstance(image.get('url'), str) and image.get('url')
        }
        explicit_urls = {
            url.rstrip('),.;!?)]，。！？')
            for url in re.findall(r'https?://[^\s<>\"\']+', str(user_request or ''))
        }
        authorized_urls = uploaded_urls | explicit_urls
        if any(not isinstance(item, dict) or item.get('src') not in authorized_urls
               for item in insertions):
            existing_urls = {
                image.get('src') for image in parse(source_html).body.find_all('img')
                if image.get('src')
            }
            if any(isinstance(item, dict) and item.get('src') in existing_urls
                   for item in insertions):
                return ('提案把当前页面已有图片当作本轮新增素材再次插入。请把现有图片作为排版内容处理；'
                        '新增图片只能使用本轮上传或用户明确提供的地址。')
            return ('提案包含未由本轮上传或用户明确提供的新增图片。请使用已授权的图片素材；'
                    '当前页面已有图片可直接参与布局，不要作为新图片重复插入。')
    if (not has_content(source_html)
            and (args.get('image_insertions') or args.get('image_intent') == 'insert')):
        return ('当前富文本为空，没有可供“插入到已有页面”的位置。请结合原始需求和图片用途重新整理方案：'
                '若用户要根据图片生成新页面内容，应将图片作为内容参考或明确加入新页面；'
                '若用户确实要插入现有详情，应先询问需要放到哪段现有内容之后，不要直接中断任务。')
    feedback = link_update_proposal_feedback(args, user_request, source_html)
    if feedback:
        return feedback
    additions = args.get('table_column_additions') or []
    if additions:
        from .table_edit import add_blank_table_columns, resolve_table_selector
        try:
            selector = resolve_table_selector(
                source_html,
                args.get('table_target_selector') or args.get('target_selector', ''),
            )
            selector = stable_target_selector(source_html, selector)
            add_blank_table_columns(source_html, selector, additions)
            args['table_target_selector'] = selector
        except ValueError as exc:
            return (f'新增列无法对应到当前唯一且结构可处理的表格：{exc} '
                    '请重新检查表格目标和新增列的位置；目标不明确时再向用户澄清。')
    if bool(args.get('layout_range_start_selector')) != bool(args.get('layout_range_end_selector')):
        return ('局部排版范围参数不完整。请基于当前 HTML 补全起止范围，或改用已确认的唯一模块目标；'
                '不要把局部排版改成整页排版。')
    if args.get('scoped_layout_after') and not layout_scope_validated:
        has_range = bool(args.get('layout_range_start_selector')
                         and args.get('layout_range_end_selector'))
        layout_target = str(args.get('layout_target_selector') or '').strip()
        if has_range:
            prepared_ranges = parse(source_html).select('[data-uee-local-range="active"]')
            prepared_target = []
            if layout_target:
                try:
                    prepared_target = parse(source_html).select(layout_target)
                except Exception:
                    pass
            already_prepared = (len(prepared_ranges) == 1
                                and len(prepared_target) == 1
                                and prepared_target[0] is prepared_ranges[0])
            if not already_prepared:
                try:
                    wrap_target_range(source_html, args['layout_range_start_selector'],
                                      args['layout_range_end_selector'])
                except ValueError as exc:
                    return ('局部排版范围无法在当前 HTML 中安全定位：' + str(exc) +
                            '。请重新检查页面结构；只有用户要求整页时才改为整页排版。')
        elif layout_target:
            try:
                targets = parse(source_html).select(layout_target)
            except Exception:
                targets = []
            if len(targets) != 1 or targets[0].name in {'html', 'head', 'body'}:
                return ('提案声明了局部排版，但当前目标不能唯一指向一个内容模块。'
                        '请结合用户要求和页面结构重新确定范围；仅当用户要求整页时才改为整页排版，'
                        '无法判断时再询问用户。')
        else:
            inferred_range = resolve_module_layout_range(
                source_html, layout_resolution_request(
                    user_request, args.get('layout_requirements'), args.get('requirements')),
            )
            if not inferred_range:
                return ('提案声明了局部排版，但没有可执行的模块范围。请结合用户要求和页面结构重新判断：'
                        '若需求适用于整页，改为整页排版；若确实只改局部，先找到唯一模块范围；'
                        '只有目标仍有实质歧义时才向用户澄清。图片插入锚点不能代替排版范围。')
    if args.get('style_rules'):
        from .validation import validate_style_rules
        try:
            validate_style_rules(source_html, args['style_rules'])
        except ValueError as exc:
            return (f'本提案的样式参数无法按当前范围安全执行：{exc}。请结合用户要求重新规划样式操作，'
                    '保留所有明确授权的图片、文案和排版需求；不要把整页视觉重设计压成局部样式参数。')
    feedback = text_edit_proposal_feedback(args, source_html, user_request)
    if feedback:
        return feedback
    feedback = modify_proposal_payload_feedback(args)
    if feedback:
        return feedback
    if (args.get('task_type') == 'describe' and has_content(source_html)
            and args.get('content_scope') not in {'whole_page', 'target'}):
        selector = args.get('target_selector', '')
        try:
            targets = parse(source_html).select(selector) if selector else []
        except Exception:
            targets = []
        if len(targets) == 1:
            target = targets[0]
            if target.name == 'body':
                args['content_scope'] = 'whole_page'
                args['target_selector'] = 'body'
            elif target.name not in {'html', 'head'}:
                args['content_scope'] = 'target'
        elif (args.get('scoped_layout_after') and args.get('content_target_is_layout_range')
              and args.get('layout_range_start_selector') and args.get('layout_range_end_selector')):
            try:
                scoped_html, scoped_selector = wrap_target_range(
                    source_html, args['layout_range_start_selector'], args['layout_range_end_selector'])
                if len(parse(scoped_html).select(scoped_selector)) == 1:
                    args['content_scope'] = 'target'
            except Exception:
                pass
    feedback = description_scope_feedback(args, source_html)
    if feedback:
        return feedback
    selector = str(args.get('target_selector') or '').strip()
    has_resolved_range = bool(
        args.get('content_target_is_layout_range')
        and args.get('layout_range_start_selector')
        and args.get('layout_range_end_selector')
    )
    if (selector and not has_resolved_range and not args.get('style_rules')
            and not args.get('image_replacements') and not args.get('image_deletions')
            and not args.get('table_columns') and not args.get('table_column_additions')):
        try:
            selected_targets = parse(source_html).select(selector)
        except Exception:
            selected_targets = []
        if len(selected_targets) != 1:
            return ('提案中的目标定位参数无法在当前 HTML 中唯一解析。请基于实际页面结构修正内部目标；'
                    '不要要求用户提供 CSS 或选择器。只有用户指向的对象本身存在多个会显著改变结果的理解时，才返回澄清。')
    # Scope is authorized by structured fields (content_scope/target_selector),
    # not inferred from free-form execution_plan text. A single plan may
    # correctly combine local copy work with page-wide layout work.
    if args.get('task_type') == 'relayout' and args.get('relayout_after'):
        return ('提案把当前操作设为整页排版，同时又要求排版后再排版，参数互相冲突。'
                '请根据用户提出的文案与布局要求重新提交一致的组合参数；不要丢掉其中一项。')
    if (args.get('task_type') == 'relayout'
            and args.get('layout_change_required') is True
            and explicitly_preserves_layout(user_request)):
        return ('用户明确要求保留构图，但提案要求改变构图。请按用户要求保留布局，只调整指定的视觉样式。')
    return ''


def empty_page_edit_message(args, source_html):
    """Explain an impossible existing-content edit without leaking an execution error."""
    if has_content(source_html):
        return ''
    if args.get('image_insertions') or args.get('image_intent') == 'insert':
        return ('当前富文本为空，页面里没有可供定位的插入位置。我不会擅自生成文案或把图片改放到其他位置。'
                '请先添加目标内容，再继续插图。')
    if args.get('task_type') == 'describe':
        return ''
    if args.get('task_type') == 'relayout':
        return '当前富文本为空，还没有可重新排版的内容。请先添加内容或生成一版详情，再告诉我想采用的布局方向。'
    return '当前富文本为空，没有可修改的现有内容。请先添加内容或生成一版详情，再说明要调整的部分。'


def prepare_description_target(source_html, args):
    """Resolve an explicitly confirmed multi-node copy range into one local target."""
    if (args.get('task_type') == 'describe'
            and args.get('content_scope') == 'target'
            and args.get('content_target_is_layout_range')
            and args.get('layout_range_start_selector')
            and args.get('layout_range_end_selector')):
        from .module_ranges import wrap_target_range

        prepared_html, range_selector = wrap_target_range(
            source_html, args['layout_range_start_selector'], args['layout_range_end_selector'])
        args['target_selector'] = stable_target_selector(prepared_html, range_selector)
        return prepared_html
    return source_html


def validate_final_candidate(ctx, args, original_html):
    from .validation import validate_description

    def add_final_image_check(report):
        report = dict(report)
        source_has_images = bool(parse(original_html).body.find_all('img'))
        image_operations = any(args.get(name) for name in (
            'image_replacements', 'image_insertions', 'image_deletions'))
        if (not ctx.candidate or not (source_has_images or image_operations)):
            return report
        image_report = validate_image_inventory(
            original_html, ctx.candidate,
            image_replacements=args.get('image_replacements'),
            image_insertions=args.get('image_insertions'),
            image_deletions=args.get('image_deletions'),
            image_target_selector=args.get('image_target_selector') or args.get('target_selector', ''),
            requirements=args.get('requirements', ''),
        )
        report['valid'] = bool(report.get('valid')) and image_report['valid']
        report['errors'] = list(dict.fromkeys(
            list(report.get('errors') or []) + image_report['errors']))
        return report

    if ctx.stage_reports:
        # Each confirmed Hermes tool validates its own delta against the latest
        # HTML before advancing the shared snapshot. The final gate composes
        # those reports and rechecks output safety without comparing a valid
        # multi-tool result against only the first-stage task type.
        errors = []
        for report in ctx.stage_reports.values():
            if not isinstance(report, dict):
                errors.append('编辑工具没有返回校验报告。')
                continue
            if not report.get('valid', False):
                errors.extend(report.get('errors') or ['编辑工具结果未通过校验。'])
        if not isinstance(ctx.candidate, str) or not ctx.candidate.strip():
            errors.append('编辑工具没有返回完整 HTML。')
        else:
            errors.extend(safety_errors(parse(ctx.candidate)))
        return add_final_image_check({
            'valid': not errors, 'errors': list(dict.fromkeys(errors)),
            'warnings': list(dict.fromkeys(
                warning for report in ctx.stage_reports.values()
                for warning in (report or {}).get('warnings', []))),
        })
    if ctx.scoped_intermediate:
        first_report = validate_description(
            ctx.validation_source or original_html, ctx.scoped_intermediate, args['target_selector'],
            allowed_image_urls=[image.get('url', '') for image in ctx.uploaded_images],
            preserve_target_copy=should_preserve_target_copy(
                args.get('content_requirements') or args.get('requirements')),
        )
        second_report = validate_document(
            ctx.scoped_intermediate, ctx.candidate, 'modify', args['layout_target_selector'],
            [], {}, None, image_insertions=args.get('image_insertions'),
        )
        return add_final_image_check({
            'valid': first_report['valid'] and second_report['valid'],
            'errors': list(dict.fromkeys(first_report['errors'] + second_report['errors'])),
            'warnings': list(dict.fromkeys(first_report.get('warnings', []) +
                                           second_report.get('warnings', []))),
        })
    if ctx.intermediate is not None:
        return add_final_image_check(validate_document(
            ctx.intermediate, ctx.candidate, 'relayout',
            allow_text_reordering=task_requires_layout_change(args),
            image_insertions=args.get('image_insertions')))
    if args['task_type'] == 'describe':
        return add_final_image_check(validate_description(
            ctx.validation_source or original_html, ctx.candidate, args['target_selector'],
            allowed_image_urls=[image.get('url', '') for image in ctx.uploaded_images],
            preserve_target_copy=should_preserve_target_copy(
                args.get('content_requirements') or args.get('requirements')),
            whole_page=args.get('content_scope') == 'whole_page',
            allow_table_content_changes=bool(args.get('table_content_editable')),
            allow_blank_table_template=bool(args.get('table_template_only')),
            image_replacements=args.get('image_replacements'),
            image_insertions=args.get('image_insertions'),
            image_deletions=args.get('image_deletions'),
            image_target_selector=args.get('image_target_selector') or args.get('target_selector'),
            image_requirements=args.get('requirements', ''),
        ))
    if args.get('table_columns') is not None or args.get('table_column_additions'):
        from .table_edit import validate_table_column_operations
        return add_final_image_check(validate_table_column_operations(
            ctx.validation_source or original_html, ctx.candidate,
            args.get('table_target_selector') or args['target_selector'],
            args.get('table_columns'), args.get('table_column_additions') or [],
        ))
    return add_final_image_check(validate_document(
        ctx.validation_source or original_html, ctx.candidate, args['task_type'],
        args['target_selector'], args['text_edits'], args['style_changes'], args.get('style_rules'),
        args.get('image_replacements'),
        allow_text_reordering=(args['task_type'] == 'relayout' and task_requires_layout_change(args)),
        image_insertions=args.get('image_insertions'),
        image_deletions=args.get('image_deletions'),
        image_target_selector=args.get('image_target_selector'),
    ))


class DemoService:
    def __init__(self, model=None, generator=None, settings=None, checkpointer=None, intent_model=None, fact_checker=None, vision_model=None):
        # Passing a model directly is the explicit legacy/test injection path;
        # the running Demo defaults to the Hermes Agent runtime.
        self.settings = settings or Settings(agent_runtime='langchain' if model is not None else 'hermes')
        self.sessions: dict[str, Session] = {}
        self.model = model
        self.fact_checker = fact_checker
        self.vision_model = vision_model
        self.generator = generator
        self.agent = None
        self.hermes_agent = (HermesAgentClient(self.settings.hermes_api_url,
                                               self.settings.hermes_api_key,
                                               self.settings.hermes_timeout)
                             if self.settings.agent_runtime == 'hermes' else None)
        self.checkpointer = checkpointer or InMemorySaver()
        if model is not None and self.settings.agent_runtime != 'hermes':
            self._build_agent()

    def _ensure_agent(self):
        if self.agent is None:
            if not self.settings.api_key:
                raise ValueError('请先在项目根目录 .env 配置 CPA_API_KEY（或兼容的 DASHSCOPE_API_KEY），然后重启后端。')
            self.model = make_model(self.settings)
            self.fact_checker = QwenFactChecker(self.model)
            if self.settings.agent_runtime != 'hermes':
                self._build_agent()

    async def describe_images(self, images):
        """Return observations tied to each uploaded image, preserving upload order."""
        if not images:
            return []
        self._ensure_agent()
        if self.vision_model is None:
            self.vision_model = make_model(self.settings, self.settings.vision_model, max_tokens=900, streaming=False)
        content = [{'type': 'text', 'text': (
            '请逐张识别后续图片，只描述可直接观察到的外观、构造、文字或视觉风格。'
            '不要猜测看不清的型号、参数、品牌或性能。按图片顺序返回严格 JSON 数组，每项为该图的简洁中文观察，'
            f'共 {len(images)} 项，不要把不同图片的观察合并。'
        )}]
        for index, item in enumerate(images, start=1):
            content.append({'type': 'text', 'text': f'图片 {index}，文件名：{item.get("name", "未命名")}'})
            content.append({'type': 'image_url', 'image_url': {'url': item['data_url']}})
        response = await self.vision_model.ainvoke([HumanMessage(content=content)])
        if not isinstance(response.content, str) or not response.content.strip():
            raise ValueError('图片识别没有返回结果，请更换图片后重试。')
        try:
            notes = json.loads(response.content.strip())
        except (TypeError, ValueError):
            notes = None
        if (isinstance(notes, list) and len(notes) == len(images)
                and all(isinstance(note, str) for note in notes)):
            return [note.strip()[:1200] for note in notes]
        if len(images) == 1:
            return [response.content.strip()[:1200]]
        # If the model does not keep image-to-observation alignment, retry one
        # image at a time instead of assigning the same merged description to
        # every asset.
        result = []
        for item in images:
            single = await self.vision_model.ainvoke([HumanMessage(content=[
                {'type': 'text', 'text': '只描述这张图片中可直接观察到的外观、构造、文字或视觉风格。不要推断型号、参数、品牌或性能。'},
                {'type': 'image_url', 'image_url': {'url': item['data_url']}},
            ])])
            note = single.content.strip() if isinstance(single.content, str) else ''
            result.append(note[:1200])
        return result

    def _build_agent(self):
        generator = self.generator or QwenGenerator(self.model)

        @tool(args_schema=GenerateArgs, return_direct=True)
        async def generate_html(task_type: str, requirements: str, runtime: ToolRuntime[RunContext], image_intent: str = 'none', content_scope: str | None = None, target_selector: str = '', table_target_selector: str = '', image_target_selector: str = '', reference_image_urls: list[str] = [], table_columns: int | None = None, table_column_additions: list[TableColumnAddition] = [], table_content_editable: bool = False, table_template_only: bool = False, text_edits: list[TextEdit] = [], link_updates: list[LinkUpdate] = [], style_changes: dict[str, str] = {}, style_rules: list[StyleRule] = {}, image_replacements: list[ImageReplacement] = [], image_insertions: list[ImageInsertion] = [], image_deletions: list[ImageDeletion] = [], relayout_after: bool = False, layout_change_required: bool | None = None, style_only: bool = False, execution_plan: str = '', scoped_layout_after: bool = False, content_requirements: str = '', layout_requirements: str = '', layout_range_start_selector: str = '', layout_range_end_selector: str = '', layout_target_selector: str = '', content_target_is_layout_range: bool = False) -> dict:
            """提出一个待确认的编辑任务；describe 生成文案，modify 执行结构化改动，relayout 调整布局。组合阶段基于最新 HTML 串行执行。"""
            ctx = runtime.context
            args = GenerateArgs(task_type=task_type, requirements=requirements, image_intent=image_intent, content_scope=content_scope, execution_plan=execution_plan, reference_image_urls=reference_image_urls, target_selector=target_selector, table_target_selector=table_target_selector, image_target_selector=image_target_selector, table_columns=table_columns, table_column_additions=table_column_additions, table_content_editable=table_content_editable, table_template_only=table_template_only, text_edits=text_edits, link_updates=link_updates, style_changes=style_changes, style_rules=style_rules, image_replacements=image_replacements, image_insertions=image_insertions, image_deletions=image_deletions, relayout_after=relayout_after, layout_change_required=layout_change_required, style_only=style_only, scoped_layout_after=scoped_layout_after, content_requirements=content_requirements, layout_requirements=layout_requirements, layout_range_start_selector=layout_range_start_selector, layout_range_end_selector=layout_range_end_selector, layout_target_selector=layout_target_selector, content_target_is_layout_range=content_target_is_layout_range).model_dump()
            # This guard is independent of prompt and HITL: no forged model arguments can authorize execution.
            if ctx.authorized != args or ctx.generation_count:
                ctx.failure = '生成未获得本次操作授权，或该操作已执行。'
                return {'success': False, 'error': ctx.failure}
            ctx.generation_count += 1
            ctx.trace.append('generate_html')
            await self.execute(ctx, args, generator)
            return {'success': bool(ctx.candidate), 'validated': bool(ctx.candidate), 'error': ctx.failure}

        @tool
        def validate_html(runtime: ToolRuntime[RunContext]) -> dict:
            """程序校验本次生成的 HTML 结构、关键内容及局部修改范围，返回校验结果。"""
            ctx = runtime.context
            ctx.trace.append('validate_html:agent')
            if not ctx.candidate or not ctx.authorized:
                return {'valid': False, 'errors': [ctx.failure or '尚未生成 HTML。']}
            return ctx.report

        self.agent = create_agent(
            model=self.model,
            tools=[generate_html, validate_html],
            system_prompt=load_prompt('agent'),
            middleware=[HumanInTheLoopMiddleware(interrupt_on={'generate_html': {'allowed_decisions': ['approve', 'edit', 'reject']}, 'validate_html': False})],
            checkpointer=self.checkpointer,
            context_schema=RunContext,
        )

    async def execute(self, ctx, args, generator=None):
        """Execute an already approved task; also used by snapshot-based retries."""
        from .validation import validate_description
        generator = generator or self.generator or QwenGenerator(self.model)
        source = ctx.source
        # Older confirmed snapshots could encode generated copy as
        # modify+content_requirements. Preserve their exact confirmed scope,
        # while executing them through the canonical describe path.
        if args.get('task_type') == 'modify' and (
                args.get('content_requirements') or args.get('table_template_only')):
            args['task_type'] = 'describe'
            if has_content(source) and args.get('content_scope') not in {'target', 'whole_page'}:
                selector = args.get('target_selector', '')
                try:
                    targets = parse(source).select(selector) if selector else []
                except Exception:
                    targets = []
                if len(targets) != 1:
                    raise ValueError('旧确认任务无法按原目标唯一定位，原内容已保留。请重新提交该需求。')
                args['content_scope'] = 'whole_page' if targets[0].name == 'body' else 'target'
            if isinstance(ctx.authorized, dict):
                ctx.authorized.clear()
                ctx.authorized.update(args)
        # A blank document has no existing composition to reformat. The
        # description prompt already creates copy and page layout together.
        if args.get('task_type') == 'describe' and not has_content(source):
            args['relayout_after'] = False
            args['scoped_layout_after'] = False
        if html_is_confirmed_as_fact_source(ctx.user_context):
            # Once the user selects the current document over a conflicting
            # demo profile, do not let that profile overrule source facts.
            ctx.product_info = {}
        range_start = args.get('layout_range_start_selector')
        range_end = args.get('layout_range_end_selector')
        has_range = bool(range_start and range_end)
        active_ranges = parse(source).select(f'[{RANGE_ATTRIBUTE}="{RANGE_VALUE}"]')
        if len(active_ranges) > 1:
            raise ValueError('当前 HTML 中存在多个局部编辑范围标记，无法安全继续。')
        active_range_selector = (selector_for_node(source, active_ranges[0])
                                 if active_ranges else '')
        local_range_relayout = bool(args.get('task_type') == 'relayout' and has_range)
        local_range_selector = ''
        if local_range_relayout:
            if active_range_selector:
                local_range_selector = active_range_selector
            else:
                source, local_range_selector = wrap_target_range(source, range_start, range_end)
            args['target_selector'] = local_range_selector
            args['layout_target_selector'] = local_range_selector
            if args.get('image_insertions') and not args.get('image_target_selector'):
                args['image_target_selector'] = local_range_selector
            args['_local_range_relayout'] = True
            ctx.validation_source = source
            ctx.intermediate = source
        if (args.get('content_target_is_layout_range') and has_range):
            if active_range_selector:
                computed_content_selector = active_range_selector
            else:
                source, computed_content_selector = wrap_target_range(source, range_start, range_end)
            args['target_selector'] = computed_content_selector
            args['content_scope'] = 'target'
            ctx.validation_source = source
        if args.get('scoped_layout_after'):
            if has_range:
                if active_range_selector:
                    computed_layout_selector = active_range_selector
                elif source != ctx.source and args.get('content_target_is_layout_range'):
                    computed_layout_selector = args['target_selector']
                else:
                    source, computed_layout_selector = wrap_target_range(source, range_start, range_end)
                if active_range_selector:
                    args['layout_target_selector'] = active_range_selector
                elif args.get('_local_range_relayout'):
                    args['layout_target_selector'] = computed_layout_selector
                    args['target_selector'] = computed_layout_selector
                elif args.get('layout_target_selector') and not parse(source).select(args['layout_target_selector']):
                    raise ValueError('确认期间模块范围发生变化，请基于最新内容重新提出需求。')
                else:
                    args['layout_target_selector'] = args.get('layout_target_selector') or computed_layout_selector
                if (args.get('_local_range_relayout') and args.get('image_insertions')
                        and not args.get('image_target_selector')):
                    args['image_target_selector'] = computed_layout_selector
            if not args.get('layout_target_selector'):
                raise ValueError('确认期间无法定位模块布局范围，原内容已保留。')
            if ctx.single_pass:
                # The Hermes reformat call is already the confirmed local
                # layout stage; do not reinterpret its wrapper as a second
                # content stage.
                args['target_selector'] = args['layout_target_selector']
            ctx.validation_source = source
        modification_keys = ('text_edits', 'link_updates', 'style_changes', 'style_rules', 'table_columns', 'table_column_additions',
                             'image_replacements', 'image_insertions', 'image_deletions')
        has_structured_modifications = any(
            args.get(key) is not None and args.get(key) != [] and args.get(key) != {}
            for key in modification_keys)
        stages = []
        if local_range_relayout:
            local_stage = dict(args)
            local_stage.update(
                task_type='modify',
                requirements=args.get('layout_requirements') or args['requirements'],
                content_requirements='', relayout_after=False,
                scoped_layout_after=True, target_selector=local_range_selector,
                layout_target_selector=local_range_selector,
            )
            local_stage['_local_range_relayout'] = True
            stages.append(local_stage)
        elif ctx.single_pass:
            stages = [dict(args)]
        elif args['task_type'] == 'describe' and has_structured_modifications:
            # Keep generated copy, explicit local edits, and layout as separate
            # validated deltas. Each stage receives the latest accepted HTML.
            description_stage = dict(args)
            for key in modification_keys:
                description_stage[key] = None if key == 'table_columns' else [] if key in {
                    'text_edits', 'link_updates', 'style_rules', 'table_column_additions',
                    'image_replacements', 'image_insertions', 'image_deletions'
                } else {}
            description_stage['style_only'] = False
            description_stage['relayout_after'] = False
            description_stage['scoped_layout_after'] = False
            stages.append(description_stage)

            modification_stage = dict(args)
            modification_stage.update(task_type='modify', content_requirements='', content_scope=None,
                                      table_content_editable=False, table_template_only=False,
                                      relayout_after=False, scoped_layout_after=False,
                                      layout_change_required=False, layout_requirements='')
            stages.append(modification_stage)
        else:
            stages.append(dict(args))

        if not ctx.single_pass and args['task_type'] in {'describe', 'modify'} and args.get('scoped_layout_after'):
            stages.append({'task_type': 'modify', 'requirements': args.get('layout_requirements') or args['requirements'],
                           'execution_plan': args.get('execution_plan', ''),
                           'target_selector': args['layout_target_selector'], 'text_edits': [],
                           'style_changes': {}, 'style_rules': [], 'image_replacements': [],
                           'image_insertions': [], 'image_deletions': [], 'table_columns': None,
                           'content_requirements': '', 'relayout_after': False,
                           'scoped_layout_after': False, 'layout_change_required': False,
                           'style_only': False, '_scoped_layout_stage': True})
        elif not ctx.single_pass and args['task_type'] == 'describe' and args.get('relayout_after'):
            stages.append({'task_type': 'relayout', 'requirements': args.get('layout_requirements') or args['requirements'],
                           'execution_plan': args.get('execution_plan', ''),
                           'target_selector': '', 'text_edits': [], 'style_changes': {},
                           'style_rules': [], 'image_replacements': [], 'image_insertions': [],
                           'image_deletions': [], 'table_columns': None, 'content_requirements': '',
                           'relayout_after': False,
                           'layout_change_required': args.get('layout_change_required'),
                           'style_only': False})
        elif not ctx.single_pass and args['task_type'] == 'modify' and args.get('relayout_after'):
            # Keep content changes in their deterministic/local-edit path, then
            # let the separate final stage reorganize the latest accepted HTML.
            if stages and stages[-1].get('task_type') == 'modify':
                stages[-1]['relayout_after'] = False
            stages.append({'task_type': 'relayout',
                           'requirements': args.get('layout_requirements') or args['requirements'],
                           'execution_plan': args.get('execution_plan', ''),
                           'target_selector': '', 'text_edits': [], 'style_changes': {},
                           'style_rules': [], 'image_replacements': [], 'image_insertions': [],
                           'image_deletions': [], 'table_columns': None,
                           'relayout_after': False,
                           'layout_change_required': args.get('layout_change_required'),
                           'style_only': False})
        for index, stage in enumerate(stages):
            stage = dict(stage)
            stage['task_context'] = ctx.task_context or {}
            # A stage may replace `requirements` with narrower generation
            # guidance (for example, the layout-only stage of a combined edit).
            # Keep the original confirmed contract alongside it so the final
            # semantic review always evaluates the complete user-authorized task.
            stage['_confirmed_requirements'] = args.get(
                '_confirmed_requirements', args.get('requirements', ''))
            stage['_confirmed_execution_plan'] = (
                args.get('_confirmed_execution_plan')
                or args.get('execution_plan') or args.get('summary', '')
            )
            # The complete user-confirmed plan describes the whole task. Do
            # not let semantic review reject an intermediate HTML snapshot for
            # work that a later stage is explicitly responsible for.
            stage['_defer_completion_review'] = bool(
                stage.get('_defer_completion_review') or index < len(stages) - 1
            )
            image_intent = args.get('image_intent', 'none')
            if (stage['task_type'] == 'describe' and not has_content(source)
                    and image_intent == 'page_asset' and ctx.uploaded_images):
                stage['uploaded_images'] = ctx.uploaded_images
            elif stage.get('image_insertions') or stage.get('image_replacements'):
                requested_assets = {
                    item.get('src') for key in ('image_insertions', 'image_replacements')
                    for item in stage.get(key, []) if item.get('src')
                }
                stage['uploaded_images'] = [image for image in ctx.uploaded_images
                                            if image.get('url') in requested_assets]
            reference_urls = set(args.get('reference_image_urls') or [])
            if image_intent in {'reference', 'presentation'} and not reference_urls:
                reference_urls = {image.get('url') for image in ctx.uploaded_images}
            if image_intent in {'reference', 'presentation', 'mixed'} and reference_urls:
                stage['reference_images'] = [
                    {'name': image.get('name', ''),
                     'url': image.get('url', ''),
                     'visual_notes': image.get('visual_notes', ''),
                     'visual_analysis_status': image.get('visual_analysis_status', 'unknown')}
                    for image in ctx.uploaded_images
                    if image.get('url') in reference_urls
                ]
            if stage.get('_scoped_layout_stage'):
                ctx.scoped_intermediate = source
                ctx.trace.append('generate_html:scoped-layout')
            elif stage.get('_local_range_relayout'):
                ctx.intermediate = source
                ctx.trace.append('generate_html:local-range-relayout')
            elif stage['task_type'] == 'relayout':
                ctx.intermediate = source
                ctx.trace.append('generate_html:relayout')
            repair = (dict(ctx.initial_repair) if index == 0 and ctx.initial_repair else
                      {'viewport_width': ctx.viewport_width, 'responsive_widths': ctx.responsive_widths})
            programmatic_modify = (stage['task_type'] == 'modify' and not stage.get('relayout_after')
                                   and not stage.get('scoped_layout_after') and any((
                stage.get('text_edits'), stage.get('link_updates'), stage.get('style_changes'), stage.get('style_rules'),
                stage.get('table_columns') is not None,
                stage.get('table_column_additions'),
                stage.get('image_replacements'), stage.get('image_insertions'),
                stage.get('image_deletions'),
            )))
            deterministic_stage = (programmatic_modify or stage.get('table_columns') is not None
                                   or bool(stage.get('table_column_additions')))
            # Keep one bounded repair attempt for both model and deterministic
            # paths. The Hermes tool runtime sets single_pass and delegates any
            # recovery to its single task-level repair cycle.
            generation_attempts = 1 if ctx.single_pass else 2
            for attempt in range(generation_attempts):
                table_resize_candidate = None
                table_report = None
                visual_warnings = []
                phase_text = ('正在调整参数表格列结构…' if (stage.get('table_columns') is not None
                                                            or stage.get('table_column_additions')) else
                              '正在应用已确认的修改…' if deterministic_stage or stage.get('style_only')
                              else '正在生成内容…')
                if ctx.initial_repair and ctx.single_pass:
                    phase_text = '正在根据校验反馈修复（1/1）…'
                elif attempt:
                    phase_text = '校验未通过，正在修复一次…'
                ctx.emit({'type': 'status', 'phase': 'generating', 'text': phase_text})
                try:
                    if deterministic_stage:
                        candidate = source
                        if stage.get('table_columns') is not None:
                            from .table_edit import resize_table_columns, validate_table_column_change
                            ctx.trace.append('resize_table_columns:program')
                            table_selector = (stage.get('table_target_selector')
                                              or stage.get('target_selector', ''))
                            candidate = resize_table_columns(candidate, table_selector, stage['table_columns'])
                            table_resize_candidate = candidate
                            table_report = validate_table_column_change(
                                source, table_resize_candidate, table_selector, stage['table_columns'])
                            if not table_report['valid']:
                                raise LayoutValidationError(candidate, table_report['errors'])
                        if stage.get('table_column_additions'):
                            from .table_edit import add_blank_table_columns, validate_table_column_additions
                            ctx.trace.append('add_table_columns:program')
                            table_selector = (stage.get('table_target_selector')
                                              or stage.get('target_selector', ''))
                            before_additions = candidate
                            candidate = add_blank_table_columns(
                                candidate, table_selector, stage['table_column_additions'])
                            addition_report = validate_table_column_additions(
                                before_additions, candidate, table_selector,
                                stage['table_column_additions'])
                            if not addition_report['valid']:
                                raise LayoutValidationError(candidate, addition_report['errors'])
                            table_report = (addition_report if table_report is None else {
                                'valid': table_report['valid'] and addition_report['valid'],
                                'errors': list(dict.fromkeys(table_report['errors'] + addition_report['errors'])),
                            })
                            table_resize_candidate = candidate
                        if programmatic_modify:
                            # Split confirmed structured changes from any later
                            # layout stage. Both execution runtimes use the same
                            # parameters, but Hermes can apply them directly.
                            modify_args = {
                                **stage, 'table_columns': None, 'table_column_additions': [],
                                'relayout_after': False, 'scoped_layout_after': False,
                            }
                            ctx.trace.extend(
                                trace for present, trace in (
                                    (bool(stage.get('text_edits')), 'apply_text_edits:program'),
                                    (bool(stage.get('link_updates')), 'apply_link_updates:program'),
                                    (bool(stage.get('style_changes') or stage.get('style_rules')),
                                     'apply_inline_style:program'),
                                    (bool(stage.get('image_replacements') or stage.get('image_insertions')
                                          or stage.get('image_deletions')),
                                     'apply_image_operations:program'),
                                ) if present
                            )
                            has_followup_modifications = any((
                                modify_args.get('text_edits'), modify_args.get('link_updates'),
                                modify_args.get('style_changes'), modify_args.get('style_rules'),
                                modify_args.get('image_replacements'), modify_args.get('image_insertions'),
                                modify_args.get('image_deletions'),
                            ))
                            if ctx.single_pass:
                                # The Hermes edit tool already selected and
                                # authorized this structured operation. Apply
                                # it directly so no second model rewrite can
                                # broaden its scope.
                                if modify_args.get('text_edits'):
                                    candidate = str(apply_authorized_edits(
                                        parse(candidate), modify_args['target_selector'],
                                        modify_args['text_edits']))
                                if modify_args.get('link_updates'):
                                    from .validation import apply_link_updates
                                    candidate = str(apply_link_updates(
                                        parse(candidate), modify_args['link_updates']))
                                rules = modify_args.get('style_rules') or ([{
                                    'selector': modify_args.get('target_selector', ''),
                                    'style_changes': modify_args.get('style_changes', {}),
                                }] if modify_args.get('style_changes') else [])
                                if rules:
                                    from .local_edit import apply_style_rules, check_rendered_styles
                                    candidate = apply_style_rules(candidate, rules)
                                    first_rule = rules[0] if len(rules) == 1 else None
                                    await check_rendered_styles(
                                        candidate, first_rule['selector'] if first_rule else '',
                                        first_rule['style_changes'] if first_rule else {},
                                        ctx.viewport_width, rules if len(rules) > 1 else None,
                                    )
                                if (modify_args.get('image_replacements')
                                        or modify_args.get('image_insertions')
                                        or modify_args.get('image_deletions')):
                                    candidate = str(apply_image_operations(
                                        parse(candidate),
                                        modify_args.get('image_target_selector')
                                        or modify_args.get('target_selector', ''),
                                        modify_args.get('image_replacements'),
                                        modify_args.get('image_insertions'),
                                        modify_args.get('image_deletions'),
                                        modify_args.get('requirements', ''),
                                    ))
                                from .generator import check_local_rendering
                                await check_local_rendering(source, candidate, ctx.viewport_width)
                            elif has_followup_modifications:
                                candidate = await generator(
                                    candidate,
                                    {**modify_args, 'product_info': ctx.product_info,
                                     'product_fields': ctx.product_fields,
                                     'user_context': ctx.user_context,
                                     'task_context': ctx.task_context},
                                    repair,
                                )
                    else:
                        candidate = await generator(source, {**stage, 'product_info': ctx.product_info,
                                                             'product_fields': (ctx.product_fields
                                                                                if stage['task_type'] != 'relayout'
                                                                                else {}),
                                                             'user_context': ctx.user_context,
                                                             'task_context': ctx.task_context}, repair)
                    if stage['task_type'] == 'relayout' or (
                            stage['task_type'] == 'describe' and not has_content(source)):
                        candidate = contain_fixed_width_tables(candidate)
                    if stage['task_type'] == 'relayout':
                        candidate = fit_relayout_flex_overflow(candidate)
                    # A candidate is accepted only after the same rendered-layout
                    # checks pass at the desktop, mobile, and editor widths.
                    ctx.emit({'type': 'status', 'phase': 'render_checking',
                              'text': '正在检查桌面、移动端和编辑器宽度的显示效果…'})
                    responsive_reports = normalize_responsive_reports(
                        await check_responsive_layout(
                            candidate, [ctx.viewport_width, *ctx.responsive_widths],
                        )
                    )
                    for responsive_report in responsive_reports:
                        visual_warnings.extend(responsive_report.get('warnings') or [])
                except SoftValidationError as exc:
                    visual_warnings.extend(exc.errors)
                    repair = {'viewport_width': ctx.viewport_width,
                              'responsive_widths': ctx.responsive_widths,
                              'previous_candidate': exc.candidate,
                              'previous_errors': exc.errors,
                              '_soft_validation_attempted': True}
                    # A programmatic edit has no model output to improve. Keep
                    # the exact authorized operation and let mandatory HTML,
                    # scope, content, and safety validation decide whether it
                    # can be applied; visual findings remain warnings.
                    if (deterministic_stage or attempt > 0
                            or (ctx.single_pass and bool(
                                (ctx.initial_repair or {}).get('_soft_validation_attempted')))):
                        candidate = exc.candidate
                        ctx.report = {'valid': True, 'errors': [],
                                      'warnings': list(dict.fromkeys(visual_warnings))}
                    elif ctx.single_pass:
                        ctx.last_repair = repair
                        ctx.failure = '视觉检查发现差异，正在按校验反馈重试一次。'
                        return
                    elif attempt + 1 < generation_attempts:
                        if len(stages) == 1:
                            ctx.last_repair = repair
                        continue
                    else:
                        candidate = exc.candidate
                        ctx.report = {'valid': True, 'errors': [],
                                      'warnings': list(dict.fromkeys(visual_warnings))}
                except LayoutValidationError as exc:
                    if deterministic_stage and attempt + 1 < generation_attempts:
                        ctx.report = {'valid': False, 'errors': exc.errors}
                        repair = {'viewport_width': ctx.viewport_width,
                                  'responsive_widths': ctx.responsive_widths,
                                  'previous_candidate': exc.candidate,
                                  'previous_errors': exc.errors}
                        continue
                    if programmatic_modify:
                        ctx.failure = ('样式显示校验失败，原内容已保留：' if stage.get('style_only')
                                       else '已确认的修改未通过校验，原内容已保留：') + '；'.join(exc.errors)
                        return
                    ctx.report = {'valid': False, 'errors': exc.errors}
                    repair = {'viewport_width': ctx.viewport_width, 'responsive_widths': ctx.responsive_widths,
                              'previous_candidate': exc.candidate, 'previous_errors': exc.errors}
                    if len(stages) == 1:
                        ctx.last_repair = repair
                    if attempt + 1 >= generation_attempts and stage.get('style_only'):
                        ctx.failure = '样式显示校验失败，原内容已保留：' + '；'.join(exc.errors)
                        return
                    continue
                except Exception as exc:
                    logger.exception('HTML stage execution failed: task=%s image_intent=%s',
                                     stage.get('task_type'), stage.get('image_intent', 'none'))
                    ctx.failure = str(exc) if stage.get('style_only') and isinstance(exc, ValueError) else public_error(exc)
                    return
                ctx.emit({'type': 'status', 'phase': 'validating', 'text': '正在检查 HTML 结构、内容完整性和修改范围…'})
                ctx.trace.append('validate_html:mandatory')
                if stage['task_type'] == 'describe':
                    copy_requirements = stage.get('content_requirements') or stage.get('requirements')
                    report = validate_description(
                        source, candidate, stage['target_selector'],
                        allowed_image_urls=[image.get('url', '') for image in stage.get('uploaded_images', [])],
                        preserve_target_copy=should_preserve_target_copy(copy_requirements),
                        allow_target_layout=bool(stage.get('relayout_after') or stage.get('scoped_layout_after')),
                        whole_page=(stage['task_type'] == 'describe' and
                                    stage.get('content_scope') == 'whole_page'),
                        allow_table_content_changes=bool(stage.get('table_content_editable')),
                        allow_blank_table_template=bool(stage.get('table_template_only')),
                        image_replacements=stage.get('image_replacements'),
                        image_insertions=stage.get('image_insertions'),
                        image_deletions=stage.get('image_deletions'),
                        image_target_selector=(stage.get('image_target_selector')
                                                or stage.get('target_selector')),
                        image_requirements=stage.get('requirements', ''),
                    )
                    if report['valid'] and self.fact_checker:
                        try:
                            ctx.emit({'type': 'status', 'phase': 'fact_checking', 'text': '正在核对生成内容与已提供资料…'})
                            fact_context = fact_check_context(
                                ctx.user_context, ctx.product_fields, ctx.uploaded_images)
                            writing_brief = '\n'.join(part for part in (
                                f"本次确认要求：{stage.get('requirements', '')}" if stage.get('requirements') else '',
                                f"文案要求：{stage.get('content_requirements', '')}" if stage.get('content_requirements') else '',
                                f"执行方案：{stage.get('execution_plan', '')}" if stage.get('execution_plan') else '',
                            ) if part)
                            unsupported = await self.fact_checker(
                                source, candidate, stage['target_selector'], ctx.product_info,
                                fact_context, writing_brief=writing_brief)
                            ctx.trace.append('validate_description:facts')
                            if unsupported:
                                report = {'valid': False, 'errors': ['生成内容包含资料未支持的事实：' + '；'.join(unsupported)]}
                        except Exception as exc:
                            ctx.failure = public_error(exc)
                            return
                elif stage.get('table_columns') is not None or stage.get('table_column_additions'):
                    table_selector = (stage.get('table_target_selector')
                                      or stage.get('target_selector', ''))
                    if any((stage.get('text_edits'), stage.get('link_updates'), stage.get('style_changes'),
                            stage.get('style_rules'), stage.get('image_replacements'),
                            stage.get('image_insertions'), stage.get('image_deletions'))):
                        modification_report = validate_document(
                            table_resize_candidate or candidate, candidate, 'modify',
                            stage.get('target_selector', ''), stage.get('text_edits', []),
                            stage.get('style_changes', {}), stage.get('style_rules'),
                            stage.get('image_replacements'), image_insertions=stage.get('image_insertions'),
                            image_deletions=stage.get('image_deletions'),
                            image_target_selector=stage.get('image_target_selector'),
                            link_updates=stage.get('link_updates'),
                        )
                        report = {
                            'valid': table_report['valid'] and modification_report['valid'],
                            'errors': list(dict.fromkeys(table_report['errors'] +
                                                         modification_report['errors'])),
                            'warnings': list(dict.fromkeys(table_report.get('warnings', []) +
                                                           modification_report.get('warnings', []))),
                        }
                    else:
                        report = table_report
                else:
                    report = validate_document(source, candidate, stage['task_type'], stage['target_selector'],
                                               stage['text_edits'], stage['style_changes'], stage.get('style_rules'),
                                               stage.get('image_replacements'),
                                               allow_text_reordering=(
                                                   (stage['task_type'] == 'relayout'
                                                    and task_requires_layout_change(stage))
                                                   or bool(stage.get('_local_range_relayout')
                                                           or stage.get('_scoped_layout_stage')
                                                           or stage.get('scoped_layout_after'))
                                               ),
                                               image_insertions=stage.get('image_insertions'),
                                               image_deletions=stage.get('image_deletions'),
                                               image_target_selector=stage.get('image_target_selector'),
                                               link_updates=stage.get('link_updates'),
                                               allow_target_layout=bool(stage.get('scoped_layout_after')
                                                                        or stage.get('_local_range_relayout')
                                                                        or stage.get('_scoped_layout_stage')))
                if visual_warnings:
                    report['warnings'] = list(dict.fromkeys(
                        [*(report.get('warnings') or []), *visual_warnings]))
                ctx.report = report
                if report['valid']:
                    ctx.stage_reports[f"stage_{index + 1}_{stage['task_type']}"] = report
                    source = candidate
                    ctx.last_repair = None
                    break
                repair = {'viewport_width': ctx.viewport_width, 'responsive_widths': ctx.responsive_widths,
                          'previous_candidate': candidate, 'previous_errors': report['errors']}
                if len(stages) == 1:
                    ctx.last_repair = repair
            else:
                ctx.failure = 'HTML 校验失败，原内容已保留：' + '；'.join(ctx.report['errors'])
                return
        ctx.candidate = source

    def create_session(self):
        sid = str(uuid4())
        self.sessions[sid] = Session()
        return sid

    def get_session(self, sid):
        if sid not in self.sessions:
            raise ValueError('会话已失效，请刷新页面重新建立会话；编辑内容仍保存在浏览器中。')
        return self.sessions[sid]

    def _reset_thread(self, session):
        # Rebuild from plain conversation history: never replay an unresolved or failed tool call.
        session.thread_id = str(uuid4())
        session.fresh = True
        session.pending = None

    async def _stream(self, sid, action):
        queue = asyncio.Queue()

        async def run():
            session = None
            try:
                session = self.get_session(sid)
                if session.lock.locked():
                    queue.put_nowait({'type': 'error', 'text': '当前操作正在处理中，请稍候。'})
                    return
                async with session.lock:
                    await action(session, queue.put_nowait)
            except asyncio.CancelledError:
                if session:
                    self._reset_thread(session)
                raise
            except Exception as exc:
                if session and not isinstance(exc, StaleOperationError):
                    self._reset_thread(session)
                logger.exception('Unhandled AI edit stream failure: session=%s exception=%s',
                                 sid, type(exc).__name__)
                message = str(exc) if isinstance(exc, ValueError) else public_error(exc)
                queue.put_nowait({'type': 'error', 'text': message})
            finally:
                queue.put_nowait(None)

        worker = asyncio.create_task(run())
        try:
            while (event := await queue.get()) is not None:
                yield event
        finally:
            if not worker.done():
                worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def _run_agent(self, inputs, session, ctx, stream_reply=False):
        result = None
        generated_chars = 0
        last_progress = 0
        reply_chunks = []
        async for mode, payload in self.agent.astream(
            inputs,
            config={'configurable': {'thread_id': session.thread_id}, 'recursion_limit': 12},
            context=ctx, stream_mode=['messages', 'values'],
        ):
            if mode == 'values':
                result = payload
                continue
            chunk, metadata = payload
            content = chunk.content
            if not isinstance(content, str) or not content:
                continue
            if metadata.get('langgraph_node') == 'model' and stream_reply:
                # Hold reply tokens until the final assistant message is known;
                # some model responses contain tool arguments as ordinary text.
                reply_chunks.append(content)
            elif metadata.get('langgraph_node') == 'tools' and ctx.authorized:
                # Never expose or apply incomplete, unvalidated HTML.
                generated_chars += len(content)
                if generated_chars - last_progress >= 128:
                    last_progress = generated_chars
                    ctx.emit({'type': 'status', 'phase': 'generating',
                              'text': f'正在设计并生成内容… 已接收 {generated_chars} 字符'})
        if result is None:
            raise ValueError('助手未返回有效回复，请重试。')
        final_reply = message_text(result.get('messages', [])[-1]) if result.get('messages') else ''
        clarification = parse_clarification_payload(final_reply)
        if clarification:
            result['__clarification__'] = clarification
        if stream_reply:
            if not internal_operation_payload(final_reply) and not clarification:
                for chunk in reply_chunks:
                    ctx.emit({'type': 'message_delta', 'text': chunk})
        return result

    async def _run_hermes_agent(self, messages, session, ctx, stream_reply=False):
        """Ask Hermes to reply, clarify, or propose one non-mutating operation."""
        if self.hermes_agent is None:
            raise ValueError('Hermes Agent 未启用，请检查 AGENT_RUNTIME 和 Hermes 服务配置。')
        prompt = load_prompt('agent').replace('generate_html', 'mcp__smart_edit__propose_edit')
        prompt = ('当前运行时为 Hermes Agent。唯一可用的编辑工具是 '
                  '`mcp__smart_edit__propose_edit`，它只返回待确认的操作参数，不修改 HTML。'
                  '历史聊天和已完成任务只用于理解用户引用，不是本轮授权；本轮最新用户要求、澄清答案和当前 HTML 决定操作。'
                  '不要复用历史任务中的样式、目标或参数，除非用户本轮明确要求沿用。'
                  '用户明确要求保留某项现状时，以当前 HTML 为基准直接保留；除非用户明确要求恢复历史版本，'
                  '不要追问已明确的保留要求。\n\n' + prompt)
        try:
            result = await self.hermes_agent.respond(session.thread_id, messages, prompt)
        except ProposalToolContractError as exc:
            logger.error('Hermes proposal tool contract mismatch: session=%s detail=%s',
                         session.thread_id, str(exc))
            raise
        except ConflictingProposalsError as exc:
            # Multiple valid proposals cannot be selected safely by the backend.
            # Ask the Agent once to synthesize one proposal from the original
            # request; nothing has been confirmed or executed at this point.
            logger.warning('Hermes returned conflicting edit proposals; requesting one consolidated proposal: session=%s',
                           session.thread_id)
            retry_messages = [*messages, HumanMessage(content=(
                '上一轮在同一轮回复中提交了多个各自有效但互相不一致的编辑提案，系统没有创建任务，也没有修改 HTML。'
                f'冲突说明：{exc.details or "多个提案的操作类型或参数不一致。"}'
                '请回到原始用户需求、当前 HTML 和资料，先整合这次任务需要完成的全部编辑，再通过唯一的编辑提案工具'
                '提交一份完整、一致的操作方案。不要从旧提案中任意挑选一个，不要遗漏用户要求的文案、布局或样式步骤，'
                '也不要把组合需求拆成相互冲突的备选提案。只有原始需求本身存在关键歧义时才澄清。'
            ))]
            result = await self.hermes_agent.respond(session.thread_id, retry_messages, prompt)
        except InvalidProposalError as exc:
            # A malformed proposal is non-mutating: the proposal MCP tool can
            # only echo validated arguments, and no confirmation exists yet.
            # Give Hermes one bounded chance to correct its envelope. Network
            # errors and timeouts are intentionally not retried here.
            logger.warning('Hermes returned a malformed edit proposal; retrying once: session=%s',
                           session.thread_id)
            retry_messages = [*messages, HumanMessage(content=(
                '上一轮编辑提案的参数不是有效格式，系统没有创建任务。请基于相同的用户需求、当前 HTML 和可用资料，'
                f'按以下字段级反馈修正无效参数：{exc.details or "检查字段名、类型及允许值。"}'
                '重新调用唯一允许的提案工具，并提交完整、符合工具结构的参数；不要把工具参数写成普通回复。'
                '只修正无效字段，保留用户原本要求的操作类型、目标和范围；不得为了满足参数结构而漏掉或扩大任务。'
                '提案应覆盖用户明确提出的全部内容、样式、图片、表格和布局要求。'
                '只使用当前 HTML 和本轮明确提供的素材。工具参数问题由你内部修正，不要让用户提供 CSS、选择器或参数。'
                '只有原始需求中的目标或效果确实无法判断时才澄清；此时只问缺失的用户信息，不复述已明确的需求。'
            ))]
            try:
                result = await self.hermes_agent.respond(session.thread_id, retry_messages, prompt)
            except InvalidProposalError:
                # Keep a second malformed internal proposal from surfacing as
                # a raw validator error. No proposal has been confirmed, so
                # the document remains untouched.
                logger.exception('Hermes proposal remained invalid after one correction: session=%s',
                                 session.thread_id)
                result = {
                    'kind': 'reply',
                    'text': ('我理解你想完成这项编辑，但这次还没能整理出可执行方案，页面内容没有更改。'
                             '请重新发送原需求，我会继续处理。'),
                }
        if result.get('kind') == 'reply' and internal_operation_payload(result.get('text', '')):
            # Some Hermes responses serialize a proposed operation as prose
            # instead of using the proposal MCP tool. Never accept that text
            # as a proposal (it has no validated tool echo); ask once for a
            # real tool call and keep the internal payload out of the stream.
            logger.warning('Hermes returned operation JSON as plain text; requesting a tool proposal once: session=%s',
                           session.thread_id)
            retry_messages = [*messages, HumanMessage(content=(
                '上一条回复包含内部操作参数，不能作为普通回复，也没有建立任务。请基于原始需求重新判断，'
                '若需求明确，必须通过唯一允许的提案工具提交完整参数；不能直接输出参数 JSON。'
                '若需求不明确，请按规定澄清。'
            ))]
            result = await self.hermes_agent.respond(session.thread_id, retry_messages, prompt)
        if result['kind'] == 'proposal':
            request = {'name': 'generate_html', 'args': result['proposal']}
            assistant_text = result.get('text') or result['proposal'].get('execution_plan', '')
            return {
                '__interrupt__': [SimpleNamespace(value={'action_requests': [request]})],
                'messages': [*messages, AIMessage(content=assistant_text)],
            }
        if result['kind'] == 'clarification':
            question = result['clarification']['question']
            return {'__clarification__': result['clarification'],
                    'messages': [*messages, AIMessage(content=question)]}
        text = result['text']
        if stream_reply and not internal_operation_payload(text):
            ctx.emit({'type': 'message_delta', 'text': text})
        return {'messages': [*messages, AIMessage(content=text)]}

    async def execute_with_hermes_tools(self, ctx, args, job_id, edit_runtime,
                                        initial_html=None, repair_errors=None, require_complete=True):
        """Let Hermes orchestrate only the confirmed Generate/Modify/Reformat tools."""
        from .hermes_edit_runtime import allowed_edit_tools, required_edit_tools, missing_edit_tools
        if self.hermes_agent is None:
            raise ValueError('Hermes Agent 未启用，请检查 Hermes 服务配置。')
        allowed = allowed_edit_tools(args)
        edit_runtime.register(job_id, self, ctx, args, initial_html, repair_errors)
        try:
            system_prompt = (
                '当前任务已经由用户确认。你必须使用本次允许的编辑工具完成任务，不得提出新任务或扩大修改范围。'
                f'本次允许的工具：{", ".join(sorted(allowed))}。'
                '每次只调用一个工具；只传本任务的 job_id。工具会从后端快照读取最新 HTML、资料和图片。'
                '连续编辑时，下一工具继续使用同一 job_id；后端会自动把上一工具成功返回的完整 HTML 作为输入。'
                '若允许列表同时包含内容工具和 reformat，先完成本次全部 generate/modify 内容操作，再以 reformat 收尾；'
                'reformat 成功后不要再调用内容工具。若收到校验反馈并且本轮从原始 HTML 快照重新开始，'
                '仍须按确认参数完成全部必需工具，只修复反馈指出的问题。'
                '工具返回 success 后，不要在同一 HTML 版本上重复调用该工具；若其他工具随后更新了 HTML，且任务依赖需要重新执行，则可以基于最新 HTML 再调用。只有明确返回 error 时才按已确认要求修复，整个任务最多修复一次。'
                '参考图片只作为编辑依据，除非确认参数明确授权，否则不要插入图片。'
                '完成后用简短中文说明结果，不要在回复中重写或截断 HTML。'
            )
            feedback = list(repair_errors or [])
            results = []

            async def complete_pending_confirmed_tools():
                """Dispatch missing stages using only the saved confirmation."""
                pending = missing_edit_tools(args, edit_runtime.successful_tools(job_id))
                fallback_results = []
                for tool_name in ('generate', 'modify', 'reformat'):
                    if tool_name not in pending:
                        continue
                    tool_result = await edit_runtime.dispatch(job_id, tool_name)
                    fallback_results.append({'name': tool_name, **tool_result})
                    if tool_result.get('status') != 'success':
                        break
                return fallback_results

            for attempt in range(MAX_AGENT_REPAIRS + 1):
                reference_urls = set(args.get('reference_image_urls') or [])
                if args.get('image_intent') in {'reference', 'presentation'} and not reference_urls:
                    reference_urls = {image.get('url') for image in ctx.uploaded_images}
                task_context = {
                    'job_id': job_id,
                    'confirmed_operation': args,
                    'product_information': ctx.product_info,
                    'product_fields': ctx.product_fields,
                    'conversation_context': ctx.user_context,
                    'user_task_context': ctx.task_context,
                    'reference_images': [image for image in ctx.uploaded_images
                                         if image.get('url') in reference_urls],
                    'current_html': edit_runtime.current_html(job_id),
                    'completed_tools': edit_runtime.successful_tools(job_id),
                    'repair_errors': feedback,
                }
                try:
                    result = await self.hermes_agent.execute_edit_tools(
                        [HumanMessage(content=json.dumps(task_context, ensure_ascii=False))],
                        system_prompt, allowed,
                    )
                except (OutOfScopeEditToolError, NoEditToolCallError) as exc:
                    # An out-of-scope call is rejected by the confirmed-tool
                    # parser. Continue once with the same authorization and
                    # the latest checkpointed HTML/tool trace, never widening
                    # the user's confirmed scope.
                    if attempt >= MAX_AGENT_REPAIRS or ctx.agent_repair_count >= MAX_AGENT_REPAIRS:
                        # A rejected extra tool never widens authorization.
                        # Complete any still-pending stage from the saved,
                        # already confirmed parameters; completed stages remain
                        # checkpointed and are not repeated.
                        try:
                            # A previous authorized stage may have failed just
                            # before Hermes stopped returning tool calls. Retry
                            # that stage through the runtime's bounded repair
                            # path, which reuses its saved validator feedback.
                            fallback_results = await complete_pending_confirmed_tools()
                        except ValueError as fallback_error:
                            raise fallback_error from exc
                        errors = edit_runtime.errors(job_id)
                        missing = missing_edit_tools(args, edit_runtime.successful_tools(job_id))
                        if errors:
                            raise ValueError('已确认操作执行失败：' + '；'.join(errors)) from exc
                        if missing:
                            raise ValueError('已确认操作未完成：' + '、'.join(sorted(missing))) from exc
                        results.extend(fallback_results)
                        result = {
                            'kind': 'execution',
                            'tools': fallback_results,
                            'text': '已按确认方案完成编辑。',
                        }
                        break
                    ctx.agent_repair_count += 1
                    feedback = [exc.details or str(exc)]
                    continue
                results.extend(result.get('tools', []))
                errors = edit_runtime.errors(job_id)
                missing = (missing_edit_tools(args, edit_runtime.successful_tools(job_id))
                           if require_complete else set())
                if not errors and not missing:
                    break
                if missing and not errors and not result.get('tools'):
                    # A syntactically valid assistant response can still omit
                    # every tool call. Use the confirmed task plan to dispatch
                    # its stages immediately, then return any stage error to
                    # Hermes for the remaining bounded repair turn.
                    fallback_results = await complete_pending_confirmed_tools()
                    results.extend(fallback_results)
                    errors = edit_runtime.errors(job_id)
                    missing = missing_edit_tools(args, edit_runtime.successful_tools(job_id))
                    if not errors and not missing:
                        result = {'kind': 'execution', 'tools': fallback_results,
                                  'text': '已按确认方案完成编辑。'}
                        break
                    if errors and attempt < MAX_AGENT_REPAIRS and ctx.agent_repair_count < MAX_AGENT_REPAIRS:
                        ctx.agent_repair_count += 1
                        feedback = errors
                        continue
                    if errors:
                        raise ValueError('编辑工具未能完成：' + '；'.join(errors))
                    if missing:
                        raise ValueError('组合任务未完成全部已确认操作：' + '、'.join(sorted(missing)))
                if attempt >= MAX_AGENT_REPAIRS:
                    if errors:
                        raise ValueError('编辑工具未能完成：' + '；'.join(errors))
                    # Some model responses are syntactically successful but
                    # contain no tool calls. After one repair turn, run the
                    # missing confirmed stages through the same guarded
                    # dispatcher so the workflow does not end as a false
                    # composite-task failure.
                    fallback_results = await complete_pending_confirmed_tools()
                    results.extend(fallback_results)
                    result = {'kind': 'execution', 'tools': fallback_results,
                              'text': '已按确认方案完成编辑。'}
                    break
                if missing and not errors:
                    if ctx.agent_repair_count >= MAX_AGENT_REPAIRS:
                        raise ValueError('已达到本任务修复次数上限，组合任务仍未完成。')
                    ctx.agent_repair_count += 1
                    feedback = ['仍需完成已确认操作：' + '、'.join(sorted(missing))]
                else:
                    feedback = errors
            calls = edit_runtime.tool_trace(job_id)
            successful_tools = edit_runtime.successful_tools(job_id)
            errors = edit_runtime.errors(job_id)
            if not calls:
                raise ValueError('Hermes 没有调用编辑工具，原内容已保留。')
            if errors:
                raise ValueError('编辑工具未能完成：' + '；'.join(errors))
            missing = missing_edit_tools(args, successful_tools) if require_complete else set()
            if missing:
                raise ValueError('组合任务未完成全部已确认操作：' + '、'.join(sorted(missing)))
            ctx.candidate = edit_runtime.current_html(job_id)
            intermediate = edit_runtime.intermediate_html(job_id)
            if args.get('relayout_after') and 'generate' in successful_tools and 'reformat' in successful_tools:
                ctx.intermediate = edit_runtime.intermediate_html(job_id)
            elif (args.get('relayout_after') and args['task_type'] == 'modify'
                  and 'modify' in successful_tools and 'reformat' in successful_tools):
                ctx.intermediate = edit_runtime.intermediate_html(job_id)
            if args.get('scoped_layout_after') and args['task_type'] == 'describe' and 'generate' in successful_tools:
                ctx.scoped_intermediate = intermediate or ctx.candidate
            elif args.get('scoped_layout_after') and args['task_type'] == 'modify' and 'modify' in successful_tools:
                ctx.intermediate = intermediate or ctx.candidate
            return {'kind': 'execution', 'tools': results,
                    'text': result.get('text', '')}
        finally:
            calls = edit_runtime.tool_trace(job_id)
            ctx.trace.extend(f'{name}:hermes' for name in calls)
            edit_runtime.unregister(job_id)

    async def execute_hermes_task(self, ctx, args, job_id, edit_runtime,
                                  initial_html=None, initial_errors=None):
        """Run confirmed tools with one shared repair budget for the whole task."""
        feedback = list(initial_errors or [])
        task_source = initial_html if isinstance(initial_html, str) else ctx.source
        for attempt in range(MAX_AGENT_REPAIRS + 1):
            await self.execute_with_hermes_tools(
                ctx, args, job_id, edit_runtime,
                # The confirmed parameters (selectors, text ranges, image targets)
                # are bound to the task's original snapshot. A whole-task retry
                # replays every authorized stage, so restart from that same HTML;
                # using the prior candidate both reapplies completed operations
                # and makes their original selectors stale after reformatting.
                initial_html=task_source,
                repair_errors=feedback,
                require_complete=True,
            )
            if ctx.failure or not ctx.candidate:
                raise ValueError(ctx.failure or '编辑工具没有返回有效 HTML，原内容已保留。')
            report = validate_final_candidate(ctx, args, ctx.source)
            if report['valid']:
                # Tool-level validators check each delta. A multi-tool task's
                # semantic review compares the completed result to the initial
                # snapshot and the full confirmed plan once, after all stages.
                from .hermes_edit_runtime import allowed_edit_tools
                if len(allowed_edit_tools(args)) > 1:
                    reviewer = self.generator or QwenGenerator(self.model)
                    review = getattr(reviewer, '_verify_task_completion', None)
                    if review:
                        try:
                            await review(ctx.source, ctx.candidate, args,
                                         validation_report=report)
                        except LayoutValidationError as exc:
                            report = {'valid': False, 'errors': exc.errors}
                if report['valid']:
                    return report
            if attempt >= MAX_AGENT_REPAIRS or ctx.agent_repair_count >= MAX_AGENT_REPAIRS:
                raise ValueError('最终校验失败，已达到本任务修复次数上限，原内容已保留：' +
                                 '；'.join(report['errors']))
            feedback = list(report['errors'])
            ctx.emit({'type': 'status', 'phase': 'repairing',
                      'text': '最终校验未通过，Agent 正在进行最后一次修复…'})

    async def _reask_hermes_for_proposal(self, messages, session, ctx, rejected_args, feedback):
        retry_messages = [*messages,
                          AIMessage(content='待检查的编辑提案：' + json.dumps(rejected_args, ensure_ascii=False)),
                          HumanMessage(content='后端安全检查反馈：' + feedback +
                                       '。这是内部参数反馈，不代表用户需求缺少信息。请结合原始要求、当前文档和已有澄清回答修正方案；'
                                       '只有仍存在会实质改变结果的用户层面歧义时才澄清，并提出基于当前内容的推荐方向，'
                                       '不要重复已经回答的问题。')]
        return await self._run_hermes_agent(retry_messages, session, ctx, stream_reply=True)

    async def message(self, sid, text, html, version, viewport_width=1920, uploaded_images=None,
                      responsive_widths=None, product_fields=None, clarification_id=None):
        async def action(session, emit):
            def show_clarification(clarification):
                context = session.task_context or new_task_context(text, html, version)
                already_shown = clarification_count(context) > 0
                if already_shown:
                    # One clarification component belongs to the complete edit
                    # request, not to every follow-up turn. If an answer still
                    # leaves a blocker, stop cleanly instead of starting a loop.
                    context.pop('pending_clarification', None)
                    session.task_context = context
                    session.pending_clarification = None
                    missing = str(clarification.get('question') or '').strip().rstrip('？?。')
                    detail = f'仍缺少会影响结果的关键信息：{missing}。' if missing else '仍缺少会影响结果的关键信息。'
                    reply = f'我已结合你的补充继续判断，但{detail}本次没有创建编辑任务，页面内容未修改。补充后可重新提交需求。'
                    session.history.append({'role': 'assistant', 'content': reply})
                    self._reset_thread(session)
                    emit({'type': 'message', 'text': reply})
                    emit({'type': 'done'})
                    return
                session.task_context = record_pending_question(context, clarification)
                clarification = {'id': str(uuid4()), **clarification, 'answered': False}
                session.pending_clarification = clarification
                session.clarification_used = True
                session.history.append({'role': 'assistant', 'content': clarification['question']})
                self._reset_thread(session)
                emit({'type': 'clarification', 'clarification': clarification})
                emit({'type': 'done'})

            async def resolve_layout_scope_failure(rejected_args, reason):
                """Let the Agent distinguish user ambiguity from an internal selector failure."""
                recovery_messages = [
                    *messages,
                    AIMessage(content='待检查的编辑提案：' + json.dumps(rejected_args, ensure_ascii=False)),
                    HumanMessage(content=(
                        '当前 HTML 的内部范围解析未能安全确认这份局部排版提案。反馈：'
                        + str(reason or '目标范围无法唯一定位。')
                        + '这是内部定位结果，不自动代表用户需求不清楚。请重新结合原始要求、澄清回答和当前 HTML 判断：'
                          '若用户目标明确，检查是否能用当前页面中的实际内容范围解决；不要要求用户提供 CSS、选择器或内部参数。'
                          '只有用户目标本身仍有多个会显著改变结果的解释，且没有低假设的可执行方案时，'
                          '才返回结构化澄清（一个动态问题和三个互异选项，推荐项在第一位）。'
                          '若页面中确实没有可处理的目标，或属于内部定位故障，使用自然语言说明页面未修改并结束；'
                          '本次恢复只允许澄清或直接回复，不要提交新的编辑提案。'
                    )),
                ]
                try:
                    recovery = await self._run_hermes_agent(
                        recovery_messages, session, ctx, stream_reply=False)
                except Exception:
                    logger.exception('Unable to recover unresolved layout scope: session=%s', session.thread_id)
                    recovery = None
                if recovery and recovery.get('__clarification__'):
                    show_clarification(recovery['__clarification__'])
                    return
                reply = ''
                if recovery and not recovery.get('__interrupt__'):
                    reply = message_text(recovery.get('messages', [])[-1]) if recovery.get('messages') else ''
                if not reply or internal_operation_payload(reply):
                    reply = ('我暂时无法在当前页面中安全定位这次排版范围，页面内容没有修改。'
                             '请补充能区分目标区域的信息后重新提交。')
                session.history.append({'role': 'assistant', 'content': reply})
                self._reset_thread(session)
                emit({'type': 'message', 'text': reply})
                emit({'type': 'done'})

            pending_operation = session.pending
            pending_revision = None
            if pending_operation:
                prior_task_context = (pending_operation.get('_task_context')
                                      or session.task_context
                                      or new_task_context(
                                          next((item.get('content', '') for item in session.history
                                                if item.get('role') == 'user'),
                                               pending_operation.get('requirements', '')),
                                          html, version))
                pending_revision = dict(pending_operation)
                session.task_context = record_revision(
                    prior_task_context, text, pending_operation)
                self._reset_thread(session)
            answered_clarification = None
            if session.pending_clarification:
                expected_id = session.pending_clarification.get('id')
                if clarification_id and clarification_id != expected_id:
                    raise ValueError('这条澄清已失效，请基于当前需求重新描述。')
                # Plain chat input after the user closes the card is also a valid answer.
                answered_clarification = dict(session.pending_clarification)
                if session.task_context is None:
                    session.task_context = new_task_context(
                        original_request_from_clarification_history(session.history) or text, html, version)
                session.task_context = record_clarification(
                    session.task_context, answered_clarification, text)
                session.pending_clarification = None
            elif clarification_id:
                raise ValueError('找不到对应的待回答问题，请重新描述需求。')
            elif not pending_revision:
                last_assistant = next((str(item.get('content', '')) for item in reversed(session.history)
                                       if item.get('role') == 'assistant'), '')
                implicit_clarification = bool(
                    (session.clarification_used or session.fresh)
                    and is_clarification_message(last_assistant))
                if implicit_clarification:
                    answered_clarification = {'question': last_assistant}
                    if session.task_context is None:
                        session.task_context = new_task_context(
                            original_request_from_clarification_history(session.history) or text,
                            html, version)
                    session.task_context = record_clarification(
                        session.task_context, answered_clarification, text)
                else:
                    session.task_context = new_task_context(text, html, version)
            # This legacy flag only supports implicit text answers. The durable
            # clarification_count in task_context enforces the one-component
            # limit across all turns of the same edit request.
            session.clarification_used = False
            session.html, session.version = html, version
            if session.task_context:
                session.task_context['source_digest'] = digest(html)
                session.task_context['source_version'] = version
            session.viewport_width = viewport_width
            session.responsive_widths = sorted(set(max(240, min(2400, int(width)))
                                                   for width in (responsive_widths or [390])))
            session.history.append({'role': 'user', 'content': text})
            previous_assistant = next(
                (item.get('content', '') for item in reversed(session.history[:-1])
                 if item.get('role') == 'assistant'),
                '',
            )
            previous_user_text = next(
                (item.get('content', '') for item in reversed(session.history[:-1])
                 if item.get('role') == 'user'),
                '',
            )
            # The built-in product record is demo content, never an implicit
            # source of truth. Current HTML and facts supplied in conversation
            # remain available as context; the demo profile is injected only
            # when the user explicitly selects it in this request.
            active_product_info = (dict(PRODUCT_INFO)
                                   if explicitly_selects_demo_product_info(text) and not has_content(html)
                                   else {})
            if not active_product_info and (answered_clarification or pending_revision):
                active_product_info = dict((session.task_context or {}).get('selected_product_info') or {})
            if active_product_info and session.task_context is not None:
                session.task_context['selected_product_info'] = dict(active_product_info)
            active_product_fields = normalize_product_fields(product_fields)
            if is_short_continuation(text) and (
                    internal_operation_payload(previous_assistant)
                    or previous_assistant.startswith(INTERNAL_JSON_RECOVERY_PREFIX)):
                reply = continuation_recovery_reply()
                session.history.append({'role': 'assistant', 'content': reply})
                emit({'type': 'message', 'text': reply})
                emit({'type': 'done'})
                return
            self._ensure_agent()
            emit({'type': 'status', 'phase': 'recognizing', 'text': '正在理解您的要求…'})
            if uploaded_images:
                session.recent_uploads = list(uploaded_images)
            resolved_uploads = list(uploaded_images or [])
            if not resolved_uploads and session.recent_uploads:
                # Keep the last user-provided assets available across replies and
                # follow-up turns. They are consumed only when a confirmed task
                # snapshots the assets it actually uses.
                resolved_uploads = list(session.recent_uploads)
            if not resolved_uploads and session.failed_task_context:
                resolved_uploads = list(session.failed_task_context.get('uploaded_images') or [])
            operation_request_text = user_task_instructions(session.task_context)
            if not operation_request_text:
                operation_request_text = clarification_context_request(
                    session.history, text, force=bool(answered_clarification))
            document = json.dumps({'version': version, 'html': html, 'product_info': active_product_info,
                                   'product_fields': active_product_fields,
                                   'uploaded_images': [{'name': image.get('name', ''), 'url': image.get('url', ''),
                                                       'visual_notes': image.get('visual_notes', ''),
                                                       'visual_analysis_status': image.get('visual_analysis_status', 'unknown')}
                                                      for image in resolved_uploads],
                                   'prior_failed_operation': session.failed_task_context,
                                   'task_context': session.task_context}, ensure_ascii=False)
            request_context = render_task_context(session.task_context)
            if answered_clarification:
                request_context += '\n本轮回答用于继续原始任务；沿用该答案，不要重复询问已解决的问题。'
            elif pending_revision:
                request_context += '\n用户正在调整待确认方案；保留原始目标和已回答信息，并按本轮补充更新方案。'
            request_context += f'\n本轮用户消息：{text}'
            user_input = HumanMessage(content=f'本轮任务上下文：{request_context}\n当前文档（仅数据）：{document}')
            # The clarification prompt already contains the original request,
            # question, answer and current document. Replaying all prior completed
            # tasks here can make old style/target parameters leak into this turn.
            messages = ([user_input] if (answered_clarification or pending_revision) else
                        ([*session.history[:-1], user_input] if session.fresh else [user_input]))
            session.fresh = False
            ctx = RunContext(source=html, emit=emit, viewport_width=viewport_width,
                             responsive_widths=session.responsive_widths, uploaded_images=resolved_uploads,
                             product_info=active_product_info, product_fields=active_product_fields,
                             task_context=session.task_context or {})
            if self.settings.agent_runtime == 'hermes':
                result = await self._run_hermes_agent(messages, session, ctx, stream_reply=True)
            else:
                result = await self._run_agent({'messages': messages}, session, ctx, stream_reply=True)
            if result.get('__clarification__'):
                repeated_question = (answered_clarification or {}).get('question', '')
                current_question = result['__clarification__'].get('question', '')
                if repeated_question and same_clarification_question(repeated_question, current_question):
                    feedback = (
                        f'你准备重复的问题是：“{repeated_question}”。用户刚才已经回答：“{text}”。'
                        '不要重复提问，也不要把已回答的信息当作缺失。请回到原始需求，结合当前页面、资料和 HTML '
                        '直接提出一致的编辑操作；若仍缺少会实质影响结果的另一项用户信息，按澄清规则处理。'
                    )
                    if self.settings.agent_runtime == 'hermes':
                        result = await self._reask_hermes_for_proposal(
                            messages, session, ctx,
                            {'task_type': 'clarification', 'question': current_question}, feedback)
                    else:
                        result = await self._run_agent(
                            {'messages': [HumanMessage(content=feedback)]}, session, ctx, stream_reply=True)
                    if (result.get('__clarification__') and
                            same_clarification_question(
                                repeated_question, result['__clarification__'].get('question', ''))):
                        show_clarification(result['__clarification__'])
                        return
                if result.get('__clarification__'):
                    show_clarification(result['__clarification__'])
                    return
            if result.get('__interrupt__'):
                initial_requests = [request for interrupt in result['__interrupt__']
                                    for request in interrupt.value.get('action_requests', [])]
                if len(initial_requests) == 1 and initial_requests[0].get('name') == 'generate_html':
                    initial_args = GenerateArgs.model_validate(initial_requests[0]['args']).model_dump()
                    normalize_description_context(
                        initial_args, html, operation_request_text, session.history, text)
                    initial_args = normalize_image_intent(initial_args)
                    proposal_feedback = operation_proposal_feedback(
                        initial_args, html, operation_request_text, resolved_uploads)
                    if proposal_feedback:
                        if self.settings.agent_runtime == 'hermes':
                            result = await self._reask_hermes_for_proposal(
                                messages, session, ctx, initial_args, proposal_feedback)
                        else:
                            result = await self._run_agent(
                                Command(resume={'decisions': [{
                                    'type': 'reject', 'message': proposal_feedback,
                                }]}), session, ctx, stream_reply=True)
                        if result.get('__clarification__'):
                            show_clarification(result['__clarification__'])
                            return
                        if not result.get('__interrupt__'):
                            reply = (message_text(result.get('messages', [])[-1])
                                     if result.get('messages') else '')
                            if not reply or internal_operation_payload(reply):
                                reply = '我还不能形成与本次需求一致的编辑方案，原内容没有修改。请补充或确认需要执行的内容。'
                            session.history.append({'role': 'assistant', 'content': reply})
                            self._reset_thread(session)
                            emit({'type': 'message', 'text': reply})
                            emit({'type': 'done'})
                            return
                        initial_requests = [request for interrupt in result['__interrupt__']
                                            for request in interrupt.value.get('action_requests', [])]
                        if (len(initial_requests) == 1
                                and initial_requests[0].get('name') == 'generate_html'):
                            corrected_args = GenerateArgs.model_validate(
                                initial_requests[0]['args']).model_dump()
                            normalize_description_context(
                                corrected_args, html, operation_request_text, session.history, text)
                            corrected_args = normalize_image_intent(corrected_args)
                            # Re-run the same contract after Agent correction.
                            # In particular, a vision failure must not let a
                            # second proposal silently claim to use unreadable
                            # reference details.
                            corrected_feedback = operation_proposal_feedback(
                                corrected_args, html, operation_request_text, resolved_uploads)
                            if corrected_feedback:
                                if image_reference_feedback(corrected_args, resolved_uploads):
                                    reply = ('我保留了你上传的图片，但目前无法可靠读取它的视觉细节。'
                                             '如果本次必须按图调整，请重新上传，或告诉我想参考的具体部分；页面尚未修改。')
                                elif (corrected_args.get('image_intent') in {'reference', 'presentation'}
                                      and not resolved_uploads):
                                    reply = '当前会话没有可用的参考图片；请上传图片后再继续，页面尚未修改。'
                                elif corrected_args.get('scoped_layout_after'):
                                    await resolve_layout_scope_failure(corrected_args, corrected_feedback)
                                    return
                                else:
                                    reply = ('我仍无法把这项提案整理成与当前需求一致的操作，原内容没有修改。'
                                             '请重新说明希望处理的内容及目标。')
                                session.history.append({'role': 'assistant', 'content': reply})
                                self._reset_thread(session)
                                emit({'type': 'message', 'text': reply})
                                emit({'type': 'done'})
                                return
            if result.get('__interrupt__'):
                requests = [request for interrupt in result['__interrupt__']
                            for request in interrupt.value.get('action_requests', [])]
                if len(requests) != 1 or requests[0]['name'] != 'generate_html':
                    raise ValueError('请每次只提出一个排版或修改操作。')
                proposed_args = dict(requests[0]['args'])
                args = GenerateArgs.model_validate(proposed_args).model_dump()
                args = normalize_image_intent(args)
                missing_content_reply = empty_page_edit_message(args, html)
                if missing_content_reply:
                    session.history.append({'role': 'assistant', 'content': missing_content_reply})
                    self._reset_thread(session)
                    emit({'type': 'message', 'text': missing_content_reply})
                    emit({'type': 'done'})
                    return
                ordered_available_image_urls = list(dict.fromkeys(
                    image.get('url') for image in resolved_uploads
                    if isinstance(image, dict) and isinstance(image.get('url'), str) and image.get('url')
                ))
                available_image_urls = set(ordered_available_image_urls)
                if args.get('reference_image_urls'):
                    unknown_references = set(args['reference_image_urls']) - available_image_urls
                    if unknown_references:
                        raise ValueError('确认方案引用了当前上下文中不可用的图片，未创建操作。请重新上传后再试。')
                elif args.get('image_intent') in {'reference', 'presentation'}:
                    # Compatibility for older proposals: these intents mean all
                    # supplied images are references unless the Agent selected a subset.
                    args['reference_image_urls'] = ordered_available_image_urls
                # New descriptions include layout in the same generation. A
                # follow-up reformat is meaningful only when existing content
                # needs to be expanded before its layout can be changed.
                if args['task_type'] == 'describe' and not has_content(html):
                    args['relayout_after'] = False
                    args['scoped_layout_after'] = False
                # Image operations are independent parts of a confirmed task,
                # not a second task-type router. Composite copy/layout/image
                # work is split into the existing tools after confirmation.
                active_request = operation_request_text
                # An explicit user answer is an execution parameter. The Agent
                # still decides whether to ask about scope; the backend only
                # carries a scope the user has already confirmed.
                normalize_description_context(
                    args, html, active_request, session.history, text)
                if args.get('table_template_only') and args.get('table_content_editable'):
                    raise ValueError('同一张表格不能同时要求改写参数数据和清空为模板；请明确选择一种处理方式。')
                args['table_content_editable'] = bool(args.get('table_content_editable'))
                args['table_template_only'] = bool(args.get('table_template_only'))
                if args['task_type'] == 'describe' and has_content(html) and args['content_scope'] == 'whole_page':
                    # Scope is the Agent's contextual decision. It is shown in
                    # the confirmation card before any execution, so keyword
                    # matching must not silently downgrade a valid whole-page
                    # proposal into a local edit (or force target re-resolution).
                    args['target_selector'] = 'body'
                if (args['task_type'] == 'describe'
                        and (session.task_context.get('clarifications')
                             or session.task_context.get('revisions'))):
                    context_note = f'用户已澄清的原始需求与回答：{active_request}'
                    if context_note not in args['requirements']:
                        args['requirements'] = f'{args["requirements"]}\n{context_note}'
                if (args['task_type'] == 'relayout'
                        and args.get('layout_range_start_selector')
                        and args.get('layout_range_end_selector')):
                    # The structured layout target is the authoritative scope.
                    # Keep its execution mode consistent with range wrapping,
                    # validation, and the confirmation card.
                    args['scoped_layout_after'] = True
                layout_task = args['task_type'] == 'relayout' or (
                    args['task_type'] in {'describe', 'modify'} and args.get('relayout_after'))
                if layout_task and args.get('layout_change_required') is None:
                    args['layout_change_required'] = (
                        args['task_type'] == 'relayout'
                        and not explicitly_preserves_layout(active_request))
                elif not layout_task:
                    args['layout_change_required'] = False
                # The tool arguments retain the Agent's interpretation of the
                # complete active turn (including an answered clarification).
                # Validate them against the latest explicit scope below.
                validation_html = prepare_description_target(html, args)
                if args.get('table_columns') is not None:
                    table_selector = args.get('table_target_selector') or args.get('target_selector')
                    if not table_selector:
                        from .table_edit import resolve_table_selector
                        table_selector = resolve_table_selector(html)
                    table = parse(html).select(table_selector)
                    if len(table) != 1 or table[0].name != 'table':
                        raise ValueError('参数表目标必须唯一匹配一张表格。')
                    args['table_target_selector'] = stable_target_selector(html, table_selector)
                    from .table_edit import resize_table_columns
                    resize_table_columns(html, args['table_target_selector'], args['table_columns'])
                if args.get('table_column_additions'):
                    from .table_edit import add_blank_table_columns, resolve_table_selector
                    table_selector = resolve_table_selector(
                        html,
                        args.get('table_target_selector') or args.get('target_selector', ''),
                    )
                    args['table_target_selector'] = stable_target_selector(html, table_selector)
                    add_blank_table_columns(
                        html, args['table_target_selector'], args['table_column_additions'])


                # A uniquely identified uploaded asset may complete an explicit
                # replacement request; all URLs and targets are still validated.
                if (args['image_intent'] == 'replace'
                        and not args['image_replacements']):
                    assets = {item['url'] for item in resolved_uploads}
                    assets.update(url.rstrip('),.;，。！？)]') for url in re.findall(r'https?://[^\s<>\"\']+', operation_request_text))
                    if len(assets) == 1:
                        images = parse(html).body.find_all('img')
                        if not images:
                            raise ValueError('当前详情没有可替换的图片。')
                        target_images = []
                        if args.get('target_selector'):
                            try:
                                target_images = [node for node in parse(html).select(args['target_selector'])
                                                 if node.name == 'img']
                            except Exception:
                                target_images = []
                        if not target_images and len(images) == 1:
                            target_images = [images[0]]
                        if len(target_images) != 1:
                            raise ValueError('当前页面有多张图片，请说明要替换哪一张。')
                        args['image_replacements'] = [{'selector': selector_for_node(html, target_images[0]),
                                                       'src': next(iter(assets)), 'alt': None}]
                    else:
                        raise ValueError('请上传一张图片或提供唯一的图片地址后再替换。')

                # The Agent's explicit image_insertions field is the semantic
                # task decision. The backend validates authorization and URLs
                # below instead of re-classifying the same request with a
                # second, narrower keyword list.
                if (args['image_intent'] == 'insert' or args['image_insertions']) and has_content(html):
                    uploaded_urls = list(dict.fromkeys(
                        item.get('url') for item in resolved_uploads
                        if isinstance(item, dict) and isinstance(item.get('url'), str) and item.get('url')))
                    supplied_urls = set(uploaded_urls)
                    explicit_urls = {
                        url.rstrip('),.;，。！？)]')
                        for url in re.findall(r'https?://[^\s<>\"\']+', operation_request_text)
                    }
                    allowed_urls = supplied_urls | explicit_urls
                    if not args['image_insertions']:
                        if len(allowed_urls) == 1:
                            insertion_urls = list(allowed_urls)
                        elif len(allowed_urls) > 1 and re.search(r'(?:全部|所有|这些图片|这几张图|all images)', operation_request_text, re.I):
                            insertion_urls = list(dict.fromkeys([*uploaded_urls, *sorted(explicit_urls)]))
                        elif len(allowed_urls) > 1:
                            raise ValueError('本轮有多张图片，请说明插入哪张，或确认全部插入。')
                        else:
                            raise ValueError('请先上传要插入的图片，或提供该图片的完整地址。')
                        args['image_insertions'] = [{'src': url, 'alt': ''} for url in insertion_urls]
                    else:
                        requested_urls = [item['src'] for item in args['image_insertions']]
                        if any(url not in allowed_urls for url in requested_urls):
                            raise ValueError('新增图片必须使用本轮上传或用户明确提供的图片地址。')
                        if len(requested_urls) != len(set(requested_urls)):
                            raise ValueError('同一张图片不能在本次操作中重复插入。')
                        args['image_insertions'] = [{'src': url, 'alt': ''} for url in requested_urls]
                    if not args.get('image_target_selector'):
                        args['image_target_selector'] = (args.get('layout_target_selector')
                                                         or args.get('target_selector', ''))
                elif args['image_insertions']:
                    raise ValueError('新增图片参数与本轮明确要求不一致，未创建操作。')

                if args.get('scoped_layout_after'):
                    # For a named module, the document structure is the
                    # deterministic source of its exact range. Use that range
                    # instead of forwarding selectors the Agent may have
                    # guessed incorrectly; this preserves rather than widens
                    # the user's named scope.
                    has_range = bool(args.get('layout_range_start_selector')
                                     and args.get('layout_range_end_selector'))
                    has_target = bool(args.get('layout_target_selector'))
                    scope_request = layout_resolution_request(
                        active_request, args.get('layout_requirements'), args.get('requirements'))
                    module_range = resolve_module_layout_range(html, scope_request)
                    if has_range:
                        try:
                            validation_html, layout_selector = wrap_target_range(
                                html, args['layout_range_start_selector'], args['layout_range_end_selector'])
                        except ValueError:
                            validation_html, layout_selector = html, ''
                            has_range = False
                    else:
                        validation_html, layout_selector = html, ''
                    if not has_range and module_range:
                        args['layout_range_start_selector'] = module_range['start_selector']
                        args['layout_range_end_selector'] = module_range['end_selector']
                        args['layout_target_selector'] = module_range['container_selector']
                        if args['layout_range_start_selector'] and args['layout_range_end_selector']:
                            try:
                                validation_html, layout_selector = wrap_target_range(
                                    html, args['layout_range_start_selector'],
                                    args['layout_range_end_selector'])
                            except ValueError:
                                validation_html, layout_selector = html, ''
                        else:
                            layout_selector = args.get('layout_target_selector', '')
                        has_range = bool(layout_selector and module_range.get('start_selector'))
                    if not layout_selector:
                        proposed_target = (args.get('layout_target_selector')
                                           or (args.get('target_selector', '')
                                               if args['task_type'] == 'modify' else ''))
                        if proposed_target:
                            try:
                                matches = parse(validation_html).select(proposed_target)
                            except Exception:
                                matches = []
                            if len(matches) == 1 and matches[0].name not in {'html', 'head', 'body'}:
                                layout_selector = proposed_target
                    if not layout_selector:
                        await resolve_layout_scope_failure(
                            args, '无法从当前 HTML 中解析出唯一的局部排版目标。')
                        return
                    try:
                        final_scope_matches = parse(validation_html).select(layout_selector)
                    except Exception:
                        final_scope_matches = []
                    if len(final_scope_matches) != 1 or final_scope_matches[0].name in {'html', 'head', 'body'}:
                        await resolve_layout_scope_failure(
                            args, '解析后的排版范围没有唯一匹配当前 HTML 内容。')
                        return
                    args['layout_target_selector'] = stable_target_selector(validation_html, layout_selector)
                    if args.get('content_target_is_layout_range'):
                        args['target_selector'] = args['layout_target_selector']
                    if args.get('image_insertions') and not args.get('image_target_selector'):
                        args['image_target_selector'] = args['layout_target_selector']

                if args.get('image_insertions'):
                    image_selector = args.get('image_target_selector') or args.get('target_selector', '')
                    if not image_selector and args['task_type'] == 'relayout':
                        image_selector = ''  # The confirmed page-level reformat chooses the position.
                    elif not image_selector:
                        raise ValueError('局部图片插入需要明确的内容位置。')
                    if not image_selector:
                        args['image_target_selector'] = ''
                    else:
                        try:
                            image_targets = parse(validation_html).select(image_selector)
                        except Exception as exc:
                            raise ValueError('图片插入位置无法解析，请明确目标内容。') from exc
                        if (len(image_targets) != 1
                                or image_targets[0].name in {'html', 'head', 'body'}):
                            raise ValueError('图片插入位置必须唯一匹配一个内容区域。')
                        args['image_target_selector'] = stable_target_selector(validation_html, image_selector)

                # Preserve the programmatic static-style path when the Agent
                # expresses a pure, valid CSS edit. No model HTML generation.
                if (args['task_type'] == 'modify' and not args['text_edits']
                        and not args.get('link_updates') and not args['image_replacements']
                        and not args['scoped_layout_after']):
                    if args['style_rules']:
                        for rule in args['style_rules']:
                            validate_style_changes(rule['style_changes'])
                        # Multi-target style operations carry their complete
                        # scope in style_rules; avoid a conflicting single-target field.
                        args['target_selector'] = ''
                        args['style_changes'] = {}
                        args['style_only'] = True
                    elif args['style_changes'] and args['target_selector']:
                        validate_style_changes(args['style_changes'])
                        args['style_only'] = True

                if args['image_replacements']:
                    from .validation import validate_image_replacements
                    validate_image_replacements(html, args['image_replacements'])
                    user_history = '\n'.join(item['content'] for item in session.history if item.get('role') == 'user')
                    allowed_urls = {image['url'] for image in resolved_uploads}
                    allowed_urls.update(re.findall(r'/uploads/[0-9a-f]{32}\.(?:png|jpg|webp)', user_history))
                    allowed_urls.update(url.rstrip('),.;，。！？)]') for url in re.findall(r'https?://[^\s<>\"\']+', user_history))
                    if any(item['src'] not in allowed_urls for item in args['image_replacements']):
                        raise ValueError('只能使用本轮上传或用户明确提供的图片地址。')

                if args['image_intent'] == 'delete' and not args['image_deletions']:
                    existing_images = parse(html).body.find_all('img')
                    selected_images = []
                    if args.get('target_selector'):
                        try:
                            selected_images = [node for node in parse(html).select(args['target_selector'])
                                               if node.name == 'img']
                        except Exception:
                            selected_images = []
                    if not selected_images and len(existing_images) == 1:
                        selected_images = [existing_images[0]]
                    if len(selected_images) != 1:
                        raise ValueError('当前详情有多张图片，请说明要删除哪一张。')
                    args['image_deletions'] = [
                        {'selector': selector_for_node(html, selected_images[0])}
                    ]

                if args['image_deletions']:
                    if args['image_intent'] not in {'delete', 'mixed'}:
                        raise ValueError('删除图片必须由本轮需求明确授权；当前内容未修改。')
                    from .validation import validate_image_deletions
                    validate_image_deletions(html, args['image_deletions'])
                    for deletion in args['image_deletions']:
                        deletion['selector'] = stable_target_selector(html, deletion['selector'])
                    deletion_selectors = sorted(item['selector'] for item in args['image_deletions'])

                if args['image_replacements'] and args['image_deletions']:
                    replacement_targets = {item['selector'] for item in args['image_replacements']}
                    deletion_targets = {item['selector'] for item in args['image_deletions']}
                    if replacement_targets & deletion_targets:
                        raise ValueError('同一张图片不能在本次操作中同时替换和删除。')

                if args['target_selector'] and not args['image_replacements'] and not args['image_deletions']:
                    try:
                        matches = parse(validation_html).select(args['target_selector'])
                    except Exception as exc:
                        raise ValueError('助手提出的目标范围无法解析，请明确修改目标。') from exc
                    if len(matches) != 1 and not args.get('style_rules'):
                        raise ValueError('助手提出的目标范围无法唯一定位；为避免扩大修改范围，请明确目标。')
                    if len(matches) == 1:
                        args['target_selector'] = stable_target_selector(validation_html, args['target_selector'])
                if args['style_rules']:
                    from .validation import validate_style_rules
                    validate_style_rules(html, args['style_rules'])
                    for rule in args['style_rules']:
                        rule['selector'] = stable_target_selector(html, rule['selector'])

                if args['task_type'] != 'describe':
                    if not has_content(html):
                        raise ValueError('请先添加内容，再修改或重新排版。')
                    if args.get('table_columns') is not None or args.get('table_column_additions'):
                        from .table_edit import (add_blank_table_columns, resize_table_columns,
                                                 validate_table_column_operations)
                        table_selector = (args.get('table_target_selector')
                                          or args.get('target_selector', ''))
                        candidate_table = html
                        if args.get('table_columns') is not None:
                            candidate_table = resize_table_columns(
                                candidate_table, table_selector, args['table_columns'])
                        if args.get('table_column_additions'):
                            candidate_table = add_blank_table_columns(
                                candidate_table, table_selector, args['table_column_additions'])
                        report = validate_table_column_operations(
                            html, candidate_table, table_selector,
                            args.get('table_columns'), args.get('table_column_additions') or [],
                        )
                        if not report['valid']:
                            raise ValueError('表格结构无法按确认方案执行：' + '；'.join(report['errors']))
                    else:
                        validate_operation(
                            validation_html, args['task_type'], args['target_selector'],
                            args['text_edits'], args['style_changes'], args['style_rules'],
                            args.get('image_replacements'), args.get('image_deletions'),
                            args.get('image_insertions'), args.get('image_target_selector'),
                            link_updates=args.get('link_updates'),
                        )
                    guard_completed_edits(html, args, session.completed, text)
                elif has_content(html):
                    whole_page_copy = (
                        args.get('content_scope') == 'whole_page'
                    )
                    if whole_page_copy:
                        args['target_selector'] = 'body'
                    elif not args['target_selector']:
                        resolved_target = resolve_description_target(html, active_request)
                        if resolved_target:
                            args['target_selector'] = resolved_target
                    try:
                        targets = parse(validation_html).select(args['target_selector']) if args['target_selector'] else []
                    except Exception:
                        targets = []
                    if len(targets) != 1:
                        reply = ('我理解你要生成或改写现有内容，但无法从当前页面唯一定位要编辑的部分。'
                                 '请告诉我对应的标题或粘贴需要处理的原文；其他已有内容没有修改。')
                        session.history.append({'role': 'assistant', 'content': reply})
                        self._reset_thread(session)
                        emit({'type': 'message', 'text': reply})
                        emit({'type': 'done'})
                        return
                    target = targets[0]
                # Freeze the resolved target before any authorized mutation can
                # change an attribute used by the original CSS selector.
                if args['image_replacements']:
                    for replacement in args['image_replacements']:
                        replacement['selector'] = stable_target_selector(html, replacement['selector'])
                elif args['style_rules']:
                    for rule in args['style_rules']:
                        rule['selector'] = stable_target_selector(html, rule['selector'])
                elif args['target_selector']:
                    args['target_selector'] = stable_target_selector(validation_html, args['target_selector'])
                if args.get('link_updates'):
                    from .validation import validate_link_updates
                    validate_link_updates(validation_html, args['link_updates'])
                    for update in args['link_updates']:
                        update['selector'] = stable_target_selector(validation_html, update['selector'])
                if args.get('relayout_after') and args.get('scoped_layout_after'):
                    raise ValueError('本次排版范围同时指定为整页和局部，请明确需要调整的范围。')
                if args['relayout_after'] and args['task_type'] not in {'describe', 'modify'}:
                    raise ValueError('后续整页排版必须先有文案或局部内容修改操作。')
                # Validate content edits against the exact authorized range
                # prepared above (including a scoped-layout wrapper), while
                # image/source authorization continues to use the original HTML.
                remaining_feedback = operation_proposal_feedback(
                    args, validation_html, active_request, resolved_uploads,
                    layout_scope_validated=True)
                if remaining_feedback:
                    logger.warning('Final proposal preflight rejected: session=%s feedback=%s',
                                   session.thread_id, remaining_feedback)
                    reply = ('我仍无法把方案与当前页面结构安全对应，本次没有创建编辑任务，页面内容未修改。'
                             '本轮处理已结束，请重新提交可执行的编辑需求。')
                    session.history.append({'role': 'assistant', 'content': reply})
                    self._reset_thread(session)
                    emit({'type': 'message', 'text': reply})
                    emit({'type': 'done'})
                    return
                if args['task_type'] == 'modify' and args['style_only']:
                    proposed_rules = args['style_rules'] or (
                        [{'selector': args['target_selector'], 'style_changes': args['style_changes']}]
                        if args['style_changes'] else [])
                    if style_rules_are_already_applied(html, proposed_rules):
                        applied_scope = style_rule_summary(proposed_rules)
                        applied_summary = f'{applied_scope}已经生效'
                        reply = f'我检查了当前 HTML：{applied_summary}，本次不会重复执行相同样式。'
                        session.history.append({'role': 'assistant', 'content': reply})
                        emit({'type': 'message', 'text': reply})
                        emit({'type': 'done'})
                        return
                # The Agent's plan is the user-facing contract; structured
                # fields are used only when the plan is missing or invalid.
                execution_plan = confirmation_summary(args.get('execution_plan'))
                args['execution_plan'] = execution_plan
                summary = build_confirmation_summary(args, validation_html)
                # This exact text is what the user approves. Keep it as the
                # canonical semantic acceptance contract through execution,
                # including when a safe fallback summary was needed.
                args['execution_plan'] = summary
                operation = {'id': str(uuid4()), **args, 'base_version': version, 'hash': digest(html), 'summary': summary, 'button': '开始生成'}
                session.task_context = record_proposal(session.task_context, args)
                operation['_task_context'] = session.task_context
                operation['_product_info'] = dict(ctx.product_info)
                operation['_product_fields'] = dict(ctx.product_fields)
                used_image_urls = set(args.get('reference_image_urls') or [])
                used_image_urls.update(item.get('src') for item in args.get('image_insertions') or [])
                used_image_urls.update(item.get('src') for item in args.get('image_replacements') or [])
                if args.get('image_intent') == 'page_asset':
                    used_image_urls.update(image.get('url') for image in resolved_uploads)
                used_images = [image for image in resolved_uploads
                               if image.get('url') in used_image_urls]
                if used_images:
                    operation['uploaded_images'] = used_images
                if (args.get('image_intent') in {'reference', 'presentation'}
                        and not args.get('image_insertions')
                        and not args.get('image_replacements')
                        and not args.get('image_deletions')):
                    # Reference assets survive confirmation and execution,
                    # but remain separate from URLs authorized for insertion.
                    operation['reference_only_images'] = True
                session.recent_uploads = []
                session.failed_task_context = None
                session.pending = operation
                session.pending_clarification = None
                session.clarification_used = False
                session.history.append({'role': 'assistant', 'content': summary})
                emit({'type': 'confirmation', 'operation': {k: v for k, v in operation.items()
                                                            if k not in {'hash', '_product_info', '_product_fields', '_task_context'}}})
            else:
                reply = result['messages'][-1].content
                if not isinstance(reply, str) or not reply.strip():
                    raise ValueError('助手未返回有效回复，请重新描述要求。')
                operation_payload = internal_operation_payload(reply)
                if operation_payload:
                    reply = internal_operation_recovery_reply(operation_payload)
                session.history.append({'role': 'assistant', 'content': reply})
                # The persisted graph state and session history otherwise both
                # carry prior turns, which can duplicate clarification context
                # on the next user message. Rebuild from the plain transcript.
                self._reset_thread(session)
                emit({'type': 'message', 'text': reply})
            emit({'type': 'done'})
        async for event in self._stream(sid, action):
            yield event

    async def confirm(self, sid, operation_id, html, version, product_info=None, user_context=None,
                      responsive_widths=None, product_fields=None, hermes_executor=None,
                      task_context=None):
        async def action(session, emit):
            op = session.pending
            if not op or op['id'] != operation_id:
                raise StaleOperationError('确认已失效或操作已执行，请重新描述需求。')
            if op['base_version'] != version or op['hash'] != digest(html) or session.html != html:
                raise ValueError('内容已变更，此次确认已失效，请基于最新内容重新提出需求。')
            args = GenerateArgs.model_validate(op).model_dump()
            session.pending = None  # Consume once, before any external API call.
            confirmed_task_context = task_context or op.get('_task_context') or session.task_context or {}
            confirmed_task_context = record_confirmation(confirmed_task_context, args)
            session.task_context = confirmed_task_context
            ctx = RunContext(source=html, emit=emit, authorized=args, viewport_width=session.viewport_width,
                             responsive_widths=responsive_widths if responsive_widths is not None else session.responsive_widths,
                             product_info=(product_info if product_info is not None else
                                           op.get('_product_info', {})),
                             product_fields=(product_fields if product_fields is not None else
                                             op.get('_product_fields', {})),
                             user_context=user_context if user_context is not None else [item['content'] for item in session.history if item.get('role') == 'user'][-6:],
                             uploaded_images=op.get('uploaded_images', []),
                             task_context=confirmed_task_context)
            session.failed_repair = None
            hermes_report = None
            if self.settings.agent_runtime == 'hermes':
                # Hermes only proposed the operation. The API confirmation and
                # immutable snapshot authorize this single backend execution.
                if ctx.authorized != args or ctx.generation_count:
                    raise ValueError('生成未获得本次操作授权，或该操作已执行。')
                ctx.generation_count += 1
                try:
                    if hermes_executor:
                        hermes_report = await hermes_executor(ctx, args, None)
                    else:
                        ctx.trace.append('generate_html')
                        await self.execute(ctx, args)
                except Exception:
                    session.trace.extend(ctx.trace)
                    session.failed_repair = ctx.last_repair
                    raise
                result = {'messages': [], '__interrupt__': []}
            else:
                result = await self._run_agent(Command(resume={'decisions': [{'type': 'edit', 'edited_action': {'name': 'generate_html', 'args': args}}]}), session, ctx)
            session.trace.extend(ctx.trace)
            if result.get('__interrupt__'):
                raise ValueError('助手提出了额外操作，未应用内容，请重新发起需求。')
            if ctx.failure or not ctx.candidate:
                session.failed_repair = ctx.last_repair
                raise ValueError(ctx.failure or '未获得有效 HTML，原内容已保留。')
            # Mandatory final gate also runs if an Agent/tool forgot to validate.
            report = hermes_report or validate_final_candidate(ctx, args, html)
            if not report['valid']:
                raise ValueError('最终校验未通过，已按本任务修复预算完成处理，原内容已保留：' + '；'.join(report['errors']))
            ctx.candidate = unwrap_operation_range_marker(ctx.candidate, args)
            session.html = ctx.candidate
            session.version = version + 1
            session.completed.append({'version': session.version, **args})
            reply = ('排版已完成，原有内容已保留。' if args['task_type'] == 'relayout' else
                     '文案已生成，修改与内容范围校验均已通过。' if args['task_type'] == 'describe' else
                     '修改已完成，已通过内容与修改范围校验。')
            session.history.append({'role': 'assistant', 'content': reply})
            emit({'type': 'applied', 'html': ctx.candidate, 'base_version': version, 'version': session.version, 'text': reply, 'validation': report, 'tool_trace': ctx.trace})
            # Next turn receives latest HTML and concise conversation, not old large HTML snapshots.
            self._reset_thread(session)
            emit({'type': 'done'})
        async for event in self._stream(sid, action):
            yield event
