import pytest

from backend.validation import (validate_document, validate_scope, validate_description,
                                explicitly_preserves_layout, relayout_requires_layout_change,
                                task_requires_layout_change, validate_image_deletions)


SOURCE = '<!DOCTYPE html><html><head><meta charset="utf-8"></head><body><article><h1 id="title" style="color:black">Industrial Pump</h1><p>Reliable &amp; efficient.</p><img src="/pump.svg" alt="Pump"><a href="https://example.com/spec">Specification</a><table><tbody><tr><td>Power</td><td>750 W</td></tr></tbody></table></article></body></html>'


def check(candidate, task="modify", selector="#title", text_edits=None):
    return validate_document(SOURCE, candidate, task, selector, text_edits or [])


def test_title_color_change_preserves_other_nodes():
    assert check(SOURCE.replace("color:black", "color:blue"))["valid"]


def test_explicit_image_deletion_removes_only_the_authorized_image():
    source = '<html><head></head><body><section><h2>Overview</h2><img id="hero" src="/a.png" alt="A"><img id="detail" src="/b.png" alt="B"></section></body></html>'
    candidate = '<html><head></head><body><section><h2>Overview</h2><img id="detail" src="/b.png" alt="B"></section></body></html>'
    deletions = [{'selector': '#hero'}]
    validate_image_deletions(source, deletions)
    report = validate_document(source, candidate, 'modify', '#hero', image_deletions=deletions)
    assert report['valid'], report['errors']


def test_image_only_insertion_is_scoped_by_its_anchor_without_a_content_selector():
    from backend.validation import apply_image_operations, parse

    source = ('<html><head></head><body><section><h2>Overview</h2>'
              '<p id="after">Pump description.</p><h2>Applications</h2>'
              '<p>Water systems.</p></section></body></html>')
    insertions = [{'src': '/uploads/' + 'a' * 32 + '.png', 'alt': ''}]
    candidate = str(apply_image_operations(
        parse(source), '#after', insertions=insertions,
        requirements='Insert the uploaded image after the overview paragraph.',
    ))

    report = validate_document(
        source, candidate, 'modify', '', image_insertions=insertions,
        image_target_selector='#after',
    )

    assert report['valid'], report['errors']


def test_image_deletion_rejects_non_image_or_ambiguous_targets():
    source = '<html><head></head><body><img class="x" src="/a.png"><img class="x" src="/b.png"></body></html>'
    with pytest.raises(ValueError):
        validate_image_deletions(source, [{'selector': 'p'}])
    with pytest.raises(ValueError):
        validate_image_deletions(source, [{'selector': '.x'}])


def test_native_details_disclosure_is_allowed_and_preserves_all_faq_copy():
    source = ('<html><head></head><body><section><h2>Frequently Asked Questions</h2>'
              '<p>Question one?</p><p>Answer one.</p><p>Question two?</p><p>Answer two.</p>'
              '</section></body></html>')
    candidate = ('<html><head></head><body><section><h2>Frequently Asked Questions</h2>'
                 '<details><summary>Question one?</summary><p>Answer one.</p></details>'
                 '<details><summary>Question two?</summary><p>Answer two.</p></details>'
                 '</section></body></html>')
    report = validate_document(source, candidate, 'relayout', allow_text_reordering=True)
    assert report['valid'], report['errors']


def test_native_disclosure_does_not_allow_script_or_event_handlers():
    source = '<html><head></head><body><section><h2>FAQ</h2><p>Question?</p><p>Answer.</p></section></body></html>'
    candidate = ('<html><head></head><body><section><h2>FAQ</h2>'
                 '<details onclick="run()"><summary>Question?</summary><p>Answer.</p></details>'
                 '<script>run()</script></section></body></html>')
    report = validate_document(source, candidate, 'relayout', allow_text_reordering=True)
    assert not report['valid']
    assert any('不允许的 HTML 元素：script' in error for error in report['errors'])
    assert any('不允许的属性：onclick' in error for error in report['errors'])


@pytest.mark.parametrize(("selector", "changes"), [
    ("h1", {"color": "#123456"}),
    ("thead th", {"background-color": "#003366", "color": "#ffffff"}),
])
def test_scoped_style_change_ignores_charset_case_normalization(selector, changes):
    from backend.local_edit import apply_style_rules

    source = ('<!DOCTYPE html><html><head><meta charset="UTF-8"></head><body>'
              '<main><h1>Industrial Pump</h1><table><thead><tr><th>Parameter</th>'
              '</tr></thead><tbody><tr><td>Flow</td></tr></tbody></table></main></body></html>')
    result = apply_style_rules(source, [{'selector': selector, 'style_changes': changes}])
    assert f'charset="utf-8"' in result
    report = validate_document(source, result, 'modify', selector, [], changes)
    assert report['valid'], report['errors']


