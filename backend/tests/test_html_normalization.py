import pytest

from backend.html_normalization import (inline_body_reset, fit_relayout_flex_overflow,
                                        fit_bounded_single_grid_tracks, apply_planned_layout_fit,
                                        repair_rich_text_presentation, contain_fixed_width_tables,
                                        populate_explicit_side_by_side_columns)
from backend.validation import parse, validate_document
from backend.tests.test_validation import SOURCE


def test_body_reset_becomes_inline_and_existing_inline_keeps_precedence():
    html = SOURCE.replace('<body>', '<body style="color:blue!important">').replace('</head>', '<style>body{margin:0;color:red!important}</style></head>')
    result = inline_body_reset(html)
    assert not parse(result).find('style')
    assert parse(result).body['style'].startswith('margin:0;color:red!important;')
    assert parse(result).body['style'].endswith('color:blue!important')


def test_description_presentation_repair_adds_flex_parent_and_explicit_dark_text_color():
    html = '''<!doctype html><html><head></head><body><section style="background-color:#0f1c2e;padding:40px">
    <h2 style="color:#fff">Minimum Order Quantity:</h2>
    <div style="flex:1 1 50%;padding:16px">10 Units</div>
    <div style="flex:1 1 50%;padding:16px">Estimated Lead Time: 15–30 Working Days</div>
    <div style="flex:1 1 50%;padding:16px">Trade Terms: FOB / CIF / EXW</div>
    <div style="flex:1 1 50%;padding:16px">Contact: <a href="mailto:sales@example.com" style="color:#63b3ed">sales@example.com</a></div>
    </section></body></html>'''

    repaired = repair_rich_text_presentation(html)
    report = validate_document('', repaired, 'relayout')
    section = parse(repaired).section

    assert 'display:flex' in section['style']
    assert 'flex-wrap:wrap' in section['style']
    assert all('color:#ffffff' in item['style'] for item in section.find_all('div', recursive=False))
    assert not any('flex 子项没有对应的 flex/grid 容器' in error for error in report['errors'])
    assert not any('文字颜色与背景对比不足' in error for error in report['errors'])


def test_presentation_repair_composites_translucent_card_over_gradient_before_fixing_text():
    html = '''<html><head></head><body><section style="background:linear-gradient(135deg,#0f172a,#1e3a5f);padding:32px">
    <div style="background-color:rgba(255,255,255,0.06);padding:20px"><span style="color:#000000">10 Units</span></div>
    </section></body></html>'''

    repaired = repair_rich_text_presentation(html)
    text = parse(repaired).select_one('span')
    report = validate_document('', repaired, 'relayout')

    assert 'color:#ffffff' in text['style']
    assert not any('文字颜色与背景对比不足' in error for error in report['errors'])


def test_complex_or_dangerous_styles_are_not_silently_accepted():
    for css in ['p{color:red}', '@import "https://example.com/style.css";', 'body{background:url(https://example.com/a)}']:
        html = SOURCE.replace('</head>', '<style>' + css + '</style></head>')
        assert not validate_document(SOURCE, inline_body_reset(html), 'relayout')['valid']


def test_overflow_fit_only_enables_flex_shrink_and_border_box():
    html = SOURCE.replace('<article>', '<article id="product-detail" style="max-width:640px;padding:0 8px"><div style="display:flex;gap:20px"><div style="flex:0 0 340px">')
    html = html.replace('</h1>', '</h1></div><div style="flex:0 0 280px">').replace('</table>', '</table></div></div>')
    result = fit_relayout_flex_overflow(html)
    doc = parse(result)
    assert 'box-sizing:border-box' in doc.select_one('#product-detail')['style']
    assert 'flex:0 1 340px' in doc.select_one('div[style*="flex:0 1 340px"]')['style']
    assert 'flex:0 1 280px' in doc.select_one('div[style*="flex:0 1 280px"]')['style']
    assert 'min-width:0' in doc.select_one('div[style*="flex:0 1 340px"]')['style']
    assert doc.get_text(' ', strip=True) == parse(html).get_text(' ', strip=True)


