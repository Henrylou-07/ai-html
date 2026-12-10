"""Deterministic HTML checks; never trust a model's claim of successful validation."""
import re
from collections import Counter
from urllib.parse import urlsplit

import html5lib
import tinycss2
from bs4 import BeautifulSoup, Comment, NavigableString, Tag


ALLOWED = set('html head meta title body main article section header footer nav aside address div span p h1 h2 h3 h4 h5 h6 a img picture source ul ol li strong b em i u s small sub sup br hr table thead tbody tfoot tr th td caption colgroup col blockquote pre code dl dt dd figure figcaption details summary time abbr mark cite q dfn var samp kbd'.split())


def parse(html):
    return BeautifulSoup(html, 'html5lib')


def stable_target_selector(html, selector):
    """Resolve a selector against source HTML, then encode target identity by structure.

    Attribute-based selectors can stop matching after an authorized edit changes
    style, class, or src. Structural paths remain stable for scoped edits because
    the target is replaced in place and content outside it is protected.
    """
    if not isinstance(selector, str) or not selector or len(selector) > 300:
        return selector
    doc = parse(html)
    try:
        nodes = doc.select(selector)
    except Exception:
        return selector
    if not nodes:
        return selector

    paths = []
    for node in nodes:
        segments = []
        current = node
        while current is not None and current.name != 'body':
            parent = current.parent
            if not getattr(parent, 'name', None):
                segments = []
                break
            same_type = parent.find_all(current.name, recursive=False)
            position = next((index for index, sibling in enumerate(same_type, 1)
                             if sibling is current), None)
            if position is None:
                segments = []
                break
            segments.append(f'{current.name}:nth-of-type({position})')
            current = parent
        if current is None or current.name != 'body' or not segments:
            return selector
        paths.append('body > ' + ' > '.join(reversed(segments)))

    stable = ', '.join(dict.fromkeys(paths))
    if len(stable) > 300:
        return selector
    try:
        resolved = doc.select(stable)
    except Exception:
        return selector
    if len(resolved) != len(nodes) or any(left is not right for left, right in zip(resolved, nodes)):
        return selector
    return stable


def has_content(html):
    doc = parse(html)
    return bool(doc.body.get_text(strip=True) or doc.body.find('img'))


def words(text):
    return Counter(re.findall(r'\w+|[^\w\s]', text, re.UNICODE))


def content_words(doc):
    return words(' '.join(text_blocks(doc)))


def text_blocks(doc):
    # Keep inline formatting in one phrase, but split at actual block and flex/grid
    # item boundaries. Grouping by the nearest block-tag parent joins unrelated
    # display:block spans (or text on either side of a nested block) into a phrase
    # that cannot be moved during a valid visual relayout.
    block_tags = {'body', 'article', 'section', 'div', 'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'td', 'th', 'caption', 'figcaption', 'dt', 'dd', 'blockquote', 'pre', 'main', 'header', 'footer', 'nav', 'aside', 'address', 'figure', 'details', 'summary'}
    block_displays = {'block', 'flow-root', 'flex', 'grid', 'list-item', 'table', 'table-row', 'table-cell', 'table-caption'}
    current = []
    blocks = []

    def flush():
        value = re.sub(r'\s+', ' ', ''.join(current)).strip()
        current.clear()
        if value:
            blocks.append(value)

    def display_value(tag):
        # Use the last inline display declaration, matching CSS cascade order.
        display = None
        for item in tinycss2.parse_declaration_list(tag.get('style', ''), skip_whitespace=True, skip_comments=True):
            if getattr(item, 'type', None) == 'declaration' and item.lower_name == 'display':
                display = tinycss2.serialize(item.value).strip().lower()
        return display

    def visit(node, flex_item=False):
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            current.append(str(node))
            return
        if not getattr(node, 'name', None):
            return
        display = display_value(node)
        is_block = node.name in block_tags or display in block_displays or flex_item
        if is_block:
            flush()
        is_flex_container = display in {'flex', 'inline-flex', 'grid', 'inline-grid'}
        for child in node.children:
            if is_flex_container and getattr(child, 'name', None):
                visit(child, flex_item=True)
            else:
                visit(child)
        if is_block:
            flush()

    visit(doc.body)
    flush()
    return blocks


def declarations(style):
    values = tinycss2.parse_declaration_list(style, skip_whitespace=True, skip_comments=True)
    if any(value.type != 'declaration' for value in values):
        raise ValueError('inline style 包含无效的 CSS 声明。')
    return values


def css_value(value):
    return tinycss2.serialize(tinycss2.parse_component_value_list(value)).strip().lower()


def validate_style_changes(changes):
    for name, value in changes.items():
        if (not isinstance(name, str) or not re.fullmatch(r'(?:--[a-zA-Z0-9_-]+|-?[a-zA-Z][a-zA-Z0-9-]*)', name)
                or not isinstance(value, str) or not value.strip() or len(value) > 500):
            raise ValueError('CSS 属性名或样式值格式无效。')
        parsed = declarations(f'{name}:{value}')
        if len(parsed) != 1 or parsed[0].lower_name != name or parsed[0].important:
            raise ValueError('每个样式值必须是单一 CSS 值，不能插入其他声明。')
        probe = parse('<html><body><p>probe</p></body></html>')
        probe.p['style'] = f'{name}:{value}'
        if safety_errors(probe):
            raise ValueError('包含不支持的样式值。')


def validate_style_rules(html, rules):
    if not isinstance(rules, list) or not rules or len(rules) > 12:
        raise ValueError('样式规则为空或超过允许数量。')
    doc = parse(html)
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) - {'selector', 'style_changes'}:
            raise ValueError('样式规则格式无效。')
        selector = rule.get('selector')
        changes = rule.get('style_changes')
        if not isinstance(selector, str) or not isinstance(changes, dict) or not changes:
            raise ValueError('每条样式规则都需要选择器和样式值。')
        if not selector or len(selector) > 300:
            raise ValueError('请明确需要修改的目标范围。')
        validate_style_changes(changes)
        try:
            nodes = doc.select(selector)
        except Exception as exc:
            raise ValueError('目标选择器无效，请明确修改位置。') from exc
        if not nodes or any(node.name in {'html', 'head'} or
                            (node.name != 'body' and node.find_parent('body') is None) for node in nodes):
            raise ValueError('目标范围不存在或覆盖整篇文档，请明确具体修改区域。')
        if document_wide(nodes, doc) and len(changes) != 1:
            raise ValueError('修改范围覆盖整篇详情，请选择具体区域或仅设置一个样式。')
        # Overlapping selectors are intentional in a visual hierarchy: a broad
        # section rule may be followed by a card or heading override. The style
        # applicator resolves these in list order, so this validator checks each
        # declaration for safety without treating nested overrides as ambiguity.
    return rules


def apply_style_rules_to_doc(doc, rules):
    for rule in rules:
        for target in doc.select(rule['selector']):
            for index, node in enumerate([target, *target.find_all(True)]):
                old = declarations(node.get('style', ''))
                names = {declaration.lower_name for declaration in old}
                updates = {}
                for name, value in rule['style_changes'].items():
                    resetters = {'all'}
                    if name in {'font-family', 'font-size', 'font-weight', 'line-height'}:
                        resetters.add('font')
                    if name == 'background-color':
                        resetters.add('background')
                    if index == 0 or name in names or names.intersection(resetters) or (node.name == 'a' and name == 'color'):
                        important = any(d.important for d in old if d.lower_name == name or d.lower_name in resetters)
                        updates[name] = value + (' !important' if important else '')
                if updates:
                    kept = tinycss2.serialize([decl for decl in old if decl.lower_name not in updates]).strip()
                    if kept and not kept.endswith(';'):
                        kept += ';'
                    node['style'] = kept + ''.join(f'{name}:{value};' for name, value in updates.items())
    return doc


def document_wide(nodes, doc):
    body_words = content_words(doc)
    return any(n.name in {'body', 'main', 'article'} or (n.name not in {'img', 'a', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'li', 'td', 'th'} and body_words and words(n.get_text(' ', strip=True)) == body_words) for n in nodes)