def test_local_change_rejects_other_paragraph_change():
    result = check(SOURCE.replace("color:black", "color:blue").replace("Reliable", "Amazing"))
    assert not result["valid"]
    assert any("目标范围外" in error for error in result["errors"])


@pytest.mark.parametrize("change", [
    lambda s: s.replace("</body>", '<script>alert(1)</script></body>'),
    lambda s: s.replace('<img ', '<img onerror="alert(1)" '),
    lambda s: s.replace("https://example.com/spec", "javascript:alert(1)"),
    lambda s: s.replace("</head>", '<style>h1{color:red}</style></head>'),
    lambda s: s.replace("color:black", "background:url(https://evil.test/a)"),
    lambda s: s.replace("<article>", '<article><iframe src="https://evil.test"></iframe>'),
])
def test_unsafe_output_rejected(change):
    assert not check(change(SOURCE), "relayout", "")["valid"]


@pytest.mark.parametrize("old,new", [("750 W", "900 W"), ('src="/pump.svg"', 'src="/other.svg"'), ("Reliable", "Dependable"), ("https://example.com/spec", "https://example.com/other")])
def test_relayout_keeps_content(old, new):
    assert not check(SOURCE.replace(old, new), "relayout", "")["valid"]


def test_relayout_can_reorder_content_and_wrap_layout():
    candidate = SOURCE.replace("<article>", '<article style="padding:24px"><section>').replace("</article>", "</section></article>")
    assert check(candidate, "relayout", "")["valid"]


def test_relayout_can_move_independent_display_block_text():
    source = '<!doctype html><html><head></head><body><h1>Order</h1><div><span style="display:block">10 Units</span><span style="display:block">Contact:</span></div></body></html>'
    candidate = '<!doctype html><html><head></head><body><h1>Order</h1><div><span style="display:block">Contact:</span><span style="display:block">10 Units</span></div></body></html>'

    report = validate_document(source, candidate, 'relayout')

    assert report['valid'], report['errors']


def test_relayout_can_reorder_flex_items_without_merging_their_text():
    source = '<!doctype html><html><head></head><body><h1>Order</h1><div style="display:flex"><span>10 Units</span><span>Contact:</span></div></body></html>'
    candidate = '<!doctype html><html><head></head><body><h1>Order</h1><div style="display:flex"><span>Contact:</span><span>10 Units</span></div></body></html>'

    report = validate_document(source, candidate, 'relayout')

    assert report['valid'], report['errors']


def test_relayout_rejects_dark_panel_with_unreadable_inherited_text_and_broken_flex_items():
    candidate = '''<!doctype html><html><head></head><body><div style="max-width:960px"><section style="background-color:#1a2e35;padding:32px"><div style="flex:1 1 150px">Minimum Order Quantity: 10 Units</div><div style="flex:1 1 150px">Contact: <a href="mailto:sales@example.com" style="color:#fff">sales@example.com</a></div></section></div></body></html>'''

    report = validate_document('', candidate, 'relayout')

    assert not report['valid']
    assert any('文字颜色与背景对比不足' in error for error in report['errors'])
    assert any('flex 子项没有对应的 flex/grid 容器' in error for error in report['errors'])


def test_relayout_accepts_explicit_contrast_and_flex_parent():
    candidate = '''<!doctype html><html><head></head><body><div style="max-width:960px"><section style="background-color:#1a2e35;padding:32px;display:flex;flex-wrap:wrap"><div style="flex:1 1 150px;color:#fff">Minimum Order Quantity: 10 Units</div><div style="flex:1 1 150px;color:#dbe7f1">Contact: <a href="mailto:sales@example.com" style="color:#fff">sales@example.com</a></div></section></div></body></html>'''

    report = validate_document('', candidate, 'relayout')

    assert not any('文字颜色与背景对比不足' in error for error in report['errors'])
    assert not any('flex 子项没有对应的 flex/grid 容器' in error for error in report['errors'])


def test_relayout_allows_unchanged_plain_table_cells_without_inline_foreground():
    source = '<!doctype html><html><head></head><body><table><tr><th>Parameter</th><td>Value</td></tr></table></body></html>'
    candidate = source.replace('<table>', '<table style="border-collapse:collapse">')

    report = validate_document(source, candidate, 'relayout')

    assert report['valid'], report['errors']


