from types import SimpleNamespace

from backend.service import validate_final_candidate


def test_final_composite_gate_rechecks_confirmed_images_against_initial_html():
    source = '''<!doctype html><html><body><main>
    <p>Overview.</p><img id="product" src="/old-product.png" alt="Product">
    <p>Second paragraph.</p><img id="scene" src="/old-scene.png" alt="Scene">
    </main></body></html>'''
    replacement = '/uploads/' + 'a' * 32 + '.png'
    insertion = '/uploads/' + 'b' * 32 + '.png'
    # The final result accidentally contains only the newly inserted image.
    candidate = f'''<!doctype html><html><body><main>
    <p>Overview.</p><p>Second paragraph.</p><img src="{insertion}" alt="">
    </main></body></html>'''
    args = {
        'task_type': 'relayout',
        'requirements': 'Replace the product image and insert another image after paragraph two.',
        'image_replacements': [{'selector': '#product', 'src': replacement, 'alt': None}],
        'image_insertions': [{'src': insertion, 'alt': ''}],
        'image_deletions': [],
        'image_target_selector': 'p:nth-of-type(2)',
    }
    ctx = SimpleNamespace(
        stage_reports={
            'modify': {'valid': True, 'errors': []},
            'reformat': {'valid': True, 'errors': []},
        },
        candidate=candidate,
        scoped_intermediate=None,
        intermediate=None,
    )

    report = validate_final_candidate(ctx, args, source)

    assert not report['valid']
    assert any('image' in error.lower() or '图片' in error for error in report['errors'])