def validate_scope(html, task_type, selector, style_changes=None, allow_document_wide_exact_edit=False):
    style_changes = style_changes or {}
    validate_style_changes(style_changes)
    if task_type == 'relayout':
        if style_changes:
            raise ValueError('整体重排不使用单项样式修改字段。')
        return []
    if not selector or len(selector) > 300:
        raise ValueError('请明确需要修改的目标范围。')
    doc = parse(html)
    try:
        nodes = doc.select(selector)
    except Exception as exc:
        raise ValueError('目标选择器无效，请明确修改位置。') from exc
    if not nodes or any(n.name in {'html', 'head'} or (n.name != 'body' and n.find_parent('body') is None) for n in nodes):
        raise ValueError('目标范围不存在或覆盖整篇文档，请明确具体修改区域。')
    if (document_wide(nodes, doc) and len(style_changes) != 1
            and not allow_document_wide_exact_edit):
        raise ValueError('修改范围覆盖整篇详情，请选择具体区域或使用重新排版。')
    if any(parent in nodes for node in nodes for parent in node.parents):
        raise ValueError('目标范围相互重叠，请选择具体区域。')
    return nodes


def apply_authorized_edits(doc, selector, edits):
    """Apply exact text replacements inside the approved scope only.

    Recompute the expected document first: subtracting tokens cannot represent a
    Chinese substring replacement or a replacement inside an English word. All
    non-overlapping matches within each confirmed target are replaced; validation
    later compares the complete result with this deterministic expected document.
    """
    targets = doc.select(selector)
    for edit in edits:
        old, new = edit.get('old', ''), edit.get('new', '')
        changed = False
        for target in targets:
            nodes = [node for node in target.find_all(string=True) if not isinstance(node, Comment)]
            text = ''.join(str(node) for node in nodes)
            starts = []
            cursor = 0
            while old and (start := text.find(old, cursor)) >= 0:
                starts.append(start)
                cursor = start + len(old)
            for start in reversed(starts):
                nodes = [node for node in target.find_all(string=True) if not isinstance(node, Comment)]
                position = 0
                spans = []
                current_text = ''.join(str(node) for node in nodes)
                old_end = start + len(old)
                if old_end > len(current_text) or current_text[start:old_end] != old:
                    continue

                prefix = 0
                while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
                    prefix += 1
                suffix = 0
                while (suffix < min(len(old) - prefix, len(new) - prefix)
                       and old[len(old) - suffix - 1] == new[len(new) - suffix - 1]):
                    suffix += 1
                changed_start = start + prefix
                changed_end = old_end - suffix
                replacement = new[prefix:len(new) - suffix if suffix else len(new)]
                for node in nodes:
                    value = str(node)
                    node_start, node_end = position, position + len(value)
                    spans.append((node, value, node_start, node_end))
                    position = node_end
                # Put newly authored text at the first changed character so it
                # inherits only that character's inline formatting. Keep all
                # untouched text nodes in place, including nodes after the edit.
                anchor_span = next((span for span in spans
                                    if span[2] <= changed_start < span[3]), None)
                if anchor_span is None:
                    anchor_span = next((span for span in spans if span[2] == changed_start), None)
                if anchor_span is None and spans and changed_start == spans[-1][3]:
                    anchor_span = spans[-1]
                if anchor_span is None:
                    continue
                anchor, anchor_value, anchor_start, anchor_end = anchor_span
                local_start = max(0, min(len(anchor_value), changed_start - anchor_start))
                local_end = max(local_start, min(len(anchor_value), changed_end - anchor_start))
                for node, value, node_start, node_end in spans:
                    if node is anchor:
                        node.replace_with(NavigableString(
                            value[:local_start] + replacement + value[local_end:]
                        ))
                    elif node_start < changed_end and node_end > changed_start:
                        # Remove only the matched portion; if the formatting
                        # node contains an unchanged prefix or suffix, retain it.
                        left_end = max(0, min(len(value), changed_start - node_start))
                        right_start = max(0, min(len(value), changed_end - node_start))
                        retained = value[:left_end] + value[right_start:]
                        if retained:
                            node.replace_with(NavigableString(retained))
                        else:
                            node.extract()
                changed = True
        if not changed:
            raise ValueError('授权替换的原文在当前目标中不存在；已完成任务不能重放。')
    return doc


def validate_operation(source, task_type, selector, edits=None, style_changes=None, style_rules=None,
                       image_replacements=None, image_deletions=None, image_insertions=None,
                       image_target_selector=None, link_updates=None):
    """Validate confirmed parameters without using the primary task as a router."""
    edits = edits or []
    style_changes = style_changes or {}
    style_rules = style_rules or []
    image_replacements = image_replacements or []
    image_deletions = image_deletions or []
    image_insertions = image_insertions or []
    link_updates = link_updates or []

    if task_type not in {'modify', 'relayout', 'describe'}:
        raise ValueError('不支持的编辑操作类型。')
    if image_replacements:
        validate_image_replacements(source, image_replacements)
    if link_updates:
        validate_link_updates(source, link_updates)
    if image_deletions:
        validate_image_deletions(source, image_deletions)
    if image_replacements and image_deletions:
        doc = parse(source)
        replaced = {id(doc.select_one(item['selector'])) for item in image_replacements}
        deleted = {id(doc.select_one(item['selector'])) for item in image_deletions}
        if replaced & deleted:
            raise ValueError('同一张图片不能在本次操作中同时替换和删除。')

    if task_type in {'relayout', 'describe'} and not any(
            (edits, style_changes, style_rules, image_replacements,
             image_deletions, image_insertions, link_updates)):
        return

    if style_rules:
        validate_style_rules(source, style_rules)
        if style_changes:
            raise ValueError('单目标样式与多目标样式参数不能同时设置。')

    # Image-only actions are already uniquely scoped by their own selectors.
    # Text/style work still needs a single non-overlapping content scope.
    needs_content_scope = bool(edits or style_changes or not style_rules and not (
        image_replacements or image_deletions or image_insertions or link_updates))
    if needs_content_scope:
        exact_edit_scope = bool(edits) and not (style_changes or style_rules or image_insertions)
        nodes = validate_scope(source, 'modify', selector, style_changes,
                               allow_document_wide_exact_edit=exact_edit_scope)
        if edits:
            apply_authorized_edits(parse(source), selector, edits)
    if image_insertions:
        if task_type == 'relayout' and not (image_target_selector or selector):
            # A confirmed whole-page reformat may choose the best insertion
            # point from the page composition; local insertions still need an
            # explicit, uniquely scoped target.
            return
        doc = parse(source)
        try:
            targets = doc.select(image_target_selector or selector)
        except Exception as exc:
            raise ValueError('图片插入位置无效。') from exc
        if len(targets) != 1 or targets[0].name in {'html', 'head', 'body'}:
            raise ValueError('图片插入位置必须唯一指向一个内容节点。')


def validate_image_replacements(source, replacements):
    """Authorize explicit src changes only when each selector names one img."""
    if not isinstance(replacements, list) or not replacements:
        raise ValueError('图片替换信息为空。')
    doc = parse(source)
    seen = set()
    for replacement in replacements:
        if not isinstance(replacement, dict) or set(replacement) - {'selector', 'src', 'alt'}:
            raise ValueError('图片替换参数格式无效。')
        selector, src = replacement.get('selector'), replacement.get('src')
        if not isinstance(selector, str) or not selector or len(selector) > 300 or not isinstance(src, str) or not src.strip() or len(src) > 2048:
            raise ValueError('请提供要替换的图片及新图片地址。')
        try:
            nodes = doc.select(selector)
        except Exception as exc:
            raise ValueError('图片定位条件无效，请指出要替换的图片。') from exc
        if len(nodes) != 1 or nodes[0].name != 'img':
            raise ValueError('图片定位必须唯一指向一张图片。')
        if id(nodes[0]) in seen:
            raise ValueError('同一张图片不能重复指定。')
        seen.add(id(nodes[0]))
        parsed = urlsplit(src)
        if parsed.scheme:
            if parsed.scheme.lower() not in {'http', 'https'} or not parsed.netloc or parsed.username or parsed.password:
                raise ValueError('新图片地址必须是安全的 HTTP 或 HTTPS 地址。')
        elif not re.fullmatch(r'/uploads/[0-9a-f]{32}\.(?:png|jpg|webp)', parsed.path):
            raise ValueError('本地图片地址无效。')
        if replacement.get('alt') is not None and (not isinstance(replacement['alt'], str) or len(replacement['alt']) > 500):
            raise ValueError('图片替代文本最多 500 个字符。')


