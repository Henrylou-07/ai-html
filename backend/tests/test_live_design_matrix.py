from pathlib import Path

from backend.live_design_matrix import controller_source
from backend.config import ROOT


def test_servo_controller_matrix_sample_has_no_pump_copy():
    source = controller_source((ROOT / 'src/sample.html').read_text(encoding='utf-8'))

    assert 'The SDC-450 coordinates multi-axis motion' in source
    assert 'pump' not in source.casefold()
    assert 'centrifugal' not in source.casefold()
    assert 'impeller' not in source.casefold()
    assert 'water' not in source.casefold()
    assert 'product-pump.svg' not in source
