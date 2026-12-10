import json
from types import SimpleNamespace

import pytest

from backend.content_lock import lock_text, restore_text
from backend.generator import QwenGenerator
from backend.layout_check import LayoutValidationError
from backend.tests.test_validation import SOURCE
from backend.validation import validate_document


@pytest.mark.asyncio
async def test_relayout_recovers_dropped_original_copy_from_safe_text_block(monkeypatch):
    async def measure(*args):
        return {'valid': True, 'errors': [], 'warnings': [], 'after': {'overflow': False},
                'before': {}, 'meaningfulCompositionChange': True}

    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content=SOURCE.replace('Industrial Pump', 'New heading'), response_metadata={})

    candidate = await QwenGenerator(Model())(
        SOURCE, {'task_type': 'relayout'}, {'viewport_width': 640})

    assert 'Industrial Pump' in candidate
    assert 'New heading' not in candidate


@pytest.mark.asyncio
async def test_relayout_generation_restores_media_omitted_from_model_markup(monkeypatch):
    from backend.validation import parse

    source = ('<!doctype html><html><body><main><h1>Industrial Pump</h1>'
              '<p>Overview paragraph.</p><img src="/product.png" alt="Product image">'
              '<p>Installation paragraph.</p><img src="/scene.png" alt="Scene image">'
              '</main></body></html>')

    async def measure(source_html, candidate_html, width):
        return {'valid': True, 'errors': [], 'warnings': [], 'before': {},
                'after': {'overflow': False}, 'meaningfulCompositionChange': True}

    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            candidate = parse(payload['source_html'])
            for image in candidate.find_all('img'):
                image.decompose()
            candidate.body['style'] = 'margin:0;background-color:#111;color:#eee;'
            candidate.main['style'] = 'max-width:900px;margin:auto;padding:24px;background-color:#222;'
            return SimpleNamespace(content=str(candidate), response_metadata={})

    candidate = await QwenGenerator(Model())(
        source, {'task_type': 'relayout', 'requirements': 'Apply a dark visual style.'},
        {'viewport_width': 1440},
    )

    assert [(image.get('src'), image.get('alt'))
            for image in parse(candidate).body.find_all('img')] == [
        ('/product.png', 'Product image'), ('/scene.png', 'Scene image'),
    ]


def test_media_attributes_are_restored_by_stable_source_marker():
    from backend.content_lock import lock_media, restore_media

    source = '<html><body><img src="/a.png" alt="Product A"><a href="/spec">Specification</a></body></html>'
    locked, mapping = lock_media(source)
    candidate = locked.replace('/a.png', '/wrong.png').replace('href="/spec"', 'href="/wrong"')
    candidate = candidate.replace('<img ', '<img style="width:100%" ')
    restored = restore_media(candidate, mapping)
    assert 'src="/a.png"' in restored
    assert 'href="/spec"' in restored
    assert 'data-uee-media' not in restored
    assert validate_document(source, restored, 'relayout')['valid']


def test_media_attributes_use_unique_alt_and_link_text_when_marker_is_lost():
    from backend.content_lock import lock_media, restore_media

    source = '<html><body><img src="/a.png" alt="Product A"><a href="/spec">Specification</a></body></html>'
    locked, mapping = lock_media(source)
    candidate = locked.replace('/a.png', '/wrong.png').replace('href="/spec"', 'href="/wrong"')
    candidate = candidate.replace(' data-uee-media="' + next(iter(mapping)) + '"', '')
    candidate = candidate.replace(' data-uee-media="' + list(mapping)[1] + '"', '')
    restored = restore_media(candidate, mapping)
    assert 'src="/a.png"' in restored and 'href="/spec"' in restored