def validate_link_updates(source, updates):
    """Authorize explicit href changes to uniquely selected existing anchors."""
    if not isinstance(updates, list) or not updates:
        raise ValueError('链接修改信息为空。')
    doc = parse(source)
    seen = set()
    for update in updates:
        if not isinstance(update, dict) or set(update) != {'selector', 'href'}:
            raise ValueError('链接修改参数格式无效。')
        selector, href = update.get('selector'), update.get('href')
        if (not isinstance(selector, str) or not selector or len(selector) > 300
                or not isinstance(href, str) or not href.strip() or len(href) > 2048
                or any(ord(char) < 32 for char in href)):
            raise ValueError('请提供目标链接及有效的新地址。')
        try:
            nodes = doc.select(selector)
        except Exception as exc:
            raise ValueError('链接定位条件无效，请指出要修改的链接。') from exc
        if len(nodes) != 1 or nodes[0].name != 'a':
            raise ValueError('链接定位必须唯一指向一个现有链接。')
        if id(nodes[0]) in seen:
            raise ValueError('同一链接不能重复指定。')
        seen.add(id(nodes[0]))
        parsed = urlsplit(href.strip())
        if parsed.scheme:
            scheme = parsed.scheme.lower()
            if scheme in {'http', 'https'}:
                if not parsed.netloc or parsed.username or parsed.password:
                    raise ValueError('链接地址必须是安全的 HTTP 或 HTTPS 地址。')
            elif scheme not in {'mailto', 'tel'} or not parsed.path:
                raise ValueError('链接地址包含不支持的协议。')
        elif href.strip().startswith('//'):
            parsed = urlsplit('https:' + href.strip())
            if not parsed.netloc or parsed.username or parsed.password:
                raise ValueError('链接地址格式无效。')


def apply_link_updates(doc, updates=None):
    """Apply only authorized href changes, preserving link labels and attributes."""
    updates = updates or []
    if updates:
        validate_link_updates(str(doc), updates)
    targets = [(doc.select_one(item['selector']), item['href']) for item in updates]
    if any(node is None for node, _ in targets):
        raise ValueError('链接目标已变化，请重新确认。')
    for node, href in targets:
        node['href'] = href
    return doc


def validate_image_deletions(source, deletions):
    """Require every deletion selector to identify one existing image only."""
    if not isinstance(deletions, list) or not deletions:
        raise ValueError('图片删除信息为空。')
    doc = parse(source)
    seen = set()
    for deletion in deletions:
        if not isinstance(deletion, dict) or set(deletion) != {'selector'}:
            raise ValueError('图片删除参数格式无效。')
        selector = deletion.get('selector')
        if not isinstance(selector, str) or not selector or len(selector) > 300:
            raise ValueError('请提供要删除的图片位置。')
        try:
            nodes = doc.select(selector)
        except Exception as exc:
            raise ValueError('图片定位条件无效，请指出要删除的图片。') from exc
        if len(nodes) != 1 or nodes[0].name != 'img':
            raise ValueError('图片定位必须唯一指向一张图片。')
        if id(nodes[0]) in seen:
            raise ValueError('同一张图片不能重复指定。')
        seen.add(id(nodes[0]))


def apply_image_deletions(doc, deletions):
    nodes = [doc.select_one(deletion['selector']) for deletion in deletions or []]
    if any(node is None for node in nodes):
        raise ValueError('图片删除目标已变化。')
    for node in nodes:
        node.decompose()
    return doc


def selector_for_node(html, node):
    """Build a stable positional selector for a node when the document has no useful id."""
    doc = parse(html)
    segments = []
    current = node
    while current and current.name != 'html':
        same_type = [sibling for sibling in current.parent.find_all(current.name, recursive=False)] if current.parent else [current]
        segments.append(f'{current.name}:nth-of-type({same_type.index(current) + 1})')
        if current.name == 'body':
            break
        current = current.parent
    selector = ' > '.join(reversed(segments))
    if len(doc.select(selector)) != 1:
        raise ValueError('无法唯一定位要替换的图片。')
    return selector


def apply_image_replacements(doc, replacements):
    resolved = [(doc.select_one(replacement['selector']), replacement)
                for replacement in replacements or []]
    if any(node is None for node, _ in resolved):
        raise ValueError('图片替换目标已变化。')
    for node, replacement in resolved:
        node['src'] = replacement['src']
        if 'alt' in replacement and replacement['alt'] is not None:
            node['alt'] = replacement['alt']
    return doc


def apply_image_insertions(doc, selector, insertions, requirements=''):
    """Insert explicitly authorized images beside a unique content anchor."""
    if not selector:
        raise ValueError('插入图片需要明确的内容位置。')
    try:
        targets = doc.select(selector)
    except Exception as exc:
        raise ValueError('图片插入位置无效。') from exc
    if len(targets) != 1 or targets[0].name in {'html', 'head', 'body'}:
        raise ValueError('图片插入位置必须唯一指向一个内容节点。')
    return _insert_images_at_target(doc, targets[0], insertions, requirements)


def _insert_images_at_target(doc, target, insertions, requirements=''):
    before = None
    if target.name in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
        # A heading used to identify a requested module means its content
        # range. Place the image at that section's end when the request says
        # to put it after the section body; otherwise place it directly below
        # the heading.
        after_section = bool(re.search(
            r'(?:正文|段落|内容|模块).{0,24}(?:之后|后面|下面|下方|末尾|结束)|'
            r'(?:after|below).{0,32}(?:section|paragraphs?|content)',
            str(requirements or ''), re.I,
        ))
        if after_section:
            level = int(target.name[1])
            for sibling in target.find_next_siblings():
                if isinstance(sibling, Tag) and sibling.name in {'h1','h2','h3','h4','h5','h6'} and int(sibling.name[1]) <= level:
                    before = sibling
                    break
            if before is None:
                before = None  # Append after the final node in the section.
        else:
            before = target.find_next_sibling()
    for insertion in insertions or []:
        src = insertion.get('src', '') if isinstance(insertion, dict) else ''
        if not isinstance(src, str) or not src:
            raise ValueError('新增图片必须来自已授权的图片素材。')
        image = doc.new_tag('img', src=src, alt='')
        image['style'] = ('display:block;width:100%;max-width:100%;height:auto;'
                          'object-fit:contain;box-sizing:border-box;margin:16px 0;')
        if before is not None:
            before.insert_before(image)
        elif target.name in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'} and re.search(
                r'(?:正文|段落|内容|模块).{0,24}(?:之后|后面|下面|下方|末尾|结束)|'
                r'(?:after|below).{0,32}(?:section|paragraphs?|content)',
                str(requirements or ''), re.I):
            target.parent.append(image)
        elif target.has_attr('data-uee-local-range'):
            # Synthetic range wrappers delimit the user's confirmed local
            # layout target. Appending to the wrapper keeps an authorized
            # insertion inside that same scope when the range is unwrapped.
            target.append(image)
        else:
            target.insert_after(image)
    return doc


def apply_image_operations(doc, selector='', replacements=None, insertions=None,
                           deletions=None, requirements=''):
    """Apply a confirmed set of image changes against selectors from one source DOM."""
    replacements = replacements or []
    insertions = insertions or []
    deletions = deletions or []
    if replacements:
        validate_image_replacements(str(doc), replacements)
    if deletions:
        validate_image_deletions(str(doc), deletions)

    replacement_nodes = [(doc.select_one(item['selector']), item) for item in replacements]
    deletion_nodes = [doc.select_one(item['selector']) for item in deletions]
    if any(node is None for node, _ in replacement_nodes) or any(node is None for node in deletion_nodes):
        raise ValueError('图片目标已变化，请重新确认后再试。')
    if {id(node) for node, _ in replacement_nodes} & {id(node) for node in deletion_nodes}:
        raise ValueError('同一张图片不能在本次操作中同时替换和删除。')

    insertion_target = None
    if insertions:
        if not selector:
            raise ValueError('插入图片需要明确的内容位置。')
        try:
            targets = doc.select(selector)
        except Exception as exc:
            raise ValueError('图片插入位置无效。') from exc
        if len(targets) != 1 or targets[0].name in {'html', 'head', 'body'}:
            raise ValueError('图片插入位置必须唯一指向一个内容节点。')
        insertion_target = targets[0]
        if any(node is insertion_target or insertion_target in node.parents for node in deletion_nodes):
            raise ValueError('图片插入位置不能同时被本次操作删除。')

    # Resolve all targets before changing the tree so nth-of-type selectors do
    # not drift when an operation inserts or removes an earlier sibling.
    for node, operation in replacement_nodes:
        node['src'] = operation['src']
        if operation.get('alt') is not None:
            node['alt'] = operation['alt']
        # A replacement can have a very different intrinsic size from the
        # original asset. Give unbounded images a responsive maximum so the
        # new asset cannot introduce page overflow; explicit sizing rules are
        # retained and the change stays on the selected image only.
        style = str(node.get('style', '')).strip()
        existing = {item.lower_name for item in declarations(style)}
        responsive_defaults = []
        if 'max-width' not in existing:
            responsive_defaults.append('max-width:100%')
        if 'height' not in existing and not node.has_attr('height'):
            responsive_defaults.append('height:auto')
        if responsive_defaults:
            node['style'] = ';'.join(part for part in (style.rstrip(';'), *responsive_defaults) if part) + ';'
    if insertions:
        _insert_images_at_target(doc, insertion_target, insertions, requirements)
    for node in deletion_nodes:
        node.decompose()
    return doc


