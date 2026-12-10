import re
import base64
import pytest
from backend.layout_check import check_layout
from backend.html_normalization import contain_fixed_width_tables, fit_relayout_flex_overflow

SOURCE = '<!doctype html><html><head></head><body><h1>Industrial Centrifugal Pump</h1><img id="product-image" src="/product-pump.svg" alt="Pump" style="width:100%;height:auto"><section id="features"><h2>Features</h2><ul><li>Durable construction</li><li>Quiet operation</li></ul></section><section><h2>Specifications</h2><table style="width:100%"><tr><td>Power</td><td>750 W</td></tr></table></section></body></html>'

@pytest.mark.asyncio
@pytest.mark.parametrize('style', ['background:white;color:#222;font-family:Arial', 'background:#faf3e8;color:#532b19;font-family:Georgia', 'background:#14202b;color:white;font-family:monospace'])
async def test_multiple_visual_languages_are_allowed_without_changing_every_region(style):
    candidate = SOURCE.replace('<body>', '<body style="'+style+'">')
    features = re.search(r'<section id="features">.*?</section>', candidate).group(0)
    specs = re.search(r'<section><h2>Specifications</h2>.*?</section>', candidate).group(0)
    candidate = candidate.replace(features + specs, specs + features)
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid'], result['errors']
    assert result['meaningfulCompositionChange']


@pytest.mark.asyncio
async def test_style_only_relayout_is_reported_as_a_design_warning():
    candidate = SOURCE.replace('<body>', '<body style="background:#f7f3ec;color:#27303a">')
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid']
    assert not result['meaningfulCompositionChange']
    assert any('整体构图与原页面相同' in warning for warning in result['warnings'])


@pytest.mark.asyncio
async def test_collapsed_native_disclosure_is_not_mistaken_for_lost_hidden_copy():
    html = ('<html><body><section><h2>Frequently asked questions</h2>'
            '<details><summary>Which liquids are suitable?</summary>'
            '<p>Clean water and compatible low-viscosity liquids.</p></details>'
            '</section></body></html>')

    report = await check_layout(html, html, 390)

    assert report['valid'], report['errors']
    assert not report['after']['hiddenText']


@pytest.mark.asyncio
async def test_visual_size_change_without_layout_relation_change_is_not_a_structural_change():
    candidate = SOURCE.replace('width:100%;height:auto', 'width:80%;height:auto')
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid']
    assert not result['meaningfulCompositionChange']


@pytest.mark.asyncio
async def test_page_wide_content_width_recomposition_counts_without_pairwise_reordering():
    source = ('<html><body style="margin:0"><h1>Industrial Device</h1>'
              '<section><h2>Overview</h2><p>Product overview.</p></section>'
              '<section><h2>Specifications</h2><table><tr><td>Power</td><td>750 W</td></tr></table></section>'
              '</body></html>')
    candidate = source.replace('<body style="margin:0">',
        '<body style="margin:0"><main style="width:70%;margin:0 auto">').replace('</body>', '</main></body>')

    report = await check_layout(source, candidate, 1000)

    assert report['valid'], report['errors']
    assert not report['changes']
    assert len(report['horizontalGeometryChanges']) >= 2
    assert report['meaningfulCompositionChange']


@pytest.mark.asyncio
async def test_existing_text_anchors_remain_matched_when_redesign_adds_ids_and_restructures_page():
    source = ('<html><body><h1>Industrial Pump</h1><h2>Product Overview</h2>'
              '<p>Reliable water transfer for industrial systems.</p>'
              '<h2>Product Features</h2><ul><li>Corrosion-resistant construction</li></ul></body></html>')
    candidate = ('<html><body><main style="max-width:760px;margin:0 auto">'
                 '<section id="hero"><h1 id="product-title">Industrial Pump</h1>'
                 '<div style="display:grid;grid-template-columns:1fr 1fr"><h2 id="overview">Product Overview</h2>'
                 '<p>Reliable water transfer for industrial systems.</p></div></section>'
                 '<section id="features"><h2>Product Features</h2>'
                 '<ul style="display:grid;grid-template-columns:repeat(2,1fr)"><li>Corrosion-resistant construction</li>'
                 '</ul></section></main></body></html>')

    report = await check_layout(source, candidate, 1024)

    assert report['valid'], report['errors']
    assert report['matched'] >= 3
    assert report['meaningfulCompositionChange']


@pytest.mark.asyncio
async def test_responsive_fit_shrinks_wrapping_flex_content_without_page_overflow():
    html = '''<html><body style="margin:0"><section style="padding:48px;box-sizing:border-box"><ul style="margin:0;padding:0;display:flex;flex-wrap:wrap;gap:14px 40px"><li style="flex:0 0 auto;box-sizing:border-box">Corrosion-resistant stainless steel wetted components</li><li style="flex:0 0 auto;box-sizing:border-box">Stable flow performance for continuous operation</li></ul></section></body></html>'''
    fitted = fit_relayout_flex_overflow(html)

    report = await check_layout(fitted, fitted, 390)

    assert report['valid'], report['errors']
    assert not report['after']['overflow']


