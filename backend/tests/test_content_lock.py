from backend.content_lock import lock_text, restore_text


def test_restore_missing_plain_paragraph_by_original_neighbor():
    from backend.content_lock import restore_missing_plain_blocks, placeholder_errors
    source = '<html><head></head><body><h1>Title</h1><p>Original description.</p></body></html>'
    locked, mapping = lock_text(source)
    title, paragraph = list(mapping)
    candidate = f'<html><head></head><body><section><h1>{title}</h1></section></body></html>'
    repaired = restore_missing_plain_blocks(locked, candidate, mapping)
    assert not placeholder_errors(repaired, mapping)
    assert 'Original description.' in restore_text(repaired, mapping)
    assert paragraph in repaired


def test_missing_block_recovery_does_not_hide_unsafe_or_ambiguous_output():
    from backend.content_lock import restore_missing_plain_blocks
    locked, mapping = lock_text('<html><head></head><body><h1>Title</h1><p>Original.</p></body></html>')
    title = next(iter(mapping))
    unsafe = f'<html><head></head><body><h1>{title}</h1><script>alert(1)</script></body></html>'
    assert restore_missing_plain_blocks(locked, unsafe, mapping) == unsafe
    duplicate = f'<html><head></head><body><h1>{title}{title}</h1></body></html>'
    assert restore_missing_plain_blocks(locked, duplicate, mapping) == duplicate


def test_unrecoverable_media_text_does_not_prevent_safe_neighbor_recovery():
    from backend.content_lock import restore_missing_plain_blocks, placeholder_errors

    source = ('<html><body><p id="first">Recover this paragraph.</p>'
              '<p id="linked"><a href="https://example.com">Keep this link label.</a></p>'
              '<p id="last">Keep this neighboring paragraph.</p></body></html>')
    locked, mapping = lock_text(source)
    first, linked, last = list(mapping)
    candidate = f'<html><body><p id="last">{last}</p></body></html>'

    repaired = restore_missing_plain_blocks(locked, candidate, mapping)

    # Link-bearing content stays under the independent media/link integrity
    # checks, while safe plain copy is still restored. The final validator can
    # then report only the genuinely unresolved link text.
    assert first in repaired
    assert linked not in repaired
    assert last in repaired
    assert len(placeholder_errors(repaired, mapping)) == 1


def test_missing_nested_inline_text_is_restored_without_duplicating_surviving_slots():
    from backend.content_lock import restore_missing_plain_blocks, placeholder_errors

    source = ('<html><body><section><p id="overview">Lead <strong>balanced</strong> '
              '<em>service.</em></p><p>Next section.</p></section></body></html>')
    locked, mapping = lock_text(source)
    lead, balanced, service, next_section = list(mapping)
    candidate = (f'<html><body><section><p id="overview">{lead} '
                 f'<strong>{balanced}</strong></p><p>{next_section}</p></section></body></html>')

    repaired = restore_missing_plain_blocks(locked, candidate, mapping)

    assert placeholder_errors(repaired, mapping) == []
    restored = restore_text(repaired, mapping)
    assert restored.count('Lead') == 1
    assert restored.count('balanced') == 1
    assert restored.count('service.') == 1


def test_relayout_rebinds_heading_text_moved_out_of_its_semantic_block():
    from backend.content_lock import restore_semantic_blocks, placeholder_errors
    from backend.validation import parse, validate_document

    source = '<html><body><section><h3>Feature title</h3><p>Description text.</p></section></body></html>'
    locked, mapping = lock_text(source)
    title, description = list(mapping)
    candidate = (f'<html><body><section><h3 style="color:#174ea6"></h3>'
                 f'<p style="margin-top:1rem">{description} {title}</p>'
                 '</section></body></html>')

    repaired = restore_semantic_blocks(locked, candidate, mapping)

    assert placeholder_errors(repaired, mapping) == []
    restored = restore_text(repaired, mapping)
    doc = parse(restored)
    assert doc.select_one('h3').get_text(strip=True) == 'Feature title'
    assert 'Feature title' not in doc.select_one('p').get_text(' ', strip=True)
    assert validate_document(source, restored, 'relayout')['valid']


