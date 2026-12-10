"""Convert simple model-produced body resets to the supported inline format."""
import html5lib
import tinycss2
import re
from copy import deepcopy
from bs4.element import Comment, NavigableString
from .validation import (parse, _inline_declarations,
                         _effective_inline_color, _effective_inline_backgrounds,
                         _contrast_ratio, _css_color, _css_color_alpha)


def _set_inline_style_properties(node, updates):
    declarations = tinycss2.parse_declaration_list(node.get('style', ''), skip_whitespace=True, skip_comments=True)
    if any(item.type != 'declaration' for item in declarations):
        return False
    styles = {}
    for item in declarations:
        styles[item.lower_name] = (
            item.name, tinycss2.serialize(item.value).strip(), item.important,
        )
    for name, value in updates.items():
        previous = styles.get(name)
        styles[name] = (name, value, previous[2] if previous else False)
    node['style'] = ';'.join(
        f'{original}:{value}' + (' !important' if important else '')
        for original, value, important in styles.values()
    )
    return True


def _background_style_state(node):
    """Describe whether an inline background is a simple color or a composite surface."""
    declarations = tinycss2.parse_declaration_list(
        node.get('style', ''), skip_whitespace=True, skip_comments=True,
    )
    color = None
    image = False
    unknown_color = False
    translucent_color = False
    for declaration in declarations:
        if declaration.type != 'declaration':
            continue
        name = declaration.lower_name
        value = tinycss2.serialize(declaration.value).strip()
        lowered = value.lower()
        if name == 'background':
            parsed = _css_color_alpha(value)
            if parsed:
                color = value if parsed[3] > 0 else None
                image = False
                unknown_color = False
                translucent_color = 0 < parsed[3] < 1
            elif lowered in {'transparent', 'none', 'initial', 'unset', 'inherit'}:
                color = None
                image = False
                unknown_color = False
                translucent_color = False
            else:
                # Do not flatten gradients, images, or unfamiliar shorthand.
                color = None
                image = True
                unknown_color = False
                translucent_color = False
        elif name == 'background-image':
            if lowered in {'none', 'initial', 'unset'}:
                image = False
            else:
                image = True
        elif name == 'background-color':
            parsed = _css_color_alpha(value)
            if parsed:
                color = value if parsed[3] > 0 else None
                unknown_color = False
                translucent_color = 0 < parsed[3] < 1
            elif lowered in {'transparent', 'initial', 'unset', 'inherit'}:
                color = None
                unknown_color = False
                translucent_color = False
            else:
                color = None
                unknown_color = True
    if image or unknown_color:
        return 'composite', None
    if translucent_color:
        return 'translucent', color
    if color:
        return 'solid', color
    return 'transparent', None


def _materialized_background_color(cell):
    """Return the visible solid surface as an opaque color when it is unambiguous."""
    has_inline_surface = False
    for ancestor in [cell, *cell.parents]:
        state, _ = _background_style_state(ancestor)
        if state == 'composite':
            # Keep gradients, images, and unknown surfaces on their original nodes.
            return None
        if state in {'solid', 'translucent'}:
            has_inline_surface = True
    if not has_inline_surface:
        return None
    backgrounds, _ = _effective_inline_backgrounds(cell)
    if len(backgrounds) != 1:
        return None
    red, green, blue = backgrounds[0]
    return f'rgb({red}, {green}, {blue})'


def _nearest_explicit_text_color(node):
    for ancestor in node.parents:
        value = _inline_declarations(ancestor).get('color', '')
        parsed = _css_color_alpha(value)
        if parsed and parsed[3] > 0:
            return value
    return None


def _materialize_table_cell_styles(cell):
    """Make inherited table cell surfaces and foregrounds explicit for rich-text hosts."""
    changed = False
    background_state, _ = _background_style_state(cell)
    if background_state in {'transparent', 'translucent'}:
        visible_background = _materialized_background_color(cell)
        if visible_background:
            changed |= _set_inline_style_properties(cell, {'background-color': visible_background})

    style = _inline_declarations(cell)
    own_color = style.get('color', '')
    parsed_own_color = _css_color_alpha(own_color)
    if not (parsed_own_color and parsed_own_color[3] > 0):
        color = _nearest_explicit_text_color(cell) or '#000000'
        foreground = _css_color(color) or (0, 0, 0)
        backgrounds, _ = _effective_inline_backgrounds(cell)
        if min(_contrast_ratio(foreground, background) for background in backgrounds) < 4.5:
            color = max(
                (('#ffffff', (255, 255, 255)), ('#000000', (0, 0, 0))),
                key=lambda item: min(_contrast_ratio(item[1], background) for background in backgrounds),
            )[0]
        changed |= _set_inline_style_properties(cell, {'color': color})
    return changed