def validate_image_inventory(source, candidate, image_replacements=None,
                             image_insertions=None, image_deletions=None,
                             image_target_selector='', requirements=''):
    """Check the final image set against authorized operations from the initial HTML."""
    image_replacements = image_replacements or []
    image_insertions = image_insertions or []
    image_deletions = image_deletions or []
    errors = []
    try:
        expected = parse(source)
        if image_replacements or image_deletions:
            expected = apply_image_operations(
                expected, image_target_selector,
                image_replacements, [], image_deletions, requirements,
            )
    except ValueError as exc:
        return {'valid': False, 'errors': ['确认的图片操作无效：' + str(exc)]}

    expected_images = Counter(
        (node.get('src', ''), node.get('alt', ''))
        for node in expected.body.find_all('img')
    )
    for insertion in image_insertions:
        if (not isinstance(insertion, dict)
                or not isinstance(insertion.get('src'), str) or not insertion['src'].strip()):
            errors.append('新增图片缺少有效的授权素材地址。')
            continue
        alt = insertion.get('alt', '')
        if alt is None:
            alt = ''
        if not isinstance(alt, str):
            errors.append('新增图片的替代文本格式无效。')
            continue
        expected_images[(insertion['src'], alt)] += 1

    actual_images = Counter(
        (node.get('src', ''), node.get('alt', ''))
        for node in parse(candidate).body.find_all('img')
    )
    if expected_images != actual_images:
        errors.append('最终图片未完整落实确认的保留、插入、替换或删除操作。')
    return {'valid': not errors, 'errors': list(dict.fromkeys(errors))}


def check_style_only(source, candidate, selector, changes):
    """Remove only authorized declarations, then compare the entire remaining DOM."""
    before, after = parse(source), parse(candidate)
    before_targets, after_targets = before.select(selector), after.select(selector)
    if len(before_targets) != len(after_targets):
        return False
    for old_target, new_target in zip(before_targets, after_targets):
        old_nodes = [old_target, *old_target.find_all(True)]
        new_nodes = [new_target, *new_target.find_all(True)]
        if len(old_nodes) != len(new_nodes):
            return False
        for index, (old, new) in enumerate(zip(old_nodes, new_nodes)):
            old_decls, new_decls = declarations(old.get('style', '')), declarations(new.get('style', ''))
            protected = lambda decls: [(d.lower_name, css_value(tinycss2.serialize(d.value)), d.important) for d in decls if d.lower_name not in changes]
            if protected(old_decls) != protected(new_decls):
                return False
            old_names = {d.lower_name for d in old_decls}
            for name, value in changes.items():
                resetters = {'all'}
                if name in {'font-family', 'font-size', 'font-weight', 'line-height'}:
                    resetters.add('font')
                if name == 'background-color':
                    resetters.add('background')
                should_change = index == 0 or name in old_names or bool(resetters & old_names) or (old.name == 'a' and name == 'color')
                actual = [d for d in new_decls if d.lower_name == name]
                if should_change:
                    relevant = [d for d in new_decls if d.lower_name == name or d.lower_name in resetters]
                    important = [d for d in relevant if d.important]
                    winner = (important or relevant)[-1] if relevant else None
                    if not winner or winner.lower_name != name or css_value(tinycss2.serialize(winner.value)) != css_value(value):
                        return False
                elif actual:
                    return False
            for node, decls in [(old, old_decls), (new, new_decls)]:
                remaining = [d for d in decls if d.lower_name not in changes]
                if remaining:
                    node['style'] = tinycss2.serialize(remaining)
                else:
                    node.attrs.pop('style', None)
    return canonical(before.html) == canonical(after.html)


def canonical(node):
    if isinstance(node, Comment):
        return None
    if isinstance(node, NavigableString):
        value = re.sub(r'\s+', ' ', str(node))
        if value.strip():
            return value
        # Ignore indentation between blocks, but preserve a separator between inline siblings.
        inline = {'a', 'span', 'strong', 'b', 'em', 'i', 'u', 's', 'small', 'sub', 'sup', 'code'}
        return ' ' if getattr(node.previous_sibling, 'name', None) in inline and getattr(node.next_sibling, 'name', None) in inline else None
    attrs = []
    for key, value in sorted(node.attrs.items()):
        if isinstance(value, list):
            value = ' '.join(value)
        # HTML charset labels are ASCII case-insensitive. html5lib preserves
        # the input spelling on its first parse but emits a normalized spelling
        # when serializing, which must not count as an out-of-scope edit.
        if node.name == 'meta' and key == 'charset':
            value = str(value).lower()
        if key == 'style':
            value = ';'.join(sorted(re.sub(r'\s*:\s*', ':', item.strip()) for item in value.split(';') if item.strip()))
        attrs.append((key, value))
    children = tuple(item for child in node.children if (item := canonical(child)) is not None)
    return node.name, tuple(attrs), children


def masked_document(html, selector):
    doc = parse(html)
    for i, node in enumerate(doc.select(selector)):
        replacement = doc.new_tag('scope-placeholder')
        replacement['data-index'] = str(i)
        node.replace_with(replacement)
    return canonical(doc.html)


def safety_errors(doc):
    errors = []
    for tag in doc.find_all(True):
        if tag.name not in ALLOWED:
            errors.append(f'不允许的 HTML 元素：{tag.name}')
        for attr, value in tag.attrs.items():
            value = ' '.join(value) if isinstance(value, list) else str(value)
            if attr.startswith('on') or attr in {'srcdoc', 'contenteditable', 'autofocus'}:
                errors.append(f'不允许的属性：{attr}')
            if attr == 'http-equiv':
                errors.append('不允许 HTML 重定向或响应头。')
            if attr in {'href', 'src', 'srcset', 'background', 'action', 'xlink:href'}:
                compact = re.sub(r'[\x00-\x20\x7f]', '', value).lower()
                scheme = urlsplit(compact).scheme
                if scheme and scheme not in {'http', 'https', 'mailto', 'tel'}:
                    errors.append('包含不安全的链接或图片地址。')
                if attr == 'srcset':
                    errors.append('请使用单一 src 图片地址，不使用 srcset。')
            if attr == 'style' and re.search(r'url\s*\(|expression\s*\(|@import|javascript|behavior\s*:|\\|position\s*:\s*(fixed|sticky)', value, re.I):
                errors.append('包含不允许的 inline style。')
    return errors


def _inline_declarations(node):
    parsed = tinycss2.parse_declaration_list(node.get('style', ''), skip_whitespace=True, skip_comments=True)
    return {item.lower_name: tinycss2.serialize(item.value).strip()
            for item in parsed if item.type == 'declaration'}


def _css_color(value):
    """Parse common inline CSS colors for deterministic contrast checks."""
    if not value:
        return None
    value = value.strip().lower()
    named = {'black': (0, 0, 0), 'white': (255, 255, 255), 'red': (255, 0, 0),
             'blue': (0, 0, 255), 'green': (0, 128, 0), 'gray': (128, 128, 128),
             'grey': (128, 128, 128), 'transparent': None}
    if value in named:
        return named[value]
    match = re.search(r'#([0-9a-f]{3,8})\b', value)
    if match:
        raw = match.group(1)
        if len(raw) in {3, 4}:
            return tuple(int(char * 2, 16) for char in raw[:3])
        if len(raw) in {6, 8}:
            return tuple(int(raw[index:index + 2], 16) for index in (0, 2, 4))
    match = re.search(r'rgba?\(([^)]*)\)', value)
    if match:
        channels = re.split(r'[,\s/]+', match.group(1).strip())
        if len(channels) >= 3:
            try:
                values = []
                for channel in channels[:3]:
                    if channel.endswith('%'):
                        values.append(round(float(channel[:-1]) * 2.55))
                    else:
                        values.append(round(float(channel)))
                return tuple(max(0, min(255, channel)) for channel in values)
            except ValueError:
                return None
    return None