@pytest.mark.asyncio
async def test_authorized_uploaded_image_is_rendered_and_counts_as_new_composition(monkeypatch, tmp_path):
    from backend import layout_check

    filename = 'a' * 32 + '.png'
    (tmp_path / filename).write_bytes(base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l4sAAAAASUVORK5CYII='))
    monkeypatch.setattr(layout_check, 'UPLOAD_DIR', tmp_path)
    source = '<html><body><h1>Industrial Device</h1><section><h2>Overview</h2><p>Original copy.</p></section></body></html>'
    candidate = source.replace('</section>', f'<img src="/uploads/{filename}" alt="Device" style="display:block;width:320px;height:auto"/></section>')

    report = await check_layout(source, candidate, 1920)

    assert report['valid'], report['errors']
    images = [anchor for anchor in report['after']['anchors'] if anchor['key'].startswith('IMG:')]
    assert images and images[0]['w'] > 0 and images[0]['h'] > 0
    assert report['addedVisualAnchors'] == [images[0]['key']]
    assert report['meaningfulCompositionChange']


@pytest.mark.asyncio
async def test_large_empty_gap_between_product_content_is_reported():
    candidate = SOURCE.replace('<h1>', '<h1 style="margin-bottom:220px">')
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid']
    assert any('空白' in warning for warning in result['warnings'])
    assert result['after']['largeGaps']


@pytest.mark.asyncio
async def test_unbalanced_last_list_item_is_reported():
    candidate = SOURCE.replace('<ul>', '<ul style="display:grid;grid-template-columns:repeat(2,1fr);gap:16px">')
    candidate = candidate.replace('</li></ul>', '</li><li>Stable performance</li></ul>')
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid']
    assert any('孤立' in warning for warning in result['warnings'])
    assert result['after']['unevenLists']


@pytest.mark.asyncio
async def test_stretched_product_image_is_rejected():
    candidate = SOURCE.replace('width:100%;height:auto', 'width:100%;height:240px')
    result = await check_layout(SOURCE, candidate, 595)
    assert not result['valid']
    assert result['after']['distortedImages']


@pytest.mark.asyncio
async def test_half_width_parameter_table_is_reported_when_it_leaves_unused_space():
    candidate = SOURCE.replace('<table style="width:100%">', '<table style="width:50%">')
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid']
    assert any('参数表' in warning for warning in result['warnings'])
    assert result['after']['narrowTables']


@pytest.mark.asyncio
async def test_narrow_feature_section_detached_from_the_image_is_reported():
    candidate = SOURCE.replace('<section id="features">', '<section id="features" style="width:50%;margin-top:220px">')
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid']
    assert any('卖点区' in warning for warning in result['warnings'])
    assert result['after']['orphanedNarrowSections']


@pytest.mark.asyncio
async def test_half_width_title_and_image_stacked_is_reported():
    candidate = SOURCE.replace('<h1>', '<h1 style="width:50%">')
    candidate = candidate.replace('width:100%;height:auto', 'width:50%;height:auto')
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid']
    assert any('标题与主图' in warning for warning in result['warnings'])
    assert result['narrowStackedHero']

@pytest.mark.asyncio
async def test_title_forced_into_word_fragments_is_rejected_even_without_overflow():
    candidate = SOURCE.replace('<h1>', '<h1 style="width:100px;font-size:42px;overflow-wrap:anywhere">')
    result = await check_layout(SOURCE, candidate, 595)
    assert not result['after']['overflow']
    assert not result['valid']
    assert any('Industrial' in error for error in result['errors'])
    detail = next(item for item in result['after']['brokenWordDetails']
                  if item['word'] == 'Industrial')
    assert detail['node'].startswith('h1')
    assert detail['style']['overflowWrap'] == 'anywhere'
    assert detail['width'] > 0

@pytest.mark.asyncio
async def test_normal_whole_word_wrapping_is_allowed():
    candidate = SOURCE.replace('<h1>', '<h1 style="width:240px;font:32px Arial;overflow-wrap:normal;word-break:normal">')
    result = await check_layout(SOURCE, candidate, 595)
    assert result['valid'], result['errors']

@pytest.mark.asyncio
async def test_hidden_or_clipped_original_text_is_rejected():
    for style in ['display:none', 'height:5px;overflow:hidden']:
        candidate = SOURCE.replace('<h1>', '<h1 style="'+style+'">')
        result = await check_layout(SOURCE, candidate, 595)
        assert not result['valid']
        assert any('隐藏' in error or '裁切' in error for error in result['errors'])

@pytest.mark.asyncio
async def test_overflow_is_rejected_without_silently_shrinking_the_design():
    candidate = SOURCE.replace('<body>', '<body style="width:1200px">')
    result = await check_layout(SOURCE, candidate, 595)
    assert not result['valid']
    assert result['after']['overflow']


@pytest.mark.asyncio
async def test_intrinsically_wide_specification_table_scrolls_without_mobile_page_overflow():
    html = '''<html><body style="margin:0"><main style="width:390px;padding:24px;box-sizing:border-box"><section style="width:100%;overflow:hidden;border-radius:12px"><div style="width:100%;overflow:hidden"><table style="min-width:540px;border-collapse:collapse"><thead><tr><th>Item</th><th>Standard Specification</th><th>Customization</th></tr></thead><tbody><tr><td>Pump Type</td><td>Centrifugal pump</td><td>Available by project</td></tr></tbody></table></div></section></main></body></html>'''
    original = await check_layout(html, html, 390)
    assert not original['valid']
    assert original['after']['clippedText']

    fitted = contain_fixed_width_tables(html)
    result = await check_layout(fitted, fitted, 390)

    assert result['valid'], result['errors']
    assert not result['after']['overflow']
    assert not result['after']['clippedText']