def repair_rich_text_presentation(html, scope_selector=''):
    """Repair incomplete inline layout/color intent in generated rich-text HTML.

    Materializes simple inherited table-cell colors, repairs flex-item parents,
    and fixes text whose inline ancestor background has insufficient contrast.
    It preserves content and media.
    """
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(html)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return html
    doc = parse(html)
    if scope_selector:
        try:
            roots = doc.select(scope_selector)
        except Exception:
            return html
        if not roots:
            return html
        nodes, seen = [], set()
        for root in roots:
            for node in [root, *root.find_all(True)]:
                if id(node) not in seen:
                    nodes.append(node)
                    seen.add(id(node))
    else:
        nodes = doc.body.find_all(True)

    changed = False
    display_values = {'flex', 'inline-flex', 'grid', 'inline-grid'}
    for parent in nodes:
        children = [child for child in parent.find_all(recursive=False) if getattr(child, 'name', None)]
        flex_children = [child for child in children
                         if any(name in _inline_declarations(child) for name in ('flex', 'order', 'align-self'))]
        if flex_children and _inline_declarations(parent).get('display', '').lower() not in display_values:
            changed |= _set_inline_style_properties(parent, {'display': 'flex', 'flex-wrap': 'wrap'})
            # Keep a direct heading above the fields rather than beside them.
            for child in children:
                if child.name in {'h1', 'h2', 'h3'}:
                    changed |= _set_inline_style_properties(child, {
                        'flex': '0 0 100%', 'width': '100%', 'box-sizing': 'border-box',
                    })

    # Row/table backgrounds and inherited text colors can be lost or overridden
    # by a rich-text host. Materialize unambiguous solid/composited colors on
    # each cell; gradients and image surfaces remain on their original ancestors.
    scoped_node_ids = {id(node) for node in nodes}
    for cell in doc.body.find_all(['th', 'td']):
        if id(cell) in scoped_node_ids:
            changed |= _materialize_table_cell_styles(cell)

    for node in nodes:
        if not any(isinstance(child, NavigableString) and str(child).strip() for child in node.children):
            continue
        foreground, _ = _effective_inline_color(node, ('color',), (0, 0, 0))
        backgrounds, _ = _effective_inline_backgrounds(node)
        if min(_contrast_ratio(foreground, background) for background in backgrounds) < 4.5:
            color = max(
                (('#ffffff', (255, 255, 255)), ('#000000', (0, 0, 0))),
                key=lambda item: min(_contrast_ratio(item[1], background) for background in backgrounds),
            )[0]
            changed |= _set_inline_style_properties(node, {'color': color})

    return str(doc) if changed else html


def start_disclosures_collapsed(html, scope_selector):
    """Initialize newly requested native FAQ disclosures in the closed state."""
    if not scope_selector:
        return html
    doc = parse(html)
    try:
        roots = doc.select(scope_selector)
    except Exception:
        return html
    if not roots:
        return html
    changed = False
    for root in roots:
        disclosures = ([root] if root.name == 'details' else []) + root.find_all('details')
        for disclosure in disclosures:
            if 'open' in disclosure.attrs:
                disclosure.attrs.pop('open', None)
                changed = True
    return str(doc) if changed else html