def _css_color_alpha(value):
    """Return RGB plus alpha for a single solid CSS color token."""
    if not value:
        return None
    value = value.strip().lower()
    if value == 'transparent':
        return (0, 0, 0, 0.0)
    match = re.fullmatch(r'#([0-9a-f]{3,8})', value)
    if match:
        raw = match.group(1)
        if len(raw) in {3, 4}:
            channels = [int(char * 2, 16) for char in raw[:3]]
            alpha = int(raw[3] * 2, 16) / 255 if len(raw) == 4 else 1.0
        elif len(raw) in {6, 8}:
            channels = [int(raw[index:index + 2], 16) for index in (0, 2, 4)]
            alpha = int(raw[6:8], 16) / 255 if len(raw) == 8 else 1.0
        else:
            return None
        return (*channels, alpha)
    match = re.fullmatch(r'rgba?\(([^)]*)\)', value)
    if match:
        channels = re.split(r'[,\s/]+', match.group(1).strip())
        if len(channels) < 3:
            return None
        try:
            rgb = []
            for channel in channels[:3]:
                rgb.append(round(float(channel[:-1]) * 2.55) if channel.endswith('%') else round(float(channel)))
            alpha = float(channels[3]) if len(channels) > 3 else 1.0
            if channels and channels[-1].endswith('%') and len(channels) > 3:
                alpha = float(channels[3][:-1]) / 100
            return (*[max(0, min(255, channel)) for channel in rgb], max(0.0, min(1.0, alpha)))
        except ValueError:
            return None
    solid = _css_color(value)
    return (*solid, 1.0) if solid else None


def _composite_color(foreground, background):
    rgb = foreground[:3]
    alpha = foreground[3]
    return tuple(round(rgb[i] * alpha + background[i] * (1 - alpha)) for i in range(3))


def _split_background_layers(value):
    """Split a CSS background image list on commas outside functions/strings."""
    layers = []
    start = depth = 0
    quote = None
    escaped = False
    for index, char in enumerate(value):
        if quote:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')':
            depth = max(0, depth - 1)
        elif char == ',' and depth == 0:
            layers.append(value[start:index].strip())
            start = index + 1
    layers.append(value[start:].strip())
    return [layer for layer in layers if layer]


def _effective_inline_backgrounds(node):
    """Approximate rendered backgrounds, including gradients and alpha overlays."""
    chain = []
    current = node
    while current is not None:
        chain.append(current)
        current = current.parent
    samples = [(255, 255, 255)]
    label = '#ffffff'
    for current in reversed(chain):
        style = _inline_declarations(current)
        value = style.get('background', '')
        image_value = value if 'gradient(' in value.lower() else style.get('background-image', '')
        solid_value = style.get('background-color', '')
        if not image_value:
            image_value = value if value and value.strip().lower() != 'transparent' else ''
        if not image_value and not solid_value:
            solid = _css_color_alpha(value)
            if solid and re.fullmatch(r'#[0-9a-fA-F]{3,8}|rgba?\([^)]*\)|\b(?:transparent|black|white|red|blue|green|gray|grey)\b', value.strip(), re.I):
                label = value
                samples = ([solid[:3]] if solid[3] >= 1 else
                           [_composite_color(solid, background) for background in samples])
            continue
        label = image_value or solid_value
        base = _css_color_alpha(solid_value)
        if base and base[3] > 0:
            samples = ([base[:3]] if base[3] >= 1 else
                       [_composite_color(base, background) for background in samples])
        if not image_value:
            continue
        layers = _split_background_layers(image_value)
        # CSS paints the last listed image first and the first listed image on
        # top. Composite each layer over samples produced by those below it.
        for layer in reversed(layers):
            if 'gradient(' in layer.lower():
                colors = re.findall(r'#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)|\b(?:transparent|black|white|red|blue|green|gray|grey)\b', layer, re.I)
            elif re.fullmatch(r'#[0-9a-fA-F]{3,8}|rgba?\([^)]*\)|\b(?:transparent|black|white|red|blue|green|gray|grey)\b', layer, re.I):
                colors = [layer]
            else:
                colors = []
            parsed = [_css_color_alpha(color) for color in colors]
            parsed = [color for color in parsed if color]
            if parsed:
                samples = [_composite_color(color, background) for color in parsed for background in samples]
    return list(dict.fromkeys(samples)), label


def _effective_inline_color(node, properties, default):
    current = node
    while current is not None:
        style = _inline_declarations(current)
        for property_name in properties:
            color = _css_color(style.get(property_name))
            if color is not None:
                return color, style.get(property_name)
        current = current.parent
    return default, '#000000' if default == (0, 0, 0) else '#ffffff'