def test_relayout_requires_explicit_foreground_when_new_cell_background_is_added():
    source = '<!doctype html><html><head></head><body><table><tr><th>Parameter</th><td>Value</td></tr></table></body></html>'
    candidate = source.replace('<th>', '<th style="background-color:#123b5d">')

    report = validate_document(source, candidate, 'relayout')

    assert not report['valid']
    assert any('表格文字颜色依赖单元格外的默认样式' in error for error in report['errors'])


def test_relayout_accepts_readable_table_cells_with_inherited_solid_background():
    source = '<!doctype html><html><head></head><body><table><tr><th>Parameter</th><td>Value</td></tr></table></body></html>'
    candidate = ('<!doctype html><html><head></head><body><table style="background-color:#1f2937;color:#ffffff">'
                 '<tr><th style="color:#ffffff">Parameter</th><td style="color:#ffffff">Value</td></tr>'
                 '</table></body></html>')

    report = validate_document(source, candidate, 'relayout')

    assert report['valid'], report['errors']


def test_relayout_reports_repeated_white_cards_as_diagnostic_not_failure():
    source = '<!doctype html><html><head></head><body><section><ul><li>Feature</li><li>Feature</li><li>Feature</li></ul></section></body></html>'
    candidate = source.replace('<li>', '<li style="background-color:#fff;padding:36px 30px;border-top:3px solid #8b7355">')

    report = validate_document(source, candidate, 'relayout')

    assert report['valid']
    assert any('重复卡片与所在区域没有明显的底色或边界区分' in warning for warning in report['warnings'])


def test_explicit_text_edit_only_in_target():
    candidate = SOURCE.replace("Industrial Pump", "Premium Pump")
    assert check(candidate, text_edits=[{"old": "Industrial Pump", "new": "Premium Pump"}])["valid"]
    assert not check(candidate)["valid"]


def test_relayout_accepts_confirmed_deterministic_text_change_and_rejects_extra_copy():
    from backend.validation import validate_document

    source = ('<html><body><section id="features"><h3>01 Durable construction</h3>'
              '<p>Corrosion-resistant components.</p></section><p>Keep this section.</p></body></html>')
    confirmed_edit = [{'old': '01 ', 'new': ''}]
    candidate = ('<html><body><section id="features" style="display:grid">'
                 '<h3>Durable construction</h3><p>Corrosion-resistant components.</p>'
                 '</section><p>Keep this section.</p></body></html>')

    allowed = validate_document(
        source, candidate, 'relayout', '#features', confirmed_edit,
        allow_text_reordering=True,
    )
    unauthorized_addition = validate_document(
        source, candidate.replace('</section>', '<p>Industry-leading performance.</p></section>'),
        'relayout', '#features', confirmed_edit, allow_text_reordering=True,
    )

    assert allowed['valid'], allowed['errors']
    assert not unauthorized_addition['valid']
    assert any('未经授权' in error for error in unauthorized_addition['errors'])


def test_full_document_required():
    assert not check('<h1 style="color:blue">Industrial Pump</h1>')["valid"]


def test_scope_must_exist_and_not_be_document():
    for selector in ["", "body", "html", "*", "#missing", "article"]:
        with pytest.raises(ValueError):
            validate_scope(SOURCE, "modify", selector)


def test_relayout_cannot_rewrite_word_order():
    candidate = SOURCE.replace('Reliable &amp; efficient.', 'efficient &amp; Reliable.')
    assert not check(candidate, 'relayout', '')['valid']


@pytest.mark.parametrize("user_request, expected", [
    ("重新排版", True),
    ("换一个B2B设计感的排版", True),
    ("改变图文布局和模块顺序", True),
    ("只换配色和字体", False),
    ("整体更有设计感", False),
    ("重新排版，但保持当前布局不变，只调整配色", False),
    ("保留当前构图，整页优化字体、配色和视觉重点", False),
    ("将模块改为左侧说明、右侧采购要点的并列布局", True),
])
def test_layout_conformance_is_required_only_for_explicit_layout_change(user_request, expected):
    assert relayout_requires_layout_change(user_request) is expected