def test_unrequested_media_and_call_to_action_links_are_discarded():
    from backend.content_lock import lock_media, restore_media

    source = '<html><body><img src="/a.png" alt="Product A"><a href="/spec">Specification</a></body></html>'
    locked, mapping = lock_media(source)
    candidate = locked.replace('</body>', '<img src="/invented.png" alt="Extra">'
                               '<a href="https://example.com">Visit Our Website</a></body>')
    restored = restore_media(candidate, mapping)
    assert '/invented.png' not in restored
    assert 'https://example.com' not in restored
    assert 'src="/a.png"' in restored and 'href="/spec"' in restored


def test_media_restoration_keeps_authorized_uploaded_insertions_only():
    from backend.content_lock import lock_media, restore_media

    source = '<html><head></head><body><img src="/existing.png" alt="Existing"></body></html>'
    image_url = '/uploads/' + 'b' * 32 + '.png'
    locked, mapping = lock_media(source)
    candidate = locked.replace(
        '</body>',
        f'<img src="{image_url}" alt="invented alt"><img src="/invented.png" alt="Extra"></body>',
    )

    restored = restore_media(
        candidate, mapping, allowed_insertions=[{'src': image_url, 'alt': ''}],
    )

    from backend.validation import parse
    images = parse(restored).body.find_all('img')
    assert [(image.get('src'), image.get('alt')) for image in images] == [
        ('/existing.png', 'Existing'), (image_url, ''),
    ]


def test_relayout_restores_source_image_dropped_by_model_at_its_text_anchor():
    from backend.content_lock import lock_media, lock_text, restore_media
    from backend.validation import parse

    source = ('<html><body><main><p>Before the image.</p>'
              '<img src="/existing.png" alt="Existing pump">'
              '<p>After the image.</p></main></body></html>')
    text_locked, _ = lock_text(source)
    media_locked, media_mapping = lock_media(text_locked)
    # The layout model dropped the media node and its data attribute, while
    # preserving the protected text tokens around the original insertion point.
    candidate_doc = parse(media_locked)
    candidate_doc.find('img').decompose()
    candidate = str(candidate_doc)

    restored = restore_media(candidate, media_mapping)
    images = parse(restored).body.find_all('img')
    assert [(image.get('src'), image.get('alt')) for image in images] == [
        ('/existing.png', 'Existing pump'),
    ]
    main_children = [child for child in parse(restored).body.main.children if getattr(child, 'name', None)]
    assert [child.name for child in main_children] == ['p', 'img', 'p']


def test_plain_source_copy_and_split_sentence_are_retokenized_without_added_copy():
    from backend.content_lock import retokenize_plain_copy, placeholder_errors

    source = '<html><body><h1>Pump</h1><li>Reliable design for industrial use.</li></body></html>'
    locked, mapping = lock_text(source)
    candidate = ('<html><body><h1>Pump</h1><div><p>Reliable design</p>'
                 '<p>for industrial use.</p></div><h2>New Marketing Title</h2></body></html>')
    retokenized = retokenize_plain_copy(candidate, mapping)
    assert not placeholder_errors(retokenized, mapping)
    restored = restore_text(retokenized, mapping)
    assert 'New Marketing Title' not in restored
    assert 'Reliable design for industrial use.' in restored


@pytest.mark.asyncio
async def test_relayout_restores_table_tokens_before_content_validation(monkeypatch):
    async def measure(source, candidate, width):
        if source == candidate:
            return {'before': {}}
        return {'valid': True, 'before': {}, 'after': {'overflow': False}, 'meaningfulCompositionChange': True}

    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            candidate = payload['source_html']
            cells = [token for token, value in payload['content_reference'].items() if value in {'Power', '750 W'}]
            for token in cells:
                candidate = candidate.replace(token, 'invented parameter', 1)
            return SimpleNamespace(content=candidate, response_metadata={})

    result = await QwenGenerator(Model())(SOURCE, {'task_type': 'relayout'}, {'viewport_width': 640})
    assert validate_document(SOURCE, result, 'relayout')['valid']
    assert 'invented parameter' not in result