def _relative_luminance(color):
    def channel(value):
        value = value / 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(value) for value in color)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast_ratio(foreground, background):
    lighter, darker = sorted((_relative_luminance(foreground), _relative_luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _cell_presentation_signature(cell):
    """Capture inline table-cell colors/backgrounds from the cell to its table."""
    signature = []
    current = cell
    while current is not None:
        style = _inline_declarations(current)
        signature.append(tuple((key, style.get(key, '')) for key in
                               ('color', 'background', 'background-color', 'background-image')))
        if current.name == 'table':
            break
        current = current.parent
    return tuple(signature)


def _presentation_errors(doc, scope_selector='', diagnostics=None, source_doc=None):
    """Catch style declarations that look valid but render with broken intent."""
    errors = []
    if scope_selector:
        try:
            roots = doc.select(scope_selector)
        except Exception:
            roots = []
        nodes = []
        seen = set()
        for root in roots:
            for node in [root, *root.find_all(True)]:
                if id(node) not in seen:
                    nodes.append(node)
                    seen.add(id(node))
    else:
        nodes = doc.body.find_all(True)
    empty_block_tags = {'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'dt', 'dd', 'blockquote', 'figcaption', 'caption'}
    empty_counts = Counter(node.name for node in nodes
                           if node.name in empty_block_tags and not node.get_text(strip=True)
                           and not node.find(['img', 'table']))
    source_empty_counts = Counter()
    if source_doc is not None:
        source_empty_counts = Counter(node.name for node in source_doc.body.find_all(True)
                                      if node.name in empty_block_tags and not node.get_text(strip=True)
                                      and not node.find(['img', 'table']))
    empty_blocks = [tag for tag, count in empty_counts.items() if count > source_empty_counts[tag]]
    if empty_blocks:
        errors.append('生成结果包含空的标题、段落或列表项：'
                      + '、'.join(dict.fromkeys(f'<{name}>' for name in empty_blocks[:8]))
                      + '。请删除空结构或补全对应的可见内容。')
    contrast_issues = []
    for node in nodes:
        if not any(isinstance(child, NavigableString) and str(child).strip() for child in node.children):
            continue
        foreground, foreground_css = _effective_inline_color(node, ('color',), (0, 0, 0))
        backgrounds, background_css = _effective_inline_backgrounds(node)
        ratio = min(_contrast_ratio(foreground, background) for background in backgrounds)
        if ratio < 4.5:
            background_label = background_css or '#ffffff'
            foreground_label = foreground_css or '#000000'
            contrast_issues.append(f'<{node.name}> ({foreground_label} on {background_label})')
    if contrast_issues:
        errors.append('文字颜色与背景对比不足，复制到富文本后可能难以辨认：'
                      + '、'.join(dict.fromkeys(contrast_issues[:6]))
                      + '。请在深色区块的文字节点或容器上明确设置可读的前景色。')

    missing_cell_colors = []
    inherited_cell_backgrounds = []
    source_cells = (source_doc.body.find_all(['th', 'td']) if source_doc is not None else [])
    source_cell_signatures = [_cell_presentation_signature(cell) for cell in source_cells]
    output_cell_index = 0
    for cell in nodes:
        if cell.name not in {'th', 'td'}:
            continue
        output_signature = _cell_presentation_signature(cell)
        baseline_unchanged = (output_cell_index < len(source_cell_signatures)
                              and output_signature == source_cell_signatures[output_cell_index])
        output_cell_index += 1
        if not cell.get_text(strip=True):
            continue
        cell_style = _inline_declarations(cell)
        color = _css_color_alpha(cell_style.get('color', ''))
        if (not color or color[3] <= 0) and not baseline_unchanged:
            missing_cell_colors.append(f'<{cell.name}>')

        own_background = any(
            (parsed := _css_color_alpha(cell_style.get(prop, ''))) and parsed[3] > 0
            for prop in ('background-color', 'background')
        ) or 'gradient(' in cell_style.get('background', '').lower() \
            or 'url(' in cell_style.get('background', '').lower() \
            or cell_style.get('background-image', '').strip().lower() not in {'', 'none', 'initial', 'unset'}
        if own_background:
            continue
        current = cell.parent
        while current is not None:
            parent_style = _inline_declarations(current)
            background = parent_style.get('background', '')
            image = parent_style.get('background-image', '')
            if ('gradient(' in background.lower() or 'url(' in background.lower()
                    or image.strip().lower() not in {'', 'none', 'initial', 'unset'}):
                break
            solid = parent_style.get('background-color') or background
            parsed = _css_color_alpha(solid)
            if parsed and parsed[3] > 0:
                inherited_cell_backgrounds.append(f'<{cell.name}>')
                break
            current = current.parent
    if missing_cell_colors:
        errors.append('表格文字颜色依赖单元格外的默认样式：'
                      + '、'.join(dict.fromkeys(missing_cell_colors[:6]))
                      + '。请在每个有文字的 th/td 上显式设置文字颜色。')
    if inherited_cell_backgrounds:
        if diagnostics is not None:
            diagnostics.append('表格单元格继承了表格或外层区域的纯色背景；在文字颜色对比度充足时仍可正常显示：'
                               + '、'.join(dict.fromkeys(inherited_cell_backgrounds[:6])) + '。')

    invalid_flex_items = []
    for node in nodes:
        style = _inline_declarations(node)
        if not any(name in style for name in ('flex', 'order', 'align-self')):
            continue
        parent = node.parent
        parent_display = _inline_declarations(parent).get('display', '').lower() if getattr(parent, 'name', None) else ''
        if parent_display not in {'flex', 'inline-flex', 'grid', 'inline-grid'}:
            invalid_flex_items.append(f'<{node.name}>')
    if invalid_flex_items:
        errors.append('flex 子项没有对应的 flex/grid 容器：' + '、'.join(dict.fromkeys(invalid_flex_items[:6]))
                      + '。请为直接父级设置匹配的 display，或移除无效的 flex 子项属性。')

    invisible_card_groups = []
    for parent in nodes:
        siblings = [child for child in parent.find_all(recursive=False) if getattr(child, 'name', None)]
        if len(siblings) < 3:
            continue
        parent_background, _ = _effective_inline_color(parent, ('background-color', 'background'), (255, 255, 255))
        invisible = 0
        for child in siblings:
            style = _inline_declarations(child)
            child_background = _css_color(style.get('background-color') or style.get('background'))
            padding = style.get('padding', '')
            padding_match = re.search(r'(\d+(?:\.\d+)?)\s*px', padding)
            has_accent_only = any(name in style for name in ('border-top', 'border-left', 'border-right', 'border-bottom')) \
                and 'border' not in style
            if (child_background == parent_background and padding_match and float(padding_match.group(1)) >= 20
                    and has_accent_only and child.get_text(strip=True)):
                invisible += 1
        if invisible >= 3:
            invisible_card_groups.append(f'<{parent.name}>')
    if invisible_card_groups:
        if diagnostics is not None:
            diagnostics.append('重复卡片与所在区域没有明显的底色或边界区分：' + '、'.join(invisible_card_groups[:4])
                               + '。这是视觉诊断，不影响 HTML 安全或内容校验。')
    return errors


def validate_description(source, candidate, selector='', *, allowed_image_urls=None, preserve_target_copy=False,
                         allow_target_layout=False, whole_page=False, allow_table_content_changes=False,
                         allow_blank_table_template=False, image_replacements=None,
                         image_insertions=None, image_deletions=None, image_target_selector=None,
                         image_requirements=''):
    """Validate generated copy without relaxing protections outside its scope."""
    errors = []
    warnings = []
    if not isinstance(candidate, str) or not candidate.strip() or len(candidate) > 500_000:
        return {'valid': False, 'errors': ['HTML 为空或超过 500 KB。']}
    for tag in ('html', 'body'):
        if not re.search(rf'<{tag}\b', candidate, re.I) or not re.search(rf'</{tag}\s*>', candidate, re.I):
            errors.append('请输出包含 html、body 闭合标签的完整 HTML。')
            break
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    structural = [code for _, code, _ in parser.errors if not code.startswith('expected-doctype')]
    if structural:
        errors.append('HTML 结构错误：' + ', '.join(structural[:3]))
    before, after = parse(source), parse(candidate)
    errors.extend(safety_errors(after))
    presentation_scope = selector if has_content(source) else ''
    errors.extend(_presentation_errors(after, presentation_scope, warnings,
                                       before if has_content(source) else None))
    if not after.body.get_text(strip=True):
        errors.append('生成的描述没有文字内容。')

    def images(doc):
        return Counter((node.get('src', ''), node.get('alt', '')) for node in doc.body.find_all('img'))

    def links(doc):
        return Counter((node.get('href', ''), node.get_text(' ', strip=True)) for node in doc.body.find_all('a'))

    def rows(doc):
        return Counter(tuple(re.sub(r'\s+', ' ', cell.get_text(' ', strip=True))
                             for cell in row.find_all(['th', 'td'], recursive=False))
                       for row in doc.body.find_all('tr'))

    before_images = before.body.find_all('img')
    after_images = after.body.find_all('img')
    image_insertions = image_insertions or []
    image_replacements = image_replacements or []
    image_deletions = image_deletions or []
    if before_images:
        expected_document = before
        if image_replacements or image_deletions:
            try:
                expected_document = apply_image_operations(
                    parse(source), image_target_selector or selector,
                    image_replacements, [], image_deletions, image_requirements,
                )
            except ValueError as exc:
                errors.append('已确认的图片操作无效：' + str(exc))
        expected_sequence = [
            (node.get('src', ''), node.get('alt', ''))
            for node in expected_document.body.find_all('img')
        ]
        actual_sequence = [(node.get('src', ''), node.get('alt', '')) for node in after_images]
        insertion_counts = Counter((item.get('src', ''), item.get('alt', ''))
                                   for item in image_insertions)
        filtered_actual = []
        for image in actual_sequence:
            if insertion_counts[image]:
                insertion_counts[image] -= 1
            else:
                filtered_actual.append(image)
        expected_insertions = Counter((item.get('src', ''), item.get('alt', ''))
                                      for item in image_insertions)
        actual_insertions = Counter(actual_sequence) - Counter(expected_sequence)
        if filtered_actual != expected_sequence or actual_insertions != expected_insertions:
            errors.append('图片未完整保留，或新增、替换、删除的图片与确认操作不一致。')
    else:
        allowed = Counter(str(url) for url in (allowed_image_urls or []) if isinstance(url, str) and url)
        allowed.update(item.get('src', '') for item in image_insertions if item.get('src'))
        allowed.update(item.get('src', '') for item in image_replacements if item.get('src'))
        used = Counter(node.get('src', '') for node in after_images)
        if any(not src or used[src] > allowed[src] for src in used):
            errors.append('新增图片不属于本次明确提供的素材。')
    if not whole_page and links(before) != links(after):
        errors.append('链接地址或文字发生未经授权的变化。')
    if has_content(source):
        if allow_blank_table_template:
            before_tables = before.body.find_all('table')
            after_tables = after.body.find_all('table')
            if not whole_page and len(before_tables) != len(after_tables):
                errors.append('空白表格模板不能改变原有表格数量。')
            else:
                tables_to_check = ([(None, table) for table in after_tables] if whole_page
                                   else list(zip(before_tables, after_tables)))
                for old_table, new_table in tables_to_check:
                    old_rows = old_table.find_all('tr') if old_table is not None else []
                    new_rows = new_table.find_all('tr')
                    old_shapes = [tuple(cell.name for cell in row.find_all(['th', 'td'], recursive=False))
                                  for row in old_rows]
                    new_cells = [row.find_all(['th', 'td'], recursive=False) for row in new_rows]
                    new_shapes = [tuple(cell.name for cell in cells) for cells in new_cells]
                    header = new_cells[0] if new_cells else []
                    valid_header = bool(header) and all(
                        cell.name == 'th' and cell.get_text(' ', strip=True) for cell in header
                    )
                    blank_body = all(
                        cells and all(cell.name == 'td' and not cell.get_text(' ', strip=True)
                                      for cell in cells)
                        for cells in new_cells[1:]
                    )
                    if old_table is not None and old_shapes != new_shapes:
                        errors.append('空白表格模板必须保留原有行列结构。')
                    elif new_rows and not valid_header:
                        errors.append('空白表格模板需要保留清晰的表头。')
                    elif not blank_body:
                        errors.append('资料不足时只能将表格数据留空，不能生成未提供的数值。')
                    if errors:
                        break
        elif whole_page:
            pass
        elif allow_table_content_changes:
            def table_shapes(doc):
                return [tuple(tuple(cell.name for cell in row.find_all(['th', 'td'], recursive=False))
                              for row in table.find_all('tr'))
                        for table in doc.body.find_all('table')]
            if table_shapes(before) != table_shapes(after):
                errors.append('参数表格结构或行列对应关系发生变化。')
        elif rows(before) != rows(after):
            errors.append('参数表格的行或参数对应关系发生变化。')

    if has_content(source) and whole_page:
        if selector != 'body':
            errors.append('全篇文案改写必须使用已确认的整篇范围。')
        else:
            old_body, new_body = before.select('body'), after.select('body')
            if len(old_body) != 1 or len(new_body) != 1:
                errors.append('全篇文案改写必须保留唯一的页面正文。')
            else:
                def attributes(node):
                    return tuple(sorted(
                        (str(name), tuple(str(value) for value in raw) if isinstance(raw, list) else str(raw))
                        for name, raw in node.attrs.items()
                    ))

                old_attributes = attributes(old_body[0])
                new_attributes = attributes(new_body[0])
                if allow_target_layout:
                    old_attributes = tuple(item for item in old_attributes if item[0] != 'style')
                    new_attributes = tuple(item for item in new_attributes if item[0] != 'style')
                if old_attributes != new_attributes:
                    errors.append('全篇文案改写改变了页面正文根节点属性。')

    if has_content(source):
        if not selector or len(selector) > 300:
            errors.append('请明确需要生成或扩写的目标范围。')
        else:
            try:
                old_nodes, new_nodes = before.select(selector), after.select(selector)
                if len(old_nodes) != 1 or len(new_nodes) != 1:
                    errors.append('生成描述的目标范围必须唯一且保持可定位。')
                elif old_nodes[0].name in {'html', 'head'} or old_nodes[0].name != new_nodes[0].name:
                    errors.append('生成描述的目标标签不能改变。')
                elif ({k: v for k, v in old_nodes[0].attrs.items() if k != 'style' or str(v).strip()} !=
                      {k: v for k, v in new_nodes[0].attrs.items() if k != 'style' or str(v).strip()}
                      if not allow_target_layout else
                      {k: v for k, v in old_nodes[0].attrs.items() if k != 'style'} !=
                      {k: v for k, v in new_nodes[0].attrs.items() if k != 'style'}):
                    errors.append('生成描述不能改动目标节点的属性或样式。')
                elif masked_document(source, selector) != masked_document(candidate, selector):
                    errors.append('目标范围外的内容、属性或结构发生变化。')
                elif preserve_target_copy and not whole_page:
                    old_text = re.sub(r'\s+', ' ', old_nodes[0].get_text(' ', strip=True)).strip()
                    new_text = re.sub(r'\s+', ' ', new_nodes[0].get_text(' ', strip=True)).strip()
                    if old_text and old_text not in new_text:
                        errors.append('扩写结果删除或改写了目标范围内的原有描述；请在保留原文基础上补充内容。')
            except Exception:
                errors.append('目标选择器无效，请明确修改位置。')
    if canonical(before.html) == canonical(after.html):
        errors.append('生成结果没有实际修改。')
    return {'valid': not errors, 'errors': list(dict.fromkeys(errors)), 'warnings': list(dict.fromkeys(warnings))}


def should_preserve_target_copy(requirements):
    """Require verbatim target-copy retention only when the user explicitly asks for it."""
    text = re.sub(r'\s+', ' ', str(requirements or '')).strip()
    if re.search(r'(?:不需要|无需|不用|不必|不要).{0,8}(?:保留|保持).{0,8}(?:原文|原句|现有文案|现有描述)|'
                 r"(?:don't|do not|doesn't|does not)\s+(?:need to\s+)?(?:preserve|keep|retain).{0,30}(?:original|existing)",
                 text, re.I):
        return False
    # Retaining facts, meaning, key points, or tone does not mean the copy
    # itself must remain verbatim. Require an explicit unchanged/word-for-word
    # instruction before the local describe validator locks the source text.
    explicit_chinese = re.search(
        r'(?:原文|原句|现有文案|现有描述).{0,12}(?:逐字不变|一字不差|保持不变|不变|原样|不得修改|不要修改|不修改|不改写)|'
        r'(?:逐字|一字不差|原样).{0,8}(?:保留|保持|维持).{0,8}(?:原文|原句|现有文案|现有描述)|'
        r'(?:保留|保持|维持).{0,8}(?:原文|原句|现有文案|现有描述)(?:\s*(?:逐字不变|一字不差|保持不变|不变|原样|不得修改|不要修改|不修改|不改写))',
        text,
    )
    explicit_english = re.search(
        r'(?:preserve|keep|retain|leave).{0,30}(?:original|existing)\s+(?:copy|text|sentence|paragraph).{0,20}(?:unchanged|verbatim|as is|word for word)|'
        r'(?:original|existing)\s+(?:copy|text|sentence|paragraph).{0,20}(?:unchanged|verbatim|as is|word for word)',
        text, re.I,
    )
    return bool(explicit_chinese or explicit_english)


def relayout_requires_layout_change(requirements):
    """Return true only when the text explicitly asks for a composition/layout change."""
    text = re.sub(r'\s+', '', str(requirements or '')).lower()
    preserve_layout = re.search(
        r'(?:保持|维持).{0,8}(?:当前|现有)?(?:布局|构图|图文关系|内容顺序).{0,8}(?:不变|不改|原样)|'
        r'(?:只|仅)(?:改|调整|改变|换)(?:视觉)?(?:风格|配色|颜色|字体).{0,12}(?:布局|构图)?(?:保持)?(?:不变|不改|原样)?',
        text,
    )
    if preserve_layout:
        return False
    return bool(re.search(
        r'重新(?:排版|布局|设计(?:整体)?(?:布局|排版|构图)?)|重排(?:版|布局)?|'
        r'换[^，。！？]{0,16}(?:布局|构图|排版|版式)|'
        r'(?:左侧.{0,80}右侧|右侧.{0,80}左侧).{0,24}(?:并列|并排|分栏|分列|两列|两栏|布局|排列|展示|呈现)|'
        r'(?:改变|调整|改成|重组|重构)(?:整体)?(?:图文)?(?:布局|构图|图文关系|模块顺序|版式)|'
        r'(?:图文|图片与文字)(?:改成|调整为|换成).{0,8}(?:并列|上下|左右)|'
        r'模块(?:换位|调序|重新排列)',
        text,
    ))


def explicitly_preserves_layout(requirements):
    """Detect an explicit request to keep spatial composition, not just preserve content."""
    text = re.sub(r'\s+', '', str(requirements or '')).lower()
    layout_terms = r'(?:整体)?(?:布局|版式|构图|图文关系|模块顺序|图文位置)'
    preserve_before = re.search(
        rf'(?:保持|维持|保留)(?:当前|现有|原有|原来|目前)?(?:的)?{layout_terms}', text)
    preserve_after = re.search(
        rf'{layout_terms}(?:保持|维持|保留)?(?:不变|不改|原样|不调整|不改变)', text)
    style_only = re.search(
        r'(?:只|仅).{0,14}(?:调整|改变|修改|优化|更换|换)?(?:视觉)?(?:风格|配色|颜色|字体|字号|样式)', text)
    return bool(preserve_before or preserve_after or (style_only and not relayout_requires_layout_change(text)))


def task_requires_layout_change(task):
    """Use the Agent's persisted semantic decision; default old full-page relayouts to recompose."""
    task_type = task.get('task_type')
    if task_type != 'relayout' and not (
            task_type in {'describe', 'modify'} and task.get('relayout_after')):
        return False
    decision = task.get('layout_change_required')
    if decision is not None:
        return bool(decision)
    requirements = str(task.get('requirements', ''))
    if relayout_requires_layout_change(requirements):
        return True
    if explicitly_preserves_layout(requirements):
        return False
    return bool(re.sub(r'\s+', '', requirements))


def validate_document(source, candidate, task_type, selector='', text_edits=None, style_changes=None,
                      style_rules=None, image_replacements=None, allow_text_reordering=False,
                      image_insertions=None, image_deletions=None, requirements='',
                      image_target_selector=None, link_updates=None, allow_target_layout=False):
    errors = []
    warnings = []
    if not isinstance(candidate, str) or len(candidate) > 500_000:
        return {'valid': False, 'errors': ['HTML 为空或超过 500 KB。']}
    if not re.search(r'<html\b', candidate, re.I) or not re.search(r'<body\b', candidate, re.I) or not re.search(r'</html\s*>', candidate, re.I) or not re.search(r'</body\s*>', candidate, re.I):
        errors.append('请输出包含 html、body 闭合标签的完整 HTML。')
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    structural = [code for _, code, _ in parser.errors if not code.startswith('expected-doctype')]
    if structural:
        errors.append('HTML 结构错误：' + ', '.join(structural[:3]))
    original, output = parse(source), parse(candidate)
    errors.extend(safety_errors(output))
    if task_type == 'relayout':
        errors.extend(_presentation_errors(output, diagnostics=warnings, source_doc=original))
    edits = text_edits or []
    styles = style_changes or {}
    rules = style_rules or []
    link_updates = link_updates or []
    try:
        validate_operation(source, task_type, selector, edits, styles, rules, image_replacements,
                           image_deletions, image_insertions, image_target_selector, link_updates)
        expected_doc = apply_authorized_edits(parse(source), selector, edits) if edits else parse(source)
        if image_replacements or image_deletions:
            expected_doc = apply_image_operations(
                expected_doc, selector, image_replacements,
                [],
                image_deletions, requirements,
            )
        if link_updates:
            expected_doc = apply_link_updates(expected_doc, link_updates)
        expected_before_styles = parse(str(expected_doc))
        if rules:
            expected_doc = apply_style_rules_to_doc(expected_doc, rules)
        elif styles:
            expected_doc = apply_style_rules_to_doc(expected_doc, [{
                'selector': selector, 'style_changes': styles,
            }])
    except ValueError as exc:
        return {'valid': False, 'errors': list(dict.fromkeys([*errors, str(exc)]))}
    image_inventory = lambda doc: Counter((n.get('src', ''), n.get('alt', '')) for n in doc.body.find_all('img'))
    expected_images = image_inventory(expected_doc)
    for insertion in image_insertions or []:
        if not isinstance(insertion, dict) or not isinstance(insertion.get('src'), str) or not insertion['src']:
            errors.append('新增图片必须来自已授权的图片素材。')
            continue
        alt = insertion.get('alt', '')
        if alt is None:
            alt = ''
        if not isinstance(alt, str):
            errors.append('新增图片的替代文本格式无效。')
            continue
        expected_images[(insertion['src'], alt)] += 1
    if expected_images != image_inventory(output):
        errors.append('图片或链接未完整保留，或图片替换超出确认范围。')
    output_without_insertions = parse(candidate)
    for insertion in image_insertions or []:
        src = insertion.get('src') if isinstance(insertion, dict) else None
        alt = (insertion.get('alt') or '') if isinstance(insertion, dict) else ''
        match = next((node for node in output_without_insertions.body.find_all('img')
                      if node.get('src') == src and (node.get('alt') or '') == alt), None)
        if match is not None:
            match.decompose()
    normalize = lambda value: re.sub(r'\s+', ' ', value).strip()

    def link_inventory(doc):
        inventory = []
        for anchor in doc.body.find_all('a'):
            label = normalize(anchor.get_text())
            inventory.append((anchor.get('href', ''), label, tuple(image.get('src', '') for image in anchor.find_all('img'))))
        return Counter(inventory)

    if link_inventory(expected_doc) != link_inventory(output_without_insertions):
        errors.append('链接地址与原有内容的对应关系发生变化。')
    if content_words(expected_doc) != content_words(output_without_insertions):
        missing = list((content_words(expected_doc) - content_words(output_without_insertions)).elements())[:12]
        added = list((content_words(output_without_insertions) - content_words(expected_doc)).elements())[:12]
        errors.append('原有文案或参数发生未经授权的增删。缺少：' + ' '.join(missing) + '；新增：' + ' '.join(added))
    # Token inventories alone would let a model rearrange words and rewrite a sentence.
    # Group inline formatting into semantic blocks, so explicit edits may span <strong>/<span>.
    expected_blocks = Counter(text_blocks(expected_doc))
    output_text = ' '.join(text_blocks(output_without_insertions))
    if allow_text_reordering:
        # The layout executor verifies and restores every locked source-text
        # placeholder before this gate. For an explicit layout request, text
        # block boundaries and reading order may therefore change safely; the
        # word inventory above still prevents any added or missing copy.
        changed_text_blocks = False
    else:
        changed_text_blocks = any(output_text.count(phrase) < count for phrase, count in expected_blocks.items())
    if changed_text_blocks:
        errors.append('原有文案被改写或文字顺序发生未经授权的变化。')
    if canonical(original.html) == canonical(output.html):
        errors.append('生成结果没有实际修改，请执行用户指定的排版或修改。')
    def rows(doc):
        inventory = []
        for row in doc.body.find_all('tr'):
            cells = []
            for cell in row.find_all(['th', 'td'], recursive=False):
                value = normalize(cell.get_text())
                cells.append(value)
            inventory.append(tuple(cells))
        return Counter(inventory)

    if rows(expected_doc) != rows(output_without_insertions):
        errors.append('参数表格的行或参数对应关系发生变化。')
    if (task_type == 'modify' and styles and not rules
            and any((edits, image_replacements, image_insertions, image_deletions, link_updates))):
        if canonical(expected_doc.html) != canonical(output_without_insertions.html):
            errors.append('结果与本次确认的文案、样式或图片参数不一致，或改动了授权范围之外的内容。')
        if not check_style_only(str(expected_before_styles), str(output_without_insertions), selector, styles):
            errors.append('组合修改中包含未确认的样式变化，或已确认样式没有准确应用。')
    elif image_deletions:
        if canonical(expected_doc.html) != canonical(output_without_insertions.html):
            errors.append('图片删除结果超出确认范围，或同时改动了其他内容。')
    elif task_type != 'relayout' and rules:
        if canonical(expected_doc.html) != canonical(output_without_insertions.html):
            errors.append('结果与已确认的多目标样式规则不一致，或改动了授权范围之外的内容。')
    elif (task_type == 'modify' and not styles and not rules and not allow_target_layout
          and (edits or image_replacements or image_insertions or image_deletions or link_updates)):
        if canonical(expected_doc.html) != canonical(output_without_insertions.html):
            errors.append('结果与已确认的精确文案或图片操作不一致，或包含其他未经确认的改动。')
    elif task_type != 'relayout':
        try:
            stable_selector = stable_target_selector(source, selector)
            before = validate_scope(source, task_type, stable_selector, styles)
            after = validate_scope(str(output_without_insertions), task_type, stable_selector, styles)
            if len(before) != len(after) or masked_document(source, stable_selector) != masked_document(str(output_without_insertions), stable_selector):
                errors.append('目标范围外的内容、属性或结构发生变化。')
            if styles and not check_style_only(str(expected_doc), str(output_without_insertions), stable_selector, styles):
                errors.append('仅允许设置已确认的样式属性，不能修改其他属性、布局或遗漏原有样式覆盖。')
        except ValueError as exc:
            errors.append(str(exc))
    return {'valid': not errors, 'errors': list(dict.fromkeys(errors)), 'warnings': list(dict.fromkeys(warnings))}
