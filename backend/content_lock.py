"""Protect source text while the model designs a new layout."""
import hashlib
import copy
import re
from collections import Counter
from bs4 import Comment, NavigableString, Tag
import html5lib
from .validation import parse


def placeholder_errors(candidate, mapping):
    text = ''.join(str(node) for node in parse(candidate).body.find_all(string=True) if not isinstance(node, Comment))
    errors = []
    for token in mapping:
        count = text.count(token)
        if count != 1 or candidate.count(token) != 1:
            errors.append(f'{token} 正文出现 {count} 次，全文出现 {candidate.count(token)} 次，必须只在正文出现一次')
    return errors


_SEMANTIC_BLOCK_TAGS = {
    'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'dt', 'dd',
    'blockquote', 'figcaption', 'summary', 'caption', 'th', 'td',
}
_SEMANTIC_ROLES = {
    'heading': {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'},
    'paragraph': {'p', 'blockquote', 'figcaption', 'summary', 'caption'},
    'list_item': {'li', 'dt', 'dd'},
    'table_header': {'th'},
    'table_cell': {'td'},
}
_ROLE_BY_TAG = {tag: role for role, tags in _SEMANTIC_ROLES.items() for tag in tags}


def _nearest_semantic_block(node):
    current = node if isinstance(node, Tag) else getattr(node, 'parent', None)
    while isinstance(current, Tag):
        if current.name in _SEMANTIC_BLOCK_TAGS:
            return current
        current = current.parent
    return None


def _token_occurrences(doc, mapping):
    occurrences = {}
    for token in mapping:
        nodes = [node for node in doc.body.find_all(string=True) if token in str(node)]
        occurrences[token] = nodes
    return occurrences


def semantic_block_errors(locked_source, candidate, mapping):
    """Ensure protected source text stays in a compatible semantic block."""
    source = parse(locked_source)
    result = parse(candidate)
    source_tokens = _token_occurrences(source, mapping)
    candidate_tokens = _token_occurrences(result, mapping)
    errors = []
    for token, nodes in source_tokens.items():
        if len(nodes) != 1:
            continue
        source_block = _nearest_semantic_block(nodes[0].parent)
        if not source_block:
            continue
        role = _ROLE_BY_TAG[source_block.name]
        result_nodes = candidate_tokens.get(token, [])
        if len(result_nodes) != 1:
            continue
        result_ancestors = [result_nodes[0].parent, *result_nodes[0].parent.parents]
        if any(ancestor.name in _SEMANTIC_ROLES[role]
               for ancestor in result_ancestors if isinstance(ancestor, Tag)):
            continue
        # A paragraph whose complete content is a single link may be restyled
        # as a standalone CTA during relayout. The link identity (href and
        # label) is independently protected; the paragraph wrapper is not
        # meaningful content structure in that case.
        if role == 'paragraph':
            source_links = source_block.find_all('a')
            source_text = re.sub(r'\s+', ' ', source_block.get_text(' ', strip=True)).strip()
            linked_text = re.sub(r'\s+', ' ', ' '.join(
                link.get_text(' ', strip=True) for link in source_links)).strip()
            remains_link = any(isinstance(node, Tag) and node.name == 'a'
                               for node in result_ancestors)
            if len(source_links) == 1 and source_text == linked_text and remains_link:
                continue
        label = '标题' if role == 'heading' else '列表项' if role == 'list_item' else '表格单元格' if role.startswith('table_') else '段落'
        destination = next((ancestor.name for ancestor in result_ancestors
                            if isinstance(ancestor, Tag)
                            and ancestor.name in _SEMANTIC_BLOCK_TAGS), None)
        destination_text = f'被放入 <{destination}>' if destination else '脱离了对应的语义内容块'
        errors.append(
            f'原有{label}内容{destination_text}，与原结构不对应；'
            f'请恢复为{label}内容，保持文字完整且不要并入其他类型内容。'
        )
        if len(errors) >= 5:
            break
    return list(dict.fromkeys(errors))


def restore_semantic_blocks(locked_source, candidate, mapping):
    """Rebind protected text to an empty semantic block when a layout draft moved it.

    Text placeholders are globally unique, but global uniqueness alone does not
    preserve heading/list/table roles. When a model leaves a new empty semantic
    block and moves its protected text elsewhere, restore the original block's
    inline contents into that empty block and remove the displaced placeholder.
    Ambiguous or unsafe markup is left unchanged for normal validation/retry.
    """
    if not mapping:
        return candidate
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return candidate
    from .validation import safety_errors
    if safety_errors(parse(candidate)):
        return candidate

    source = parse(locked_source)
    result = parse(candidate)
    source_occurrences = _token_occurrences(source, mapping)
    candidate_occurrences = _token_occurrences(result, mapping)
    source_blocks = []
    for block in source.body.find_all(list(_SEMANTIC_BLOCK_TAGS)):
        tokens = []
        for token, nodes in source_occurrences.items():
            if len(nodes) == 1 and _nearest_semantic_block(nodes[0].parent) is block:
                tokens.append(token)
        if tokens:
            source_blocks.append((block, tokens))

    source_empty = Counter(
        block.name for block in source.body.find_all(list(_SEMANTIC_BLOCK_TAGS))
        if not block.get_text(strip=True) and not block.find(['img', 'table'])
    )
    used_targets = set()
    for source_block, tokens in source_blocks:
        current_nodes = [node for token in tokens for node in candidate_occurrences.get(token, [])]
        if not current_nodes:
            continue
        role = _ROLE_BY_TAG[source_block.name]
        if all(any(ancestor.name in _SEMANTIC_ROLES[role]
                   for ancestor in [node.parent, *node.parent.parents]
                   if isinstance(ancestor, Tag)) for node in current_nodes):
            continue

        # Copying a text block is safe only when it contains no nested block or
        # media/link structure whose identity is managed by another guardrail.
        if (source_block.find(list(_SEMANTIC_BLOCK_TAGS - {source_block.name}))
                or source_block.find(['a', 'img', 'video', 'audio', 'iframe'])):
            continue

        candidates = []
        for tag in _SEMANTIC_ROLES[role]:
            candidates.extend(result.body.find_all(tag))
        candidates.sort(key=lambda node: len(list(node.parents)))
        empty_by_tag = {}
        for node in candidates:
            if (node.get_text(strip=True) or node.find(['img', 'table'])
                    or id(node) in used_targets):
                continue
            empty_by_tag.setdefault(node.name, []).append(node)
        available = []
        for tag, nodes in empty_by_tag.items():
            available.extend(nodes[source_empty[tag]:])
        if not available:
            # A reformat model sometimes moves an entire protected paragraph
            # into a heading/list item instead of leaving an empty paragraph
            # for the in-place recovery above. Rebuild that source paragraph
            # from its exact locked tokens and place it beside the nearest
            # surviving source block. The final HTML validator still checks
            # structure, text, links and safety before anything is applied.
            if source_block.name in {'p', 'blockquote', 'figcaption', 'summary', 'caption',
                                     'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
                source_order = list(mapping)
                indexes = [source_order.index(token) for token in tokens]
                low, high = min(indexes), max(indexes)
                neighbors = [
                    (index, token) for index, token in enumerate(source_order)
                    if token not in tokens
                    and result.body.find(string=lambda value: value and token in value)
                ]
                neighbor_candidates = []
                neighbor_candidates.extend(
                    (low - index, index, token, False)
                    for index, token in neighbors if index < low
                )
                neighbor_candidates.extend(
                    (index - high, index, token, True)
                    for index, token in neighbors if index > high
                )
                target = None
                before = False
                for _, _, neighbor, insert_before in sorted(neighbor_candidates):
                    target_node = result.body.find(string=lambda value, token=neighbor:
                                                   value and token in value)
                    target = _nearest_semantic_block(target_node)
                    if target is not None:
                        before = insert_before
                        break
                if target is not None:
                    if target.name in {'li', 'dt', 'dd'} and target.parent:
                        target = target.parent
                    while target.parent and target.parent.name in {'td', 'th', 'tr', 'tbody', 'thead', 'tfoot'}:
                        target = target.parent
                    restored_block = copy.deepcopy(source_block)
                    existing_id = restored_block.get('id')
                    if existing_id and result.find(id=existing_id):
                        restored_block.attrs.pop('id', None)
                    displaced_semantic_blocks = set()
                    for node in list(result.body.find_all(string=True)):
                        value = str(node)
                        for token in tokens:
                            value = value.replace(token, '')
                        if value != str(node):
                            semantic = _nearest_semantic_block(node.parent)
                            if semantic is not None:
                                displaced_semantic_blocks.add(semantic)
                            node.replace_with(NavigableString(value))
                    for displaced in displaced_semantic_blocks:
                        if (not displaced.get_text(strip=True)
                                and not displaced.find(['img', 'table', 'a', 'video', 'audio', 'iframe'])):
                            displaced.decompose()
                    if before:
                        target.insert_before(restored_block)
                    else:
                        target.insert_after(restored_block)
                    for node in list(result.body.find_all(
                            ['span', 'strong', 'em', 'b', 'i', 'u', 's', 'mark', 'small', 'sub', 'sup'])):
                        if not node.get_text(strip=True) and not node.find(True):
                            node.decompose()
                    candidate = str(result)
                    candidate_occurrences = _token_occurrences(result, mapping)
            continue

        order = {id(node): index for index, node in enumerate(result.body.descendants)}
        token_positions = [order.get(id(node.parent), 0) for node in current_nodes]
        target = min(available, key=lambda node: min(
            abs(order.get(id(node), 0) - position) for position in token_positions
        ))
        used_targets.add(id(target))

        target.clear()
        for child in list(source_block.contents):
            target.append(copy.deepcopy(child))

        for node in list(result.body.find_all(string=True)):
            if node.parent is target or target in node.parent.parents:
                continue
            value = str(node)
            for token in tokens:
                value = value.replace(token, '')
            if value != str(node):
                node.replace_with(NavigableString(value))

        # Remove only empty inline formatting shells left at the former site.
        for node in list(result.body.find_all(['span', 'strong', 'em', 'b', 'i', 'u', 's', 'mark', 'small', 'sub', 'sup'])):
            if not node.get_text(strip=True) and not node.find(True):
                node.decompose()
        candidate_occurrences = _token_occurrences(result, mapping)

    return str(result)


def lock_text(source):
    doc = parse(source)
    prefix = 'UEE_TEXT_' + hashlib.sha256(source.encode()).hexdigest()[:12] + '_'
    while prefix in source:
        prefix += 'X'
    mapping = {}
    for node in list(doc.body.find_all(string=True)):
        if isinstance(node, Comment) or not str(node).strip():
            continue
        token = prefix + str(len(mapping)) + '_END'
        mapping[token] = str(node)
        node.replace_with(token)
    return str(doc), mapping


def lock_media(source):
    """Give movable images and links stable identities for exact attribute restoration."""
    doc = parse(source)
    prefix = 'UEE_MEDIA_' + hashlib.sha256(source.encode()).hexdigest()[:12] + '_'
    mapping = {}
    descendants = list(doc.body.descendants) if doc.body else []
    for node in doc.body.find_all(['img', 'a']):
        token = prefix + str(len(mapping)) + '_END'
        if node.name == 'img':
            index = descendants.index(node)
            before_anchor = next((match.group(0) for item in reversed(descendants[:index])
                                  if isinstance(item, NavigableString)
                                  for match in [re.search(r'UEE_TEXT_[0-9a-f]+_\d+_END', str(item))]
                                  if match), '')
            after_anchor = next((match.group(0) for item in descendants[index + 1:]
                                 if isinstance(item, NavigableString)
                                 for match in [re.search(r'UEE_TEXT_[0-9a-f]+_\d+_END', str(item))]
                                 if match), '')
            mapping[token] = {
                'tag': 'img', 'src': node.get('src', ''), 'alt': node.get('alt', ''),
                'attrs': {name: copy.deepcopy(value) for name, value in node.attrs.items()},
                'before_anchor': before_anchor, 'after_anchor': after_anchor,
            }
        else:
            mapping[token] = {'tag': 'a', 'href': node.get('href', ''),
                              'label': node.get_text(' ', strip=True)}
        node['data-uee-media'] = token
    return str(doc), mapping


def _media_anchor_node(doc, token):
    if not token or not doc.body:
        return None
    return doc.body.find(string=lambda value: value and token in str(value))


def _media_branch(node, ancestor):
    branch = node if isinstance(node, Tag) else getattr(node, 'parent', None)
    while branch is not None and branch.parent is not ancestor:
        branch = branch.parent
    return branch


def _insert_restored_media(doc, image, original):
    """Put a dropped source image back next to its protected source text anchors."""
    before = _media_anchor_node(doc, original.get('before_anchor', ''))
    after = _media_anchor_node(doc, original.get('after_anchor', ''))
    if before is not None and after is not None:
        after_ancestors = {id(parent) for parent in [after.parent, *after.parent.parents]
                           if isinstance(parent, Tag)}
        common = next((parent for parent in [before.parent, *before.parent.parents]
                       if isinstance(parent, Tag) and id(parent) in after_ancestors), None)
        if common is not None:
            before_branch = _media_branch(before, common)
            after_branch = _media_branch(after, common)
            if before_branch is not None and after_branch is not None and before_branch is not after_branch:
                children = list(common.children)
                if children.index(before_branch) < children.index(after_branch):
                    before_branch.insert_after(image)
                else:
                    after_branch.insert_before(image)
                return
            if before_branch is after_branch:
                before.insert_after(image)
                return
    if before is not None:
        anchor = _nearest_semantic_block(before.parent) or before.parent
        if anchor is not None:
            anchor.insert_after(image)
            return
    if after is not None:
        anchor = _nearest_semantic_block(after.parent) or after.parent
        if anchor is not None:
            anchor.insert_before(image)
            return
    container = doc.body.find(['main', 'article']) if doc.body else None
    (container or doc.body).append(image)


def restore_media(candidate, mapping, allowed_insertions=None):
    """Restore source image/link attributes when their stable identity survived layout."""
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return candidate
    doc = parse(candidate)
    image_alts = Counter(value['alt'] for value in mapping.values() if value['tag'] == 'img')
    link_labels = Counter(value['label'] for value in mapping.values() if value['tag'] == 'a')
    insertion_counts = Counter()
    insertion_alt = {}
    for item in allowed_insertions or []:
        if not isinstance(item, dict) or not isinstance(item.get('src'), str) or not item['src']:
            continue
        src = item['src']
        insertion_counts[src] += 1
        insertion_alt[src] = item.get('alt') if isinstance(item.get('alt'), str) else ''
    candidate_alts = Counter(node.get('alt', '') for node in doc.body.find_all('img'))
    candidate_labels = Counter(node.get_text(' ', strip=True) for node in doc.body.find_all('a'))
    restored_tokens = set()
    for node in doc.body.find_all(['img', 'a']):
        token = node.attrs.pop('data-uee-media', None)
        original = mapping.get(token)
        if original:
            restored_tokens.add(token)
        if not original and node.name == 'img' and insertion_counts[node.get('src', '')] > 0:
            src = node.get('src', '')
            insertion_counts[src] -= 1
            original = {'tag': 'img', 'src': src, 'alt': insertion_alt[src]}
        if not original and node.name == 'img':
            alt = node.get('alt', '')
            matching = [(key, value) for key, value in mapping.items()
                        if value['tag'] == 'img' and key not in restored_tokens
                        and value['src'] == node.get('src', '') and value['alt'] == alt]
            if not matching and alt and image_alts[alt] == candidate_alts[alt] == 1:
                matching = [(key, value) for key, value in mapping.items()
                            if value['tag'] == 'img' and key not in restored_tokens
                            and value['alt'] == alt]
            if matching:
                token, original = matching[0]
                restored_tokens.add(token)
        if not original and node.name == 'a':
            label = node.get_text(' ', strip=True)
            if label and link_labels[label] == candidate_labels[label] == 1:
                original = next(value for value in mapping.values()
                                if value['tag'] == 'a' and value['label'] == label)
        if not original or node.name != original['tag']:
            if node.name == 'img':
                node.decompose()
            else:
                node.unwrap()
            continue
        if node.name == 'img':
            node['src'] = original['src']
            node['alt'] = original['alt']
        else:
            node['href'] = original['href']
    for token, original in mapping.items():
        if original.get('tag') != 'img' or token in restored_tokens:
            continue
        image = doc.new_tag('img')
        image.attrs = copy.deepcopy(original.get('attrs') or {})
        image.attrs.pop('data-uee-media', None)
        image['src'] = original['src']
        image['alt'] = original['alt']
        _insert_restored_media(doc, image, original)
        restored_tokens.add(token)
    return str(doc)


def retokenize_plain_copy(candidate, mapping):
    """Map exact original phrases back to slots when Qwen copied the prose.

    A model may ignore the placeholder protocol and reproduce the source text
    from content_reference. Only exact, contiguous source phrases are accepted;
    missing or rewritten phrases still fail placeholder validation.
    """
    if not mapping:
        return candidate
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return candidate
    doc = parse(candidate)
    normalize = lambda value: re.sub(r'\s+', ' ', str(value)).strip()
    changed = False
    for token, original in mapping.items():
        if doc.body.find(string=lambda value: value and token in value):
            continue
        target = normalize(original)
        if not target:
            continue
        nodes = [node for node in doc.body.find_all(string=True)
                 if not isinstance(node, Comment) and node.parent.name not in {'script', 'style'}
                 and normalize(node) and 'UEE_TEXT_' not in str(node)]
        match = None
        for node in nodes:
            if normalize(node) == target:
                match = [node]
                break
        if not match:
            for count in (2, 3, 4):
                for index in range(len(nodes) - count + 1):
                    group = nodes[index:index + count]
                    if normalize(' '.join(str(node) for node in group)) == target:
                        match = group
                        break
                if match:
                    break
        if not match:
            continue
        match[0].replace_with(token)
        for node in match[1:]:
            parent = node.parent
            node.extract()
            if parent.name in {'p', 'span', 'strong', 'em'} and not parent.get_text(strip=True) and not parent.find(True):
                parent.decompose()
        changed = True
    return str(doc) if changed else candidate


def restore_missing_plain_blocks(locked_source, candidate, mapping):
    """Restore missing source copy from safe text-only blocks near its neighbors.

    Ambiguous structures, duplicate tokens and unsafe or malformed candidates
    remain untouched and are rejected by the usual validation gate.
    """
    import html5lib
    from .validation import safety_errors
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return candidate
    source = parse(locked_source)
    result = parse(candidate)
    if safety_errors(result) or any(candidate.count(token) > 1 for token in mapping):
        return candidate
    tokens = list(mapping)
    block_names = {'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote',
                   'li', 'dt', 'dd', 'figcaption', 'summary', 'div'}

    def text_block(node):
        block = node
        while block and block.name not in block_names:
            block = block.parent
        if not isinstance(block, Tag):
            return None
        # A div is recoverable only when it is a text leaf, rather than a
        # section/container whose clone could duplicate whole modules.
        if block.name == 'div' and block.find(list(block_names - {'div'})):
            return None
        if block.find(['a', 'img', 'video', 'audio', 'iframe']):
            return None
        return block

    missing_by_block = {}
    for token in tokens:
        if candidate.count(token):
            continue
        text_nodes = source.body.find_all(string=lambda text: text and token in text)
        if len(text_nodes) != 1:
            # Keep ambiguous slots for the final integrity validator. A bad
            # slot should not prevent safe, independent source blocks from
            # being recovered below.
            continue
        block = text_block(text_nodes[0].parent)
        if not block:
            # Link/media-bearing blocks have their own identity checks. Leave
            # these slots unresolved without abandoning plain-text recovery.
            continue
        missing_by_block.setdefault(id(block), (block, []))[1].append(token)

    def strip_unneeded_copy(clone, needed):
        for node in list(clone.find_all(string=True)):
            value = str(node)
            if 'UEE_TEXT_' not in value:
                continue
            retained = ''.join(token for token in tokens if token in value and token in needed)
            node.replace_with(NavigableString(retained))
        for node in list(clone.find_all(True)):
            node.attrs.pop('id', None)
            if node.name in {'span', 'strong', 'em', 'b', 'i', 'u', 's', 'mark', 'small', 'sub', 'sup'} and not node.get_text(strip=True) and not node.find(True):
                node.decompose()
        return clone

    for block, missing in missing_by_block.values():
        result = parse(candidate)
        clone = strip_unneeded_copy(copy.deepcopy(block), set(missing))
        if any(candidate.count(token) > 1 for token in mapping):
            return candidate
        if not any(clone.find(string=lambda value: value and token in value)
                   for token in missing):
            continue

        # A stable block id lets us restore a dropped inline fragment into the
        # corresponding output block without duplicating the surrounding copy.
        original_id = block.get('id')
        existing_matches = result.find_all(id=original_id) if original_id else []
        existing = existing_matches[0] if len(existing_matches) == 1 else None
        if existing and existing.name != block.name:
            continue
        if existing:
            block_tokens = [token for token in tokens
                            if block.find(string=lambda value: value and token in value)]
            present_positions = [i for i, token in enumerate(block_tokens)
                                 if existing.find(string=lambda value: value and token in value)]
            missing_positions = [i for i, token in enumerate(block_tokens) if token in missing]
            if present_positions and missing_positions and max(present_positions) < min(missing_positions):
                for child in list(clone.contents):
                    existing.append(child.extract())
                candidate = str(result)
                continue
            if present_positions and missing_positions and max(missing_positions) < min(present_positions):
                for child in reversed(list(clone.contents)):
                    existing.insert(0, child.extract())
                candidate = str(result)
                continue
            if not present_positions and set(block_tokens).issubset(set(missing)):
                # A unique, unchanged id is a deterministic source-to-result
                # mapping even when the model replaced every protected token
                # with newly written text. Restore the exact source block
                # contents while retaining the model's layout/style on its
                # containing element. Never guess when the id is duplicated.
                if not existing.find(['a', 'img', 'video', 'audio', 'iframe']):
                    existing.clear()
                    for child in list(clone.contents):
                        existing.append(child.extract())
                    candidate = str(result)
                    continue

        # Place the recovered block beside the closest surviving source token.
        # The source-order index decides before/after; no arbitrary target is
        # selected and link/image blocks are intentionally left to the media gate.
        missing_indexes = [tokens.index(token) for token in missing]
        low, high = min(missing_indexes), max(missing_indexes)
        neighbors = [(i, token) for i, token in enumerate(tokens)
                     if token not in missing and result.body.find(string=lambda value: value and token in value)]
        if not neighbors:
            return candidate
        previous = [item for item in neighbors if item[0] < low]
        following = [item for item in neighbors if item[0] > high]
        if previous:
            position, neighbor = max(previous, key=lambda item: item[0])
            before = False
        elif following:
            position, neighbor = min(following, key=lambda item: item[0])
            before = True
        else:
            continue
        target = result.body.find(string=lambda value: value and neighbor in value).parent
        while target and target.name not in block_names and target.parent and target.parent.name != 'body':
            target = target.parent
        if not isinstance(target, Tag) or target.name not in block_names:
            continue
        if before:
            target.insert_before(clone)
        else:
            target.insert_after(clone)
        candidate = str(result)
    return candidate


def deduplicate_text_placeholders(candidate, mapping):
    """Keep the first copy of repeated source text; reject ambiguous markup."""
    import html5lib
    from .validation import safety_errors
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return candidate
    doc = parse(candidate)
    if safety_errors(doc):
        return candidate
    nodes = [node for node in doc.body.find_all(string=True) if not isinstance(node, Comment)]
    for token in mapping:
        if candidate.count(token) != sum(str(node).count(token) for node in nodes):
            return candidate
    seen = set()
    changed = False
    for node in nodes:
        value = str(node)
        for token in mapping:
            count = value.count(token)
            if not count:
                continue
            keep = token not in seen
            if count > int(keep):
                changed = True
                if keep:
                    prefix, _, suffix = value.partition(token)
                    value = prefix + token + suffix.replace(token, '')
                else:
                    value = value.replace(token, '')
            seen.add(token)
        if value != str(node):
            node.replace_with(value)
    return str(doc) if changed else candidate


def restore_text(candidate, mapping):
    doc = parse(candidate)
    counts = Counter()
    for node in list(doc.body.find_all(string=True)):
        if isinstance(node, Comment):
            continue
        value = str(node)
        for token, original in mapping.items():
            counts[token] += value.count(token)
    # Missing/duplicated placeholders must fail normal validation; don't invent
    # a location or silently drop content to make a layout pass.
    if any(counts[token] != 1 or candidate.count(token) != 1 for token in mapping):
        return candidate
    # Relayout may only move existing content. Discard model-invented body
    # text while restoring each verified source slot, never missing slots.
    import re
    pattern = re.compile('|'.join(re.escape(token) for token in mapping))
    original_doc = parse(candidate)
    discarded_parents = []
    for node in list(original_doc.body.find_all(string=True)):
        if isinstance(node, Comment):
            continue
        tokens = pattern.findall(str(node))
        if tokens:
            node.replace_with(''.join(mapping[token] for token in tokens))
        elif str(node).strip():
            discarded_parents.append(node.parent)
            node.replace_with('')
    # Removing invented copy can leave its generated <p>/<li>/<heading>
    # wrapper empty. Remove only wrappers that became empty in this cleanup;
    # pre-existing empty source nodes remain untouched.
    for parent in discarded_parents:
        current = parent
        while current is not None and current is not original_doc.body:
            if current.get_text(strip=True) or current.find(['img', 'table', 'a']):
                break
            parent_node = current.parent
            current.decompose()
            current = parent_node
    # Keep invalid structure visible to the existing structural validator.
    import html5lib
    parser = html5lib.HTMLParser(strict=False)
    parser.parse(candidate)
    if any(not code.startswith('expected-doctype') for _, code, _ in parser.errors):
        return candidate
    return str(original_doc)