def test_agent_layout_semantics_override_legacy_requirement_matching():
    assert task_requires_layout_change({
        'task_type': 'relayout', 'requirements': '整体更有设计感', 'layout_change_required': False,
    }) is False
    assert task_requires_layout_change({
        'task_type': 'relayout', 'requirements': '只优化视觉风格', 'layout_change_required': True,
    }) is True
    assert task_requires_layout_change({
        'task_type': 'relayout', 'requirements': '整体更有设计感',
    }) is True
    assert task_requires_layout_change({
        'task_type': 'relayout', 'requirements': '保留现有构图，只优化字体和配色',
    }) is False
    assert task_requires_layout_change({
        'task_type': 'relayout', 'requirements': '只改配色和字体',
    }) is False
    assert task_requires_layout_change({
        'task_type': 'relayout',
        'requirements': '重新排版为技术型录，突出参数扫读；保留原文、图片、链接和表格数据。',
    }) is True


@pytest.mark.parametrize('user_text, expected', [
    ('保留现有构图，只优化字体和配色。', True),
    ('重新排版为技术型录，保留原文、图片、链接和表格数据。', False),
    ('只调整视觉风格，不改布局。', True),
    ('重新排版整页，只将配色改为暖色。', False),
])
def test_layout_preservation_detection_does_not_confuse_content_protection(user_text, expected):
    assert explicitly_preserves_layout(user_text) is expected


def test_relayout_may_reorder_exact_text_blocks_only_when_layout_change_was_requested():
    source = '<html><body><section><p>First sentence. Second sentence.</p></section></body></html>'
    candidate = ('<html><body><section style="display:flex">'
                 '<div><p>Second sentence.</p></div>'
                 '<div><p>First sentence.</p></div>'
                 '</section></body></html>')

    strict = validate_document(source, candidate, 'relayout')
    assert not strict['valid']
    assert validate_document(source, candidate, 'relayout', allow_text_reordering=True)['valid']

    rewritten = candidate.replace('Second sentence.', 'Second rewritten sentence.')
    assert not validate_document(source, rewritten, 'relayout', allow_text_reordering=True)['valid']


def test_combined_copy_and_layout_may_style_only_the_authorized_target():
    source = ('<html><head></head><body><div><h2>Request a Quote</h2>'
              '<p id="quote" style="color:#536171">Tell us about your project requirements.</p>'
              '<p>Unrelated copy.</p></div></body></html>')
    candidate = ('<html><head></head><body><div><h2>Request a Quote</h2>'
                 '<p id="quote" style="color:#536171;display:flex;gap:24px;flex-wrap:wrap">'
                 '<span style="flex:1;min-width:0">Tell us about your project requirements. Please provide the required flow rate and total head.</span>'
                 '<span style="flex:1;min-width:220px;background:#ffffff;color:#333333">Required flow rate; total head.</span>'
                 '</p><p>Unrelated copy.</p></div></body></html>')
    assert validate_description(source, candidate, '#quote', preserve_target_copy=True, allow_target_layout=True)['valid']
    strict = validate_description(source, candidate, '#quote', preserve_target_copy=True)
    assert not strict['valid']
    changed_outside = candidate.replace('Unrelated copy.', 'Changed elsewhere.')
    assert not validate_description(source, changed_outside, '#quote', preserve_target_copy=True,
                                    allow_target_layout=True)['valid']


def test_whole_page_rewrite_does_not_reject_replacing_old_target_copy():
    source = '<html><head></head><body><section><h1>Vehicle Fitment</h1><p>Automotive parts content.</p></section></body></html>'
    candidate = '<html><head></head><body><main><h1>Solar panel overview</h1><p>Photovoltaic product content.</p></main></body></html>'

    report = validate_description(
        source, candidate, 'body', preserve_target_copy=True, whole_page=True,
    )

    assert report['valid'], report['errors']


def test_whole_page_relayout_can_change_body_style_but_preserves_body_identity_attributes():
    source = '<html><head></head><body id="product-page"><article><h1>Old product</h1><p>Old copy.</p></article></body></html>'
    candidate = ('<html><head></head><body id="product-page" style="margin:0;background:#102030;color:#fff">'
                 '<main><h1>New product</h1><p>New copy.</p></main></body></html>')

    report = validate_description(source, candidate, 'body', whole_page=True, allow_target_layout=True)

    assert report['valid'], report['errors']
    changed_identity = candidate.replace('id="product-page"', 'id="changed-page"')
    rejected = validate_description(source, changed_identity, 'body', whole_page=True, allow_target_layout=True)
    assert not rejected['valid']
    assert any('正文根节点属性' in error for error in rejected['errors'])


def test_unchanged_output_is_not_success():
    assert not check(SOURCE)['valid']


def test_relayout_rejects_empty_visible_text_blocks():
    source = '<html><head></head><body><p>Original procurement details.</p></body></html>'
    candidate = ('<html><head></head><body><p>Original procurement details.</p>'
                 '<ul><li></li><li><span></span></li></ul><p><br></p></body></html>')

    report = validate_document(source, candidate, 'relayout')

    assert not report['valid']
    assert any('空的标题、段落或列表项' in error for error in report['errors'])