def test_relayout_rebuilds_missing_paragraph_block_when_model_merges_copy_into_headings():
    from backend.content_lock import restore_semantic_blocks, semantic_block_errors, placeholder_errors
    from backend.validation import parse
    from backend.html_normalization import remove_generated_empty_blocks

    source = ('<html><body><section><h2>Overview</h2><p>Lead paragraph.</p>'
              '<p>Second paragraph.</p><h2>Features</h2></section></body></html>')
    locked, mapping = lock_text(source)
    overview, lead, second, features = list(mapping)
    candidate = (f'<html><body><section><h2>{overview}</h2><h2>{lead}</h2>'
                 f'<h2>{second}</h2><h2>{features}</h2></section></body></html>')

    repaired = restore_semantic_blocks(locked, candidate, mapping)

    assert placeholder_errors(repaired, mapping) == []
    assert semantic_block_errors(locked, repaired, mapping) == []
    restored_html = remove_generated_empty_blocks(source, restore_text(repaired, mapping))
    restored = parse(restored_html)
    assert [node.get_text(' ', strip=True) for node in restored.select('p')] == [
        'Lead paragraph.', 'Second paragraph.',
    ]
    assert restored.select_one('h2').get_text(strip=True) == 'Overview'
    assert restored.select('h2')[-1].get_text(strip=True) == 'Features'


def test_semantic_recovery_covers_list_items_and_rejects_unrecoverable_role_loss():
    from backend.content_lock import restore_semantic_blocks, semantic_block_errors
    from backend.validation import parse

    source = '<html><body><ul><li>Installation options</li></ul><p>Choose a model.</p></body></html>'
    locked, mapping = lock_text(source)
    list_item, paragraph = list(mapping)
    candidate = (f'<html><body><ul><li></li></ul>'
                 f'<p style="color:#174ea6">{paragraph} {list_item}</p></body></html>')

    repaired = restore_semantic_blocks(locked, candidate, mapping)
    assert semantic_block_errors(locked, repaired, mapping) == []
    restored = restore_text(repaired, mapping)
    assert 'Installation options' in parse(restored).select_one('li').get_text(strip=True)
    assert 'Installation options' not in parse(restored).select_one('p').get_text(' ', strip=True)

    unrecoverable = f'<html><body><p>{list_item} {paragraph}</p></body></html>'
    assert semantic_block_errors(locked, unrecoverable, mapping)


def test_semantic_recovery_skips_non_block_previous_anchor_and_uses_next_block():
    from backend.content_lock import lock_text, restore_semantic_blocks, semantic_block_errors

    source = ('<html><body><a href="mailto:sales@example.com">Contact sales</a>'
              '<p>Can you provide samples?</p><p>Sample availability depends on the model.</p>'
              '</body></html>')
    locked, mapping = lock_text(source)
    contact, question, answer = list(mapping)
    candidate = (f'<html><body><a href="mailto:sales@example.com">{contact}</a>'
                 f'<h3>{question}</h3><p>{answer}</p></body></html>')

    repaired = restore_semantic_blocks(locked, candidate, mapping)

    assert semantic_block_errors(locked, repaired, mapping) == []


def test_pure_link_paragraph_can_become_a_standalone_cta_without_losing_link():
    from backend.content_lock import semantic_block_errors

    source = '<html><body><p><a href="https://example.com/spec">Download datasheet</a></p></body></html>'
    locked, mapping = lock_text(source)
    token = next(iter(mapping))
    candidate = f'<html><body><a class="button" href="https://example.com/spec">{token}</a></body></html>'

    assert semantic_block_errors(locked, candidate, mapping) == []


def test_semantic_error_feedback_names_the_destination_block_type():
    from backend.content_lock import semantic_block_errors

    source = '<html><body><p>Engineering summary.</p><h2>Product details</h2></body></html>'
    locked, mapping = lock_text(source)
    paragraph, heading = list(mapping)
    candidate = f'<html><body><h2>{paragraph}</h2><h2>{heading}</h2></body></html>'

    errors = semantic_block_errors(locked, candidate, mapping)

    assert len(errors) == 1
    assert '段落' in errors[0]
    assert '<h2>' in errors[0]