def preserve_requested_disclosures(source, candidate, requirements=''):
    """Prevent relayout from introducing FAQ interactions the user did not ask for.

    Existing details elements are preserved. Newly generated details are retained
    only when the request explicitly asks for disclosure/accordion behavior.
    """
    if re.search(r'(?:折叠|展开|可收起|可展开|手风琴|accordion|collaps(?:e|ible)|disclosure)',
                 requirements or '', re.I):
        return candidate
    original_signatures = {}
    for disclosure in parse(source).body.find_all('details'):
        signature = re.sub(r'\s+', ' ', disclosure.get_text(' ', strip=True)).casefold()
        original_signatures[signature] = original_signatures.get(signature, 0) + 1
    doc = parse(candidate)
    for disclosure in doc.body.find_all('details'):
        signature = re.sub(r'\s+', ' ', disclosure.get_text(' ', strip=True)).casefold()
        if original_signatures.get(signature, 0):
            original_signatures[signature] -= 1
            continue
        disclosure.name = 'div'
        disclosure.attrs.pop('open', None)
        for summary in disclosure.find_all('summary'):
            summary.name = 'p'
    return str(doc)


def remove_generated_empty_blocks(source, candidate):
    """Remove only new empty copy blocks while retaining source empties.

    Rich-text layouts sometimes contain empty headings/paragraph/list items
    after a model moves their protected text elsewhere. Those nodes have no
    displayable content and are rejected by structural validation. Remove the
    generated excess by tag; keep up to the number already present in source.
    """
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return candidate
    doc = parse(candidate)
    source_doc = parse(source)
    block_tags = {
        'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'dt', 'dd',
        'blockquote', 'figcaption', 'caption',
    }

    def is_empty(node):
        return (not node.get_text(strip=True)
                and not node.find(['img', 'table']))

    source_empty_counts = {
        tag: sum(1 for node in source_doc.body.find_all(tag) if is_empty(node))
        for tag in block_tags
    }
    changed = False
    for tag in block_tags:
        empty_nodes = [node for node in doc.body.find_all(tag) if is_empty(node)]
        for node in empty_nodes[source_empty_counts[tag]:]:
            node.decompose()
            changed = True
    return str(doc) if changed else candidate



def inline_body_reset(html):
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(html)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return html
    doc = parse(html)
    resets = []
    for style in doc.find_all('style'):
        # No media/selector/cascade generalization. Unsupported styles stay
        # visible to the validator, rather than silently disappearing.
        if style.attrs or style.parent != doc.head:
            return html
        rules = tinycss2.parse_stylesheet(style.decode_contents(), skip_whitespace=True, skip_comments=True)
        if not rules:
            return html
        for rule in rules:
            if rule.type != 'qualified-rule' or tinycss2.serialize(rule.prelude).strip().lower() != 'body':
                return html
            css = tinycss2.serialize(rule.content).strip()
            declarations = tinycss2.parse_declaration_list(css, skip_whitespace=True, skip_comments=True)
            if not declarations or any(d.type != 'declaration' for d in declarations):
                return html
            resets.append(css.rstrip(';'))
        style.decompose()
    if not resets:
        return html
    # Existing inline declarations win at equal importance, as in the cascade.
    doc.body['style'] = ';'.join(resets + [doc.body.get('style', '')])
    return str(doc)


def fit_description_box_sizing(html):
    """Keep padded full-width description containers inside the editor viewport."""
    doc = parse(html)
    changed = False
    for node in [doc.body, *doc.body.find_all(True)]:
        style = node.get('style', '')
        if (node is doc.body and style
                and re.search(r'(?:^|;)\s*(?:width|max-width)\s*:', style, re.I)
                and not re.search(r'(?:^|;)\s*margin(?:-[a-z]+)?\s*:', style, re.I)):
            style = style.rstrip(';') + ';margin:0'
            node['style'] = style
            changed = True
        if (style and re.search(r'(?:^|;)\s*(?:width|max-width)\s*:', style, re.I)
                and re.search(r'(?:^|;)\s*padding(?:-[a-z]+)?\s*:', style, re.I)
                and not re.search(r'(?:^|;)\s*box-sizing\s*:', style, re.I)):
            node['style'] = style.rstrip(';') + ';box-sizing:border-box'
            changed = True
    normalized = str(doc) if changed else html
    return fit_bounded_single_grid_tracks(normalized)