def test_relayout_normalization_removes_only_new_empty_semantic_blocks():
    from backend.html_normalization import remove_generated_empty_blocks

    source = '<html><body><p><br></p><p>Source copy.</p></body></html>'
    candidate = ('<html><body><p><br></p><p style="color:#174ea6">Source copy.</p>'
                 '<h3></h3><p></p><li></li></body></html>')

    normalized = remove_generated_empty_blocks(source, candidate)
    report = validate_document(source, normalized, 'relayout')

    assert '<h3' not in normalized
    assert normalized.count('<p') == 2
    assert '<p><br/></p>' in normalized or '<p><br></p>' in normalized
    assert report['valid']


def test_explicit_text_edit_can_span_inline_formatting():
    source = SOURCE.replace('Industrial Pump', 'Industrial <strong>Pump</strong>')
    candidate = source.replace('Industrial <strong>', 'Premium <strong>')
    assert validate_document(source, candidate, 'modify', '#title', [{'old': 'Industrial Pump', 'new': 'Premium Pump'}])['valid']


def test_link_destination_stays_associated_with_its_label():
    source = SOURCE.replace('</article>', '<a href="https://example.com/manual">Manual</a></article>')
    candidate = source.replace('https://example.com/spec', 'TEMP').replace('https://example.com/manual', 'https://example.com/spec').replace('TEMP', 'https://example.com/manual')
    assert not validate_document(source, candidate, 'relayout')['valid']


def test_inline_whitespace_outside_target_is_preserved():
    source = SOURCE.replace('Reliable &amp; efficient.', 'Reliable <strong>pump</strong>')
    candidate = source.replace('color:black', 'color:blue').replace('Reliable <strong>', 'Reliable<strong>')
    assert not validate_document(source, candidate, 'modify', '#title')['valid']


def test_table_style_change_cannot_swap_parameter_values():
    source = SOURCE.replace('<table>', '<table id="specs">').replace('</tbody>', '<tr><td>Voltage</td><td>220 V</td></tr></tbody>')
    candidate = source.replace('750 W', 'TEMP').replace('220 V', '750 W').replace('TEMP', '220 V')
    assert not validate_document(source, candidate, 'modify', '#specs')['valid']


def test_authorized_chinese_substring_replacement():
    source = SOURCE.replace('Industrial Pump', '工业泵适用于连续输送')
    candidate = source.replace('工业泵', '高压泵')
    assert validate_document(source, candidate, 'modify', '#title', [{'old': '工业泵', 'new': '高压泵'}])['valid']


def test_authorized_edit_applies_only_once_inside_selected_scope():
    source = SOURCE.replace('Industrial Pump', '工业泵适用于连续输送').replace('Reliable &amp; efficient.', '工业泵适用于连续输送')
    candidate = source.replace('工业泵', '高压泵', 1)
    assert validate_document(source, candidate, 'modify', '#title', [{'old': '工业泵', 'new': '高压泵'}])['valid']
    assert not validate_document(source, source.replace('工业泵', '高压泵'), 'modify', '#title', [{'old': '工业泵', 'new': '高压泵'}])['valid']


def test_document_font_change_is_modify_and_preserves_layout():
    source = SOURCE.replace('<body>', '<body style="font-family:Arial">')
    candidate = source.replace('font-family:Arial', 'font-family:Microsoft YaHei')
    styles = {'font-family': 'Microsoft YaHei'}
    assert validate_scope(source, 'modify', 'body', styles)
    assert validate_document(source, candidate, 'modify', 'body', [], styles)['valid']


def test_safe_existing_css_properties_are_not_limited_to_the_quick_style_list():
    from backend.validation import validate_style_changes
    validate_style_changes({'border': '1px solid #123b5d'})
    validate_style_changes({'object-fit': 'contain'})
    validate_style_changes({'margin-top': '12px'})
    with pytest.raises(ValueError):
        validate_style_changes({'background-image': 'url(https://example.com/x.png)'})


def test_nested_targets_with_same_alignment_are_valid():
    from backend.validation import validate_style_rules
    from backend.local_edit import apply_style_rules
    source = '<html><head></head><body><article><h1>Title</h1><p>Body</p></article></body></html>'
    rules = [
        {'selector': 'article', 'style_changes': {'text-align': 'left'}},
        {'selector': 'h1, p', 'style_changes': {'text-align': 'left'}},
    ]
    assert validate_style_rules(source, rules) == rules
    candidate = apply_style_rules(source, rules)
    report = validate_document(source, candidate, 'modify', style_rules=rules)
    assert report['valid'], report['errors']