@pytest.mark.asyncio
async def test_relayout_generator_inserts_only_the_authorized_uploaded_image(monkeypatch):
    image_url = '/uploads/' + 'c' * 32 + '.png'
    source = ('<html><head></head><body><article><h1>Industrial Tire</h1>'
              '<h2>Product Overview</h2><p>Original product copy.</p></article></body></html>')

    async def measure(before, after, width):
        if before == after:
            return {'before': {'heroRelation': None}}
        return {'valid': True, 'before': {}, 'after': {'overflow': False},
                'meaningfulCompositionChange': True}

    async def local_rendering(*args, **kwargs):
        return None

    monkeypatch.setattr('backend.generator.check_layout', measure)
    monkeypatch.setattr('backend.generator.check_local_rendering', local_rendering)

    class Model:
        async def ainvoke(self, messages, **kwargs):
            payload = json.loads(messages[1].content)
            assert payload['task']['image_insertions'] == [{'src': image_url, 'alt': ''}]
            assert payload['task']['uploaded_images'][0]['url'] == image_url
            candidate = payload['source_html'].replace(
                '</body>', f'<section><img src="{image_url}" alt=""></section></body>')
            return SimpleNamespace(content=candidate, response_metadata={})

    result = await QwenGenerator(Model())(source, {
        'task_type': 'relayout',
        'requirements': '把上传的图片加入合适的产品模块，并结合图片整理布局；保留原有文案。',
        'layout_change_required': True,
        'image_insertions': [{'src': image_url, 'alt': ''}],
        'uploaded_images': [{'name': 'tire.png', 'url': image_url, 'visual_notes': '轮胎实拍图'}],
    }, {'viewport_width': 640, 'responsive_widths': [390]})

    from backend.validation import parse
    assert [(image.get('src'), image.get('alt')) for image in parse(result).body.find_all('img')] == [
        (image_url, ''),
    ]
    report = validate_document(
        source, result, 'relayout', allow_text_reordering=True,
        image_insertions=[{'src': image_url, 'alt': ''}],
    )
    assert report['valid'], report['errors']


def test_reference_is_selected_only_for_explicit_visual_direction():
    from backend.design_references import select_design_reference

    assert select_design_reference('排版要符合B2B，能吸引采购商') is None
    reference = select_design_reference('参考 IBM 的技术型录风格重新排版')
    assert reference['name'] == 'IBM-inspired'
    assert len(json.dumps(reference, ensure_ascii=False)) < 1000


@pytest.mark.asyncio
async def test_relayout_recovers_invented_heading_changed_media_and_table_cells(monkeypatch):
    async def measure(source, candidate, width):
        if source == candidate:
            return {'before': {}}
        return {'valid': True, 'before': {}, 'after': {'overflow': False}, 'meaningfulCompositionChange': True}

    monkeypatch.setattr('backend.generator.check_layout', measure)

    class Model:
        calls = 0

        async def ainvoke(self, messages, **kwargs):
            self.calls += 1
            payload = json.loads(messages[1].content)
            assert payload['style_reference']['name'] == 'IBM-inspired'
            candidate = payload['source_html'].replace('/pump.svg', '/wrong.png')
            candidate = candidate.replace('https://example.com/spec', 'https://wrong.test')
            for token, value in payload['content_reference'].items():
                if value == 'Power':
                    candidate = candidate.replace(token, 'New spec', 1)
            candidate = candidate.replace('</body>', '<h2>Procurement Information</h2></body>')
            candidate = candidate.replace('<article>', '<article style="padding:24px">')
            return SimpleNamespace(content=candidate, response_metadata={})

    model = Model()
    result = await QwenGenerator(model)(SOURCE, {'task_type': 'relayout', 'requirements': '参考 IBM 技术型录'}, {'viewport_width': 640})
    assert model.calls == 1
    assert validate_document(SOURCE, result, 'relayout')['valid']
    assert '/wrong.png' not in result and 'https://wrong.test' not in result
    assert 'Procurement Information' not in result and 'New spec' not in result