def fit_bounded_single_grid_tracks(html):
    """Make a single fixed grid track respect its containing block's width.

    The cap is inactive when the parent is wide enough, so the authored desktop
    width remains intact; narrow viewports can shrink the track instead of
    widening the whole page.
    """
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(html)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return html
    doc = parse(html)
    changed = False
    fixed_track = re.compile(r'^\s*((?:\d*\.)?\d+(?:px|rem|em|pt|pc|cm|mm|in))\s*$', re.I)
    for node in doc.body.find_all(True):
        declarations = tinycss2.parse_declaration_list(
            node.get('style', ''), skip_whitespace=True, skip_comments=True,
        )
        if any(item.type != 'declaration' for item in declarations):
            continue
        values = []
        node_changed = False
        is_grid = False
        for item in declarations:
            value = tinycss2.serialize(item.value).strip()
            if item.lower_name == 'display' and value.lower() in {'grid', 'inline-grid'}:
                is_grid = True
            values.append((item, value))
        if not is_grid:
            continue
        rebuilt = []
        for item, value in values:
            if item.lower_name == 'grid-template-columns':
                match = fixed_track.fullmatch(value)
                if match:
                    value = f'minmax(0,min(100%,{match.group(1)}))'
                    node_changed = True
            rebuilt.append(f'{item.name}:{value}' + (' !important' if item.important else ''))
        if node_changed:
            node['style'] = ';'.join(rebuilt)
            changed = True
    return str(doc) if changed else html


def fit_relayout_flex_overflow(html):
    """Let responsive flex content shrink inside its measured container.

    This narrowly repairs generated relayouts that use non-shrinking flex
    children inside wrapping containers. It preserves their order and basis,
    and does not choose a layout, set typography, or force word wrapping.
    """
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(html)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return html
    doc = parse(html)

    def update_style(node, transform):
        raw = node.get('style', '')
        parsed = tinycss2.parse_declaration_list(raw, skip_whitespace=True, skip_comments=True)
        if any(item.type != 'declaration' for item in parsed):
            return False
        values = []
        changed = False
        names = {item.lower_name for item in parsed}
        for item in parsed:
            value = tinycss2.serialize(item.value).strip()
            replacement = transform(item.lower_name, value)
            if replacement is not None and replacement != value:
                value, changed = replacement, True
            values.append(f'{item.name}:{value}' + (' !important' if item.important else ''))
        extra = []
        if 'box-sizing' not in names and node.name in {'article', 'main'} and node.get('id') in {'product-detail', 'product-content'}:
            extra.append('box-sizing:border-box')
        if changed or extra:
            node['style'] = ';'.join([*values, *extra])
            return True
        return False

    changed = False
    for node in doc.body.find_all(True):
        changed |= update_style(node, lambda name, value: (
            re.sub(r'^(\s*\d*\.?\d+)\s+0\s+(\d*\.?\d+px)\s*$', r'\1 1 \2', value)
            if name == 'flex' and re.fullmatch(r'\s*\d*\.?\d+\s+0\s+\d*\.?\d+px\s*', value) else None
        ))
        parent = node.parent
        parent_style = tinycss2.parse_declaration_list(
            parent.get('style', '') if getattr(parent, 'get', None) else '',
            skip_whitespace=True, skip_comments=True,
        )
        if (node.get('style') and not any(item.type != 'declaration' for item in parent_style)
                and {item.lower_name: tinycss2.serialize(item.value).strip().lower()
                     for item in parent_style}.get('display') in {'flex', 'inline-flex'}
                and {item.lower_name: tinycss2.serialize(item.value).strip().lower()
                     for item in parent_style}.get('flex-wrap') == 'wrap'):
            parsed = tinycss2.parse_declaration_list(node.get('style', ''), skip_whitespace=True,
                                                      skip_comments=True)
            flex_value = next((tinycss2.serialize(item.value).strip().lower()
                               for item in parsed if item.type == 'declaration'
                               and item.lower_name == 'flex'), '')
            if flex_value == '0 0 auto':
                changed |= update_style(node, lambda name, value: '0 1 auto'
                                        if name == 'flex' and value.strip().lower() == '0 0 auto'
                                        else None)
                parsed = tinycss2.parse_declaration_list(node.get('style', ''), skip_whitespace=True,
                                                          skip_comments=True)
                if not any(item.type == 'declaration' and item.lower_name == 'min-width'
                           for item in parsed):
                    node['style'] = node.get('style', '').rstrip(';') + ';min-width:0'
                    changed = True
        if node.get('style') and re.search(r'(?:^|;)\s*flex\s*:\s*\d*\.?\d+\s+1\s+\d*\.?\d+px', node['style']):
            changed |= update_style(node, lambda name, value: '0' if name == 'min-width' else None)
            if 'min-width:' not in node.get('style', ''):
                node['style'] = node.get('style', '').rstrip(';') + ';min-width:0'
                changed = True
    normalized = str(doc) if changed else html
    return fit_bounded_single_grid_tracks(normalized)