def test_duplicate_text_slots_are_deduplicated_without_losing_original_content():
    from backend.content_lock import deduplicate_text_placeholders, placeholder_errors
    locked, mapping = lock_text('<html><head></head><body><h1>Title</h1><p>Original.</p></body></html>')
    title, paragraph = list(mapping)
    candidate = f'<html><head></head><body><h1>{title}</h1><p>{paragraph}</p><p>{paragraph}</p></body></html>'
    repaired = deduplicate_text_placeholders(candidate, mapping)
    assert not placeholder_errors(repaired, mapping)
    assert restore_text(repaired, mapping).count('Original.') == 1
    unsafe = candidate.replace('</body>', '<script>alert(1)</script></body>')
    assert deduplicate_text_placeholders(unsafe, mapping) == unsafe
from backend.content_lock import placeholder_errors
from backend.validation import validate_document
from backend.tests.test_validation import SOURCE


def test_placeholder_error_names_only_the_missing_or_duplicate_slots():
    locked, mapping = lock_text(SOURCE)
    first, second = list(mapping)[:2]
    bad = locked.replace(first, '').replace(second, second + second)
    errors = placeholder_errors(bad, mapping)
    assert len(errors) == 2
    assert first in errors[0] and '0 次' in errors[0]
    assert second in errors[1] and '2 次' in errors[1]


def test_relayout_lock_restores_exact_text_and_entities_after_layout_change():
    source = SOURCE.replace('Industrial Pump', '工业泵 <strong>CP-750</strong>')
    locked, mapping = lock_text(source)
    assert '工业泵' not in locked
    changed = locked.replace('color:black', 'color:blue')
    restored = restore_text(changed, mapping)
    assert validate_document(source, restored, 'relayout')['valid']


def test_missing_duplicate_and_attribute_tokens_are_not_silently_accepted():
    locked, mapping = lock_text(SOURCE)
    token = next(iter(mapping))
    for bad in [locked.replace(token, ''), locked.replace(token, token + token), locked.replace(token, '<span title="' + token + '"></span>')]:
        assert not validate_document(SOURCE, restore_text(bad, mapping), 'relayout')['valid']


def test_lock_does_not_hide_invalid_html_or_unauthorized_added_copy():
    locked, mapping = lock_text(SOURCE)
    for bad in [locked.replace('</body>', '<script>alert(1)</script></body>')]:
        assert not validate_document(SOURCE, restore_text(bad, mapping), 'relayout')['valid']


def test_restoring_text_does_not_repair_invalid_model_markup_before_validation():
    locked, mapping = lock_text(SOURCE)
    bad = locked.replace('</body>', '</section></body>')
    assert not validate_document(SOURCE, restore_text(bad, mapping), 'relayout')['valid']


def test_relayout_discards_invented_caption_but_restores_all_source_text():
    locked, mapping = lock_text(SOURCE)
    candidate = locked.replace('color:black', 'color:blue').replace('</body>', '<p>CP-750 invented caption</p></body>')
    result = restore_text(candidate, mapping)
    assert 'invented caption' not in result
    assert '<p></p>' not in result
    assert validate_document(SOURCE, result, 'relayout')['valid']


def test_restore_text_removes_empty_wrapper_created_by_discarded_copy_but_keeps_source_empty_nodes():
    source = '<html><body><p><br></p><p>Original text.</p></body></html>'
    locked, mapping = lock_text(source)
    candidate = locked.replace('</body>', '<section><h2>Invented heading</h2><p>Invented copy</p></section></body>')
    result = restore_text(candidate, mapping)
    assert '<p><br/></p>' in result or '<p><br></p>' in result
    assert 'Invented heading' not in result and 'Invented copy' not in result
    assert '<h2></h2>' not in result and '<p></p>' not in result