def test_nested_targets_with_conflicting_same_property_use_later_rule():
    from backend.validation import validate_style_rules
    from backend.local_edit import apply_style_rules
    from backend.validation import parse
    source = '<html><head></head><body><article><h1>Title</h1><p>Body</p></article></body></html>'
    rules = [
        {'selector': 'article', 'style_changes': {'text-align': 'left'}},
        {'selector': 'h1', 'style_changes': {'text-align': 'right'}},
    ]
    assert validate_style_rules(source, rules) == rules
    candidate = apply_style_rules(source, rules)
    assert parse(candidate).article['style'].endswith('text-align:left;')
    assert parse(candidate).h1['style'].endswith('text-align:right;')
    assert 'style' not in parse(candidate).p.attrs


@pytest.mark.parametrize('extra', [
    lambda s: s.replace('color:black', 'color:red'),
    lambda s: s.replace('<article>', '<article style="padding:20px">'),
    lambda s: s.replace('Reliable', 'Different'),
    lambda s: s.replace('<article>', '<article><div>').replace('</article>', '</div></article>'),
])
def test_global_style_does_not_authorize_other_changes(extra):
    candidate = SOURCE.replace('<body>', '<body style="font-family:Microsoft YaHei">')
    assert not validate_document(SOURCE, extra(candidate), 'modify', 'body', [], {'font-family': 'Microsoft YaHei'})['valid']


def test_global_style_checks_existing_descendant_overrides():
    source = SOURCE.replace('color:black', 'color:black;font-family:Arial')
    incomplete = source.replace('<body>', '<body style="font-family:Microsoft YaHei">')
    styles = {'font-family': 'Microsoft YaHei'}
    assert not validate_document(source, incomplete, 'modify', 'body', [], styles)['valid']
    assert validate_document(source, incomplete.replace('font-family:Arial', 'font-family:Microsoft YaHei'), 'modify', 'body', [], styles)['valid']


def test_global_scope_requires_one_style_and_no_text_edits():
    with pytest.raises(ValueError):
        validate_scope(SOURCE, 'modify', 'body', {'font-family':'Arial', 'color':'blue'})
    candidate = SOURCE.replace('<body>', '<body style="color:blue">').replace('Industrial Pump', 'New Pump')
    assert not validate_document(SOURCE, candidate, 'modify', 'body', [{'old':'Industrial Pump','new':'New Pump'}], {'color':'blue'})['valid']


def test_authorized_chinese_edit_across_inline_nodes_keeps_rendered_text():
    source = SOURCE.replace('Industrial Pump', '<strong>工业</strong>泵适用于连续输送')
    candidate = source.replace('<strong>工业</strong>泵', '<strong>高压</strong>泵')
    assert validate_document(source, candidate, 'modify', '#title', [{'old':'工业泵', 'new':'高压泵'}])['valid']


def test_style_change_respects_important_precedence():
    source = SOURCE.replace('color:black', 'color:red!important')
    wrong = source.replace('color:red!important', 'color:red!important;color:blue')
    assert not validate_document(source, wrong, 'modify', '#title', [], {'color':'blue'})['valid']
    correct = source.replace('color:red!important', 'color:blue!important')
    assert validate_document(source, correct, 'modify', '#title', [], {'color':'blue'})['valid']


@pytest.mark.parametrize('property,value', [('font-family','Microsoft YaHei'), ('font-size','20px'), ('font-weight','700'), ('line-height','2')])
def test_global_font_change_accounts_for_shorthand_and_order(property, value):
    source = SOURCE.replace('color:black', 'color:black;font:16px Arial')
    changes = {property:value}
    root_only = source.replace('<body>', f'<body style="{property}:{value}">')
    assert not validate_document(source, root_only, 'modify', 'body', [], changes)['valid']
    wrong_order = root_only.replace('font:16px Arial', f'{property}:{value};font:16px Arial')
    assert not validate_document(source, wrong_order, 'modify', 'body', [], changes)['valid']
    correct = root_only.replace('font:16px Arial', f'font:16px Arial;{property}:{value}')
    assert validate_document(source, correct, 'modify', 'body', [], changes)['valid']


def test_style_change_cannot_reorder_other_duplicate_declarations():
    source = SOURCE.replace('color:black', 'font-size:20px;font-size:30px;color:black')
    candidate = source.replace('font-size:20px;font-size:30px;color:black', 'font-size:30px;font-size:20px;color:blue')
    assert not validate_document(source, candidate, 'modify', '#title', [], {'color':'blue'})['valid']