def apply_planned_layout_fit(html, plan, viewport_width, previous_layout=None):
    """Apply narrow, measurable layout corrections to model-generated hero HTML.

    It fits an existing horizontal title/image flex group to the viewport, or
    converts a model height cap into a proportional width when the plan is
    stacked. It preserves all text and image sources and does not invent a
    layout when the model has not produced the corresponding structure.
    """
    relation = (plan or {}).get('hero_layout')
    if not (plan or {}).get('layout_change_required'):
        return html
    doc = parse(html)
    title = doc.select_one('#product-title') or doc.body.find('h1')
    image = doc.select_one('#product-image img') or doc.body.find('img')
    if not title or not image:
        return html
    if relation == 'stacked':
        parsed = tinycss2.parse_declaration_list(image.get('style', ''), skip_whitespace=True, skip_comments=True)
        if any(item.type != 'declaration' for item in parsed):
            return html
        styles = {item.lower_name: tinycss2.serialize(item.value).strip() for item in parsed}
        cap = re.fullmatch(r'\s*(\d*\.?\d+)px\s*', styles.get('max-height', ''))
        if cap and styles.get('height', '').lower() == 'auto' and styles.get('width', '').lower() in {'100%', '100.0%'}:
            src = image.get('src', '')
            anchors = (previous_layout or {}).get('anchors', [])
            original = next((item for item in anchors if item.get('key', '').startswith(f'IMG:{src}:')), None)
            if original and original.get('h', 0) > 0:
                ratio = min(1.0, float(cap.group(1)) / original['h'])
                if ratio < 0.9:
                    styles.pop('max-height', None)
                    styles['max-width'] = f'{ratio * 100:.1f}%'
                    image['style'] = ';'.join(f'{key}:{value}' for key, value in styles.items())
                    return str(doc)
        return html
    if relation not in {'left', 'right'} or viewport_width < 560:
        return html
    title_ancestors = [title, *title.parents]
    image_ancestors = [image, *image.parents]
    common = next((node for node in title_ancestors if node in image_ancestors), None)
    if not common or common.name in {'body', 'html', 'article'}:
        return html

    def branch(node):
        while node.parent is not common and node.parent is not None:
            node = node.parent
        return node if node.parent is common else None

    text_branch, image_branch = branch(title), branch(image)
    if not text_branch or not image_branch or text_branch is image_branch:
        return html

    def declarations(node):
        parsed = tinycss2.parse_declaration_list(node.get('style', ''), skip_whitespace=True, skip_comments=True)
        if any(item.type != 'declaration' for item in parsed):
            return None
        return {item.lower_name: tinycss2.serialize(item.value).strip() for item in parsed}

    parent_style = declarations(common)
    text_style, image_style = declarations(text_branch), declarations(image_branch)
    if parent_style is None or text_style is None or image_style is None:
        return html
    if parent_style.get('display', '').lower() not in {'flex', 'inline-flex'}:
        return html

    children = list(common.children)
    text_index = children.index(text_branch)
    image_index = children.index(image_branch)
    if relation == 'right' and image_index > text_index:
        image_branch.extract()
        text_branch.insert_before(image_branch)
    elif relation == 'left' and text_index > image_index:
        text_branch.extract()
        image_branch.insert_before(text_branch)

    def basis(style):
        match = re.search(r'(?i)(?:^|\s)(\d*\.?\d+)\s+\d*\.?\d+\s+(\d*\.?\d+)px(?:\s|$)', style.get('flex', ''))
        return float(match.group(2)) if match else 0.0

    text_basis, image_basis = basis(text_style), basis(image_style)
    ratio = max(1.0, min(3.0, text_basis / image_basis if image_basis else 1.7))
    for node, style, weight in [
        (text_branch, text_style, ratio),
        (image_branch, image_style, 1.0),
    ]:
        style.pop('order', None)
        style.update({'flex': f'{weight:g} 1 0px', 'min-width': '0', 'box-sizing': 'border-box'})
        node['style'] = ';'.join(f'{key}:{value}' for key, value in style.items())
    parent_style['flex-wrap'] = 'nowrap'
    parent_style.setdefault('box-sizing', 'border-box')
    common['style'] = ';'.join(f'{key}:{value}' for key, value in parent_style.items())
    return str(doc)


