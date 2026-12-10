"""Resolve and isolate heading-led content ranges for scoped HTML edits."""
import re

from bs4 import Tag

from .validation import parse, selector_for_node


RANGE_ATTRIBUTE = 'data-uee-local-range'
RANGE_VALUE = 'active'


def resolve_module_layout_range(source, request):
    """Return a unique heading-led module range, including unwrapped sibling blocks."""
    doc = parse(source)
    text = str(request or '')
    quoted = [re.sub(r'\s+', ' ', part).strip().casefold()
              for part in re.findall(r'[“"「『]([^”"」』]{2,})[”"」』]', text)]
    named = [re.sub(r'\s+', ' ', part).strip().casefold()
             for part in re.findall(r'([A-Za-z][A-Za-z0-9 &/+-]{1,63})\s*(?:模块|板块|版块|区域)', text)]
    targets = [part for part in [*quoted, *named] if part]
    matches = []
    for heading in doc.body.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']):
        label = re.sub(r'\s+', ' ', heading.get_text(' ', strip=True)).strip()
        normalized = label.casefold()
        if any(target == normalized or (len(target) >= 8 and target in normalized) for target in targets):
            if heading not in matches:
                matches.append(heading)
    if not matches:
        ordinal = _requested_module_ordinal(text)
        if ordinal is not None:
            modules = _module_headings(doc)
            if 1 <= ordinal <= len(modules):
                matches = [modules[ordinal - 1]]
    if len(matches) != 1:
        return None

    heading = matches[0]
    # Existing semantic wrappers already provide a safe single target.
    semantic = heading.find_parent(['section', 'article'])
    if semantic and semantic.find(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']) is heading:
        return {
            'start_selector': '', 'end_selector': '',
            'container_selector': selector_for_node(source, semantic),
            'heading': re.sub(r'\s+', ' ', heading.get_text(' ', strip=True)).strip(),
        }

    parent = heading.parent
    if not isinstance(parent, Tag):
        return None
    siblings = [node for node in parent.find_all(recursive=False) if isinstance(node, Tag)]
    try:
        start = siblings.index(heading)
    except ValueError:
        return None
    level = int(heading.name[1])
    end = len(siblings)
    for index in range(start + 1, len(siblings)):
        node = siblings[index]
        if node.name in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'} and int(node.name[1]) <= level:
            end = index
            break
    if end == start:
        end = start + 1
    return {
        'start_selector': selector_for_node(source, siblings[start]),
        'end_selector': selector_for_node(source, siblings[end - 1]),
        'container_selector': '',
        'heading': re.sub(r'\s+', ' ', heading.get_text(' ', strip=True)).strip(),
    }


def _requested_module_ordinal(text):
    match = re.search(
        r'第\s*(?P<cn>[一二三四五六七八九十百\d]+)\s*(?:个|段)?\s*'
        r'(?:(?:整个|完整)\s*)?(?:模块|板块|版块|区域|部分|区块|段落)|'
        r'(?P<eng>first|second|third|fourth|fifth|\d+(?:st|nd|rd|th))\s+'
        r'(?:(?:whole|complete)\s+)?(?:module|section|block|area)',
        str(text or ''), re.I,
    )
    if not match:
        return None
    if match.group('eng'):
        value = match.group('eng').casefold()
        named = {'first': 1, 'second': 2, 'third': 3, 'fourth': 4, 'fifth': 5}
        return named.get(value, int(re.match(r'\d+', value).group())
                          if re.match(r'\d+', value) else None)
    value = match.group('cn')
    if value.isdigit():
        return int(value)
    digits = {'一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
              '六': 6, '七': 7, '八': 8, '九': 9}
    if value == '十':
        return 10
    if value.startswith('十'):
        return 10 + digits.get(value[1:], 0)
    if value.endswith('十'):
        return digits.get(value[0], 0) * 10
    if '十' in value:
        tens, ones = value.split('十', 1)
        return digits.get(tens, 1) * 10 + digits.get(ones, 0)
    return digits.get(value)


def _module_headings(doc):
    headings = list(doc.body.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']))
    if not headings:
        return []
    levels = [int(item.name[1]) for item in headings]
    counts = {level: levels.count(level) for level in set(levels)}
    # A single page title is not normally a module when subordinate section
    # headings exist. In that common document shape, module ordinals refer to
    # the peer sections beneath it. Otherwise use the predominant heading tier.
    if counts.get(1) == 1 and any(level > 1 for level in levels):
        module_level = min(level for level in levels if level > 1)
    else:
        module_level = max(counts, key=lambda level: (counts[level], -level))
    return [heading for heading in headings if int(heading.name[1]) == module_level]


def wrap_target_range(source, start_selector, end_selector, *, marker=RANGE_VALUE):
    """Wrap a contiguous sibling range and return (html, stable wrapper selector)."""
    doc = parse(source)
    try:
        starts, ends = doc.select(start_selector), doc.select(end_selector)
    except Exception as exc:
        raise ValueError('局部模块范围无效，请重新说明目标区域。') from exc
    if len(starts) != 1 or len(ends) != 1:
        raise ValueError('局部模块范围必须能唯一定位。')
    first, last = starts[0], ends[0]
    if first.parent is not last.parent or not isinstance(first.parent, Tag):
        raise ValueError('局部模块的起止内容不在同一层级，无法安全限定修改范围。')
    parent = first.parent
    siblings = [node for node in parent.find_all(recursive=False) if isinstance(node, Tag)]
    try:
        begin, finish = siblings.index(first), siblings.index(last)
    except ValueError as exc:
        raise ValueError('局部模块内容已变化，无法安全定位。') from exc
    if begin > finish:
        raise ValueError('局部模块范围顺序无效。')
    wrapper = doc.new_tag('section')
    wrapper[RANGE_ATTRIBUTE] = marker
    first.insert_before(wrapper)
    for node in siblings[begin:finish + 1]:
        wrapper.append(node.extract())
    return str(doc), selector_for_node(str(doc), wrapper)


def unwrap_target_range_marker(html, *, retain_section=False):
    """Remove execution markers; optionally flatten content-only target wrappers."""
    doc = parse(html)
    for node in list(doc.select(f'[{RANGE_ATTRIBUTE}]')):
        if retain_section:
            node.attrs.pop(RANGE_ATTRIBUTE, None)
        else:
            node.unwrap()
    return str(doc)


def unwrap_operation_range_marker(html, args):
    """Remove execution-only range wrappers from a completed scoped operation."""
    has_range = bool(args.get('layout_range_start_selector')
                     and args.get('layout_range_end_selector'))
    if args.get('scoped_layout_after') or (args.get('task_type') == 'relayout' and has_range):
        # A layout operation needs a real section to own the new composition;
        # only the private range attribute is removed.
        return unwrap_target_range_marker(html, retain_section=True)
    if args.get('content_target_is_layout_range') and has_range:
        # Content-only insertions should become ordinary sibling content, not
        # leave behind an artificial wrapper that changes the document tree.
        return unwrap_target_range_marker(html)
    return html