def test_authorized_image_replacement_changes_only_the_target_image():
    replacement = {'selector': 'img[alt="Pump"]', 'src': 'https://cdn.example.com/new-pump.webp'}
    from backend.validation import apply_image_operations, parse, validate_image_replacements
    candidate_doc = apply_image_operations(parse(SOURCE), replacements=[replacement])
    candidate = str(candidate_doc)
    assert candidate_doc.select_one('img[alt="Pump"]')['style'] == 'max-width:100%;height:auto;'
    validate_image_replacements(SOURCE, [replacement])
    report = validate_document(SOURCE, candidate, 'modify', 'img[alt="Pump"]', image_replacements=[replacement])
    assert report['valid'], report['errors']
    assert not validate_document(SOURCE, candidate.replace('Reliable', 'Changed'), 'modify', 'img[alt="Pump"]', image_replacements=[replacement])['valid']


def test_authorized_link_update_changes_only_the_selected_href():
    from backend.validation import apply_link_updates, parse, validate_link_updates

    source = ('<html><body><a id="spec" href="/old-spec.pdf">Download specification</a>'
              '<a id="contact" href="/contact">Contact us</a></body></html>')
    updates = [{'selector': '#spec', 'href': 'https://example.com/spec.pdf'}]
    validate_link_updates(source, updates)
    candidate = str(apply_link_updates(parse(source), updates))

    report = validate_document(source, candidate, 'modify', link_updates=updates)
    assert report['valid'], report['errors']
    result = parse(candidate)
    assert result.select_one('#spec').get_text(strip=True) == 'Download specification'
    assert result.select_one('#spec')['href'] == 'https://example.com/spec.pdf'
    assert result.select_one('#contact')['href'] == '/contact'
    assert not validate_document(
        source, candidate.replace('Download specification', 'Get the PDF'),
        'modify', link_updates=updates,
    )['valid']


def test_image_replacement_adds_responsive_defaults_only_to_the_selected_image():
    from backend.validation import apply_image_operations, parse

    source = ('<html><body><img id="product" src="/old.png">'
              '<img id="scene" src="/scene.png" style="width:320px;height:180px"></body></html>')
    replacements = [{'selector': '#product', 'src': '/uploads/' + 'a' * 32 + '.png', 'alt': None}]
    candidate = str(apply_image_operations(parse(source), replacements=replacements))

    report = validate_document(source, candidate, 'modify', image_replacements=replacements)
    assert report['valid'], report['errors']
    doc = parse(candidate)
    assert 'max-width:100%' in doc.select_one('#product')['style']
    assert 'height:auto' in doc.select_one('#product')['style']
    assert doc.select_one('#scene')['style'] == 'width:320px;height:180px'


@pytest.mark.parametrize('href', ['javascript:alert(1)', 'data:text/html,bad', 'https://user:pass@example.com/secret'])
def test_link_update_rejects_unsafe_or_credential_bearing_urls(href):
    from backend.validation import validate_link_updates

    source = '<html><body><a id="spec" href="/old">Download</a></body></html>'
    with pytest.raises(ValueError):
        validate_link_updates(source, [{'selector': '#spec', 'href': href}])


@pytest.mark.parametrize('replacement', [
    {'selector': '#title', 'src': 'https://cdn.example.com/pump.webp'},
    {'selector': 'img', 'src': 'javascript:alert(1)'},
    {'selector': 'img', 'src': 'https://user:pass@cdn.example.com/pump.webp'},
])
def test_image_replacement_rejects_non_image_or_unsafe_source(replacement):
    from backend.validation import validate_image_replacements
    with pytest.raises(ValueError):
        validate_image_replacements(SOURCE, [replacement])


def test_expansion_copy_guard_only_preserves_text_when_user_explicitly_requires_it():
    from backend.validation import should_preserve_target_copy

    assert not should_preserve_target_copy('拓写第一段，补充采购场景')
    assert should_preserve_target_copy('保留原句不变，并在后面补充采购场景')
    assert not should_preserve_target_copy('把第一段改得更朴实、B2B一些，再拓写吸引海外采购')
    assert not should_preserve_target_copy('润色并扩写产品介绍')
    assert not should_preserve_target_copy('在该段原有核心信息基础上扩写，保持英文语种和表达风格')
    assert not should_preserve_target_copy('重写产品介绍，但保留原文中的事实信息')