def expand_standalone_tables(html):
    """Keep unpaired product-specification tables at the readable content width."""
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(html)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return html
    doc = parse(html)
    changed = False
    for table in doc.body.find_all('table'):
        # A table deliberately paired with another column keeps its planned size.
        ancestor = table.parent
        paired = False
        while ancestor and ancestor is not doc.body:
            style = ancestor.get('style', '')
            declarations = tinycss2.parse_declaration_list(style, skip_whitespace=True, skip_comments=True)
            if any(item.type == 'declaration' and item.lower_name == 'display'
                   and tinycss2.serialize(item.value).strip().lower() in {'flex', 'grid', 'inline-flex', 'inline-grid'}
                   for item in declarations):
                paired = True
                break
            ancestor = ancestor.parent
        if paired:
            continue
        declarations = tinycss2.parse_declaration_list(table.get('style', ''), skip_whitespace=True, skip_comments=True)
        if any(item.type != 'declaration' for item in declarations):
            continue
        values = [f'{item.name}:{tinycss2.serialize(item.value).strip()}' + (' !important' if item.important else '')
                  for item in declarations if item.lower_name not in {'width', 'max-width', 'box-sizing'}]
        values.extend(['width:100%', 'max-width:none', 'box-sizing:border-box'])
        table['style'] = ';'.join(values)
        changed = True
    return str(doc) if changed else html


def contain_fixed_width_tables(html):
    """Keep intrinsically wide tables inside the page while preserving their layout.

    Rich-text HTML has no reliable media-query contract. A horizontal scroll
    wrapper lets a table retain its designed columns on narrow screens without
    expanding the document viewport or dropping table data.
    """
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(html)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return html
    doc = parse(html)
    changed = False
    fixed_length = re.compile(r'^\s*(?:\d*\.)?\d+(?:px|rem|em|vw|vh|pt|pc|cm|mm|in)?\s*$', re.I)

    for table in doc.body.find_all('table'):
        declarations = tinycss2.parse_declaration_list(
            table.get('style', ''), skip_whitespace=True, skip_comments=True,
        )
        if any(item.type != 'declaration' for item in declarations):
            continue
        intrinsically_wide = any(
            item.lower_name == 'min-width'
            and fixed_length.fullmatch(tinycss2.serialize(item.value))
            and float(re.match(r'^\s*((?:\d*\.)?\d+)', tinycss2.serialize(item.value)).group(1)) > 0
            for item in declarations
        )
        if not intrinsically_wide:
            width = str(table.get('width', '')).strip()
            intrinsically_wide = bool(
                fixed_length.fullmatch(width)
                and float(re.match(r'^\s*((?:\d*\.)?\d+)', width).group(1)) > 0
            )
        if not intrinsically_wide:
            continue

        parent = table.parent
        parent_declarations = tinycss2.parse_declaration_list(
            parent.get('style', '') if getattr(parent, 'get', None) else '',
            skip_whitespace=True, skip_comments=True,
        )
        if any(item.type == 'declaration'
               and item.lower_name in {'overflow', 'overflow-x'}
               and tinycss2.serialize(item.value).strip().lower() in {'auto', 'scroll', 'overlay'}
               for item in parent_declarations):
            continue

        wrapper = doc.new_tag('div')
        wrapper['style'] = ('display:block;width:100%;max-width:100%;min-width:0;'
                            'overflow-x:auto;box-sizing:border-box')
        table.insert_before(wrapper)
        wrapper.append(table.extract())
        changed = True

    return str(doc) if changed else html