def test_single_fixed_grid_track_is_bounded_without_changing_wide_layout():
    html = ('<html><head></head><body><main style="display:grid;grid-template-columns:728px;gap:22px">'
            '<section><h1>Industrial pump</h1><p>Reliable fluid transfer for commercial systems.</p>'
            '</section></main></body></html>')

    result = fit_bounded_single_grid_tracks(html)
    style = parse(result).main['style']

    assert 'grid-template-columns:minmax(0,min(100%,728px))' in style
    assert parse(result).get_text(' ', strip=True) == parse(html).get_text(' ', strip=True)


@pytest.mark.asyncio
async def test_single_fixed_grid_track_no_longer_overflows_mobile_viewport():
    from backend.layout_check import check_layout

    html = ('<html><head></head><body><main style="display:grid;grid-template-columns:728px;gap:22px">'
            '<section style="padding:22px"><h1>Industrial pump</h1>'
            '<p>Reliable fluid transfer for commercial systems.</p></section></main></body></html>')
    fitted = fit_bounded_single_grid_tracks(html)

    report = await check_layout(html, fitted, 390)

    assert not report['after']['overflow'], report['errors']


def test_fixed_width_table_is_contained_without_changing_table_contents_or_design():
    html = '''<html><body><section style="padding:24px"><table style="min-width:540px;border-collapse:collapse"><tr><th>Item</th><th>Value</th></tr><tr><td>Model</td><td>CP-750</td></tr></table></section></body></html>'''
    result = contain_fixed_width_tables(html)
    doc = parse(result)
    table = doc.select_one('table')
    wrapper = table.parent

    assert wrapper.name == 'div'
    assert 'overflow-x:auto' in wrapper['style']
    assert 'max-width:100%' in wrapper['style']
    assert table['style'] == 'min-width:540px;border-collapse:collapse'
    assert table.get_text(' ', strip=True) == 'Item Value Model CP-750'


def test_fixed_width_table_is_not_double_wrapped_when_parent_already_scrolls():
    html = '''<html><body><div style="max-width:100%;overflow-x:auto"><table style="min-width:540px"><tr><td>CP-750</td></tr></table></div></body></html>'''

    result = contain_fixed_width_tables(html)
    doc = parse(result)

    assert len(doc.find_all('div')) == 1


def test_planned_horizontal_hero_orders_and_fits_columns_to_real_container():
    html = '''<html><body><article id="product-detail" style="max-width:640px;padding:0 24px"><section id="hero" style="display:flex;flex-wrap:wrap;gap:24px"><div id="hero-text" style="flex:1 1 420px"><h1 id="product-title">Pump</h1><p>Reliable transfer</p></div><figure id="product-image" style="flex:1 1 220px"><img src="/pump.png" alt="Pump"></figure></section></article></body></html>'''
    result = apply_planned_layout_fit(html, {'hero_layout': 'right', 'layout_change_required': True}, 640)
    doc = parse(result)
    hero = doc.select_one('#hero')
    text = doc.select_one('#hero-text')
    image = doc.select_one('#product-image')
    assert [node.get('id') for node in hero.find_all(recursive=False)] == ['product-image', 'hero-text']
    assert 'flex-wrap:nowrap' in hero['style']
    assert 'flex:1.90909 1 0px' in text['style']
    assert 'min-width:0' in image['style']
    assert doc.get_text(' ', strip=True) == parse(html).get_text(' ', strip=True)


def test_planned_stacked_hero_preserves_image_ratio_when_model_caps_height():
    html = '''<html><body><article id="product-detail"><section id="hero"><h1 id="product-title">Pump</h1><figure id="product-image"><img src="/pump.png" alt="Pump" style="width:100%;height:auto;max-height:220px"></figure></section></article></body></html>'''
    before = {'anchors': [{'key': 'IMG:/pump.png:0', 'w': 568, 'h': 308}]}
    result = apply_planned_layout_fit(html, {'hero_layout': 'stacked', 'layout_change_required': True}, 640, before)
    style = parse(result).select_one('#product-image img')['style']
    assert 'max-height' not in style
    assert 'max-width:71.4%' in style
    assert parse(result).select_one('img')['src'] == '/pump.png'