def test_local_expansion_may_rewrite_target_copy_while_protecting_other_content():
    from backend.validation import should_preserve_target_copy, validate_description

    source = '<html><body><p id="intro">Original short introduction.</p><p id="other">Keep me.</p></body></html>'
    candidate = '<html><body><p id="intro">A clearer expanded introduction for buyers.</p><p id="other">Keep me.</p></body></html>'
    requirements = '扩写介绍段落，让采购方更容易理解产品价值。'

    report = validate_description(
        source, candidate, '#intro',
        preserve_target_copy=should_preserve_target_copy(requirements),
    )

    assert report['valid'], report['errors']


def test_relayout_allows_only_the_explicitly_authorized_uploaded_image():
    source = '<html><head></head><body><h1>Product</h1><p>Original copy.</p></body></html>'
    image_url = '/uploads/' + 'a' * 32 + '.png'
    candidate = source.replace('</body>', f'<img src="{image_url}" alt=""> </body>')

    allowed = validate_document(
        source, candidate, 'relayout', allow_text_reordering=True,
        image_insertions=[{'src': image_url, 'alt': ''}],
    )
    rejected_without_authorization = validate_document(
        source, candidate, 'relayout', allow_text_reordering=True,
    )
    duplicate = candidate.replace('</body>', f'<img src="{image_url}" alt=""></body>')
    rejected_duplicate = validate_document(
        source, duplicate, 'relayout', allow_text_reordering=True,
        image_insertions=[{'src': image_url, 'alt': ''}],
    )

    assert allowed['valid'], allowed['errors']
    assert not rejected_without_authorization['valid']
    assert not rejected_duplicate['valid']


def test_programmatic_image_insertion_uses_the_requested_heading_section_end():
    from backend.validation import apply_image_insertions, parse

    source = ('<html><body><div><h2>Product Overview</h2><p>First paragraph.</p>'
              '<p>Second paragraph.</p><h2>Key Features</h2><p>Feature copy.</p></div></body></html>')
    image_url = '/uploads/' + 'd' * 32 + '.png'
    doc = apply_image_insertions(
        parse(source), 'h2:first-of-type', [{'src': image_url, 'alt': ''}],
        '将图片放在 Product Overview 标题下两段正文之后、Key Features 标题之前。',
    )
    overview, following = doc.select('h2')
    inserted = overview.find_next('img')
    assert inserted['src'] == image_url
    assert inserted.find_previous_sibling('p').get_text() == 'Second paragraph.'
    assert inserted.find_next_sibling('h2') is following
    assert inserted.get('style') and 'max-width:100%' in inserted['style']


def test_programmatic_image_insertion_under_module_body_stays_before_next_module():
    from backend.validation import apply_image_insertions, parse

    source = ('<html><body><div><h2>Module One</h2><p>Module body.</p>'
              '<h2>Module Two</h2><p>Next body.</p></div></body></html>')
    url = '/uploads/' + 'b' * 32 + '.png'
    doc = apply_image_insertions(
        parse(source), 'h2:first-of-type', [{'src': url, 'alt': ''}],
        '把图片插进第一个模块正文下面。',
    )
    image = doc.select_one('img')
    assert image.find_previous_sibling('p').get_text() == 'Module body.'
    assert image.find_next_sibling('h2').get_text() == 'Module Two'


def test_blank_table_template_supports_existing_column_counts_and_preserves_grid_shape():
    source = ('<html><body><section><h1>Old page</h1><p>Old page copy.</p>'
              '<table id="spec"><thead><tr><th>Parameter</th><th>Value</th><th>Unit</th></tr></thead>'
              '<tbody><tr><td>Flow</td><td>10</td><td>m³/h</td></tr>'
              '<tr><td>Power</td><td>20</td><td>kW</td></tr></tbody></table></section></body></html>')
    candidate = ('<html><body><section><h1>Old page</h1><p>Old page copy.</p>'
                 '<table id="spec"><thead><tr><th>Parameter</th><th>Value</th><th>Unit</th></tr></thead>'
                 '<tbody><tr><td></td><td></td><td></td></tr>'
                 '<tr><td></td><td></td><td></td></tr></tbody></table></section></body></html>')

    report = validate_description(
        source, candidate, '#spec', allow_blank_table_template=True,
    )
    assert report['valid'], report['errors']

    missing_row = candidate.replace(
        '<tr><td></td><td></td><td></td></tr><tr><td></td><td></td><td></td></tr>',
        '<tr><td></td><td></td><td></td></tr>',
    )
    report = validate_description(
        source, missing_row, '#spec', allow_blank_table_template=True,
    )
    assert not report['valid']