def preserve_table_row_associations(source, candidate):
    """Restore source table structure when generated cell text was rearranged.

    Keep the design's inline table styles by matching corresponding structural
    nodes in document order. Content and row/cell associations always come from
    the original table; the normal validator still checks the final document.
    """
    source_doc, output_doc = parse(source), parse(candidate)
    source_tables = source_doc.body.find_all('table')
    output_tables = output_doc.body.find_all('table')
    if not source_tables or len(source_tables) != len(output_tables):
        return candidate

    def rows(table):
        return [
            tuple(re.sub(r'\s+', ' ', cell.get_text()).strip() for cell in row.find_all(['th', 'td'], recursive=False))
            for row in table.find_all('tr')
        ]

    changed = False
    for source_table, output_table in zip(source_tables, output_tables):
        if rows(source_table) == rows(output_table):
            continue
        restored = deepcopy(source_table)
        for tag in ['table', 'caption', 'colgroup', 'col', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td']:
            original_nodes = [restored] if tag == 'table' else restored.find_all(tag)
            output_nodes = [output_table] if tag == 'table' else output_table.find_all(tag)
            for original_node, output_node in zip(original_nodes, output_nodes):
                if output_node.has_attr('style'):
                    original_node['style'] = output_node['style']
        output_table.replace_with(restored)
        changed = True
    return str(output_doc) if changed else candidate


def populate_explicit_side_by_side_columns(html, requirements):
    """Move existing content into a generated empty peer column when explicitly requested."""
    if not re.search(r'(?:左侧.{0,80}右侧|右侧.{0,80}左侧|左右.{0,16}(?:并列|并排|分栏|两列|布局)|'
                     r'(?:left|right).{0,80}(?:right|left).{0,24}(?:side[- ]by[- ]side|two[- ]column|columns?))',
                     requirements or '', re.I):
        return html
    doc = parse(html)
    title_names = [title.strip() for title in re.findall(r'[“\"「](.+?)[”\"」]', requirements or '')]
    containers = [node for node in doc.body.find_all(True)
                  if re.search(r'(?i)(?:^|;)\s*display\s*:\s*(?:flex|grid)\b', node.get('style', ''))]
    relevant = []
    for title in title_names:
        heading = next((node for node in doc.body.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'strong'])
                        if title.casefold() in node.get_text(' ', strip=True).casefold()), None)
        if heading:
            ancestor = heading.parent
            while ancestor is not None and ancestor is not doc.body:
                scoped = [node for node in ancestor.find_all(True) if node in containers]
                if scoped:
                    relevant = scoped
                    break
                ancestor = ancestor.parent
            if relevant:
                break
    if not relevant:
        relevant = containers[-1:]

    def has_content(node):
        text = ''.join(str(item) for item in node.find_all(string=True)
                       if not isinstance(item, Comment)
                       and not any(parent.name in {'a', 'button'} for parent in item.parents))
        return bool(text.strip() or node.find(['img', 'table']))

    for layout in relevant:
        children = layout.find_all(True, recursive=False)
        populated = [child for child in children if has_content(child)]
        empty = [child for child in children if not has_content(child)]
        if len(populated) != 1:
            continue
        source_column = populated[0]
        if empty:
            target_column = empty[-1]
        elif len(children) == 1:
            # Some model outputs omit the requested peer column entirely.
            # Recreate a sibling using only the source column's layout styling.
            target_column = doc.new_tag(source_column.name)
            for attribute in ['style', 'class']:
                if source_column.has_attr(attribute):
                    target_column[attribute] = deepcopy(source_column[attribute])
            layout.append(target_column)
        else:
            continue
        block_tags = {'p', 'ul', 'ol', 'table', 'figure', 'blockquote', 'h3', 'h4'}
        units = []
        for node in source_column.find_all(list(block_tags)):
            parent = node.parent
            nested = False
            while parent is not None and parent is not source_column:
                if parent.name in block_tags:
                    nested = True
                    break
                parent = parent.parent
            if not nested:
                units.append(node)
        if len(units) < 2:
            # Inline spans often preserve the distinct semantic parts of a
            # single paragraph. Move the later span(s), keeping copy intact.
            paragraphs = source_column.find_all('p')
            if len(paragraphs) == 1:
                spans = [span for span in paragraphs[0].find_all('span') if span.get_text(strip=True)]
                units = spans if len(spans) >= 2 else []
        if len(units) < 2:
            continue
        split_at = max(1, len(units) // 2)
        for unit in units[split_at:]:
            moved = unit.extract()
            if moved.name == 'span':
                wrapper = doc.new_tag('div')
                wrapper.append(moved)
                target_column.append(wrapper)
            else:
                target_column.append(moved)
        return str(doc)
    return html