def test_explicit_side_by_side_repair_populates_empty_column_without_changing_copy():
    source = '''<html><body><section><h2>Request a Quote</h2>
    <div style="display:flex;gap:24px">
      <div><p><span>Tell us about your project requirements.</span>
      <span>Please provide flow rate and total head.</span></p></div>
      <div><!-- Right Column: Procurement Checklist -->
        <a href="mailto:sales@example.com">Contact Sales</a>
      </div>
    </div></section></body></html>'''
    request = '将“Request a Quote”模块改为左侧说明、右侧采购要点的并列布局。'

    result = populate_explicit_side_by_side_columns(source, request)
    doc = parse(result)
    layout = next(node for node in doc.body.find_all(True)
                  if 'display:flex' in node.get('style', ''))
    columns = layout.find_all('div', recursive=False)
    assert len(columns) == 2
    assert 'Tell us about your project requirements.' in columns[0].get_text(' ', strip=True)
    assert 'Please provide flow rate and total head.' in columns[1].get_text(' ', strip=True)
    assert validate_document(source, result, 'relayout', allow_text_reordering=True)['valid']


def test_side_by_side_repair_does_not_rearrange_without_explicit_request():
    source = '<html><body><div style="display:flex"><div>A</div><div></div></div></body></html>'
    assert populate_explicit_side_by_side_columns(source, '优化整体页面') == source


def test_explicit_side_by_side_repair_creates_missing_peer_column():
    source = '''<html><body><section><h2>Request a Quote</h2>
    <div style="display:flex;flex-wrap:wrap;gap:24px">
      <div style="flex:1 1 400px;min-width:0"><p>
        <span>Tell us about your project requirements.</span>
        <span>When requesting a quote, please provide flow rate and total head.</span>
      </p></div>
    </div></section></body></html>'''
    request = '将“Request a Quote”模块改为左侧说明、右侧采购要点的并列布局。'
    result = populate_explicit_side_by_side_columns(source, request)
    doc = parse(result)
    layout = next(node for node in doc.body.find_all(True)
                  if 'display:flex' in node.get('style', ''))
    columns = layout.find_all(True, recursive=False)
    assert len(columns) == 2
    assert 'Tell us about your project requirements.' in columns[0].get_text(' ', strip=True)
    assert 'When requesting a quote' in columns[1].get_text(' ', strip=True)
    assert validate_document(source, result, 'relayout', allow_text_reordering=True)['valid']


def test_unrequested_faq_disclosures_are_restored_to_visible_static_content():
    from backend.html_normalization import preserve_requested_disclosures

    source = ('<html><body><section><h2>FAQ</h2><p>Question?</p><p>Answer remains visible.</p>'
              '</section></body></html>')
    candidate = ('<html><body><section><h2>FAQ</h2><details><summary>Question?</summary>'
                 '<p>Answer remains visible.</p></details></section></body></html>')

    result = preserve_requested_disclosures(source, candidate, '重新排版 FAQ 模块')
    doc = parse(result)
    assert not doc.find('details')
    assert 'Question?' in doc.body.get_text(' ', strip=True)
    assert 'Answer remains visible.' in doc.body.get_text(' ', strip=True)


def test_explicit_disclosure_request_keeps_native_details_interaction():
    from backend.html_normalization import preserve_requested_disclosures

    source = '<html><body><p>Question?</p><p>Answer.</p></body></html>'
    candidate = '<html><body><details><summary>Question?</summary><p>Answer.</p></details></body></html>'
    assert '<details>' in preserve_requested_disclosures(source, candidate, '让 FAQ 可折叠展开')


def test_existing_disclosure_is_preserved_when_new_static_faq_precedes_it():
    from backend.html_normalization import preserve_requested_disclosures

    source = '<html><body><details><summary>Existing?</summary><p>Existing answer.</p></details></body></html>'
    candidate = ('<html><body><details><summary>New question?</summary><p>New answer.</p></details>'
                 '<details><summary>Existing?</summary><p>Existing answer.</p></details></body></html>')
    result = preserve_requested_disclosures(source, candidate, '重新排版 FAQ')
    doc = parse(result)
    assert len(doc.find_all('details')) == 1
    assert doc.find('details').summary.get_text(strip=True) == 'Existing?'
    assert 'New answer.' in doc.body.get_text(' ', strip=True)
