from backend.product_info import (
    PRODUCT_INFO,
    explicitly_selects_demo_product_info,
    has_sufficient_detail_source,
    is_detailed_description_request,
    html_is_confirmed_as_fact_source,
    request_contains_product_facts,
    visible_html_text,
)


def test_demo_data_requires_explicit_source_selection_not_product_category():
    requests = [
        '写一篇关于化妆品的描述，突出主要成分和使用方法',
        '为工业光纤激光切割机生成产品详情',
        '给包装材料写产品介绍',
        '生成传感器产品描述',
    ]

    assert all(not explicitly_selects_demo_product_info(request) for request in requests)
    assert explicitly_selects_demo_product_info('使用示例产品资料生成描述')
    assert explicitly_selects_demo_product_info('按示例资料帮我写一份产品介绍')
    assert explicitly_selects_demo_product_info('Use the demo product data for this description')


def test_user_can_choose_existing_html_as_fact_source_in_natural_language():
    assert html_is_confirmed_as_fact_source(['Key Features 第八个卖点根据现在内容生成文案'])
    assert html_is_confirmed_as_fact_source(['基于当前详情已有信息补充一个卖点'])
    assert not html_is_confirmed_as_fact_source(['生成产品介绍'])


def test_html_text_helper_extracts_visible_source_content():
    assert visible_html_text('<p>Model</p><script>ignored()</script><b>SSCP-150</b>') == 'Model SSCP-150'


def test_product_info_is_the_demo_record_and_is_not_a_category_registry():
    assert PRODUCT_INFO['model'] == 'CP-750'
    assert 'skincare' not in PRODUCT_INFO


def test_product_fact_detection_uses_generic_structure_not_category_names():
    assert not request_contains_product_facts(
        '写一篇关于化妆品的描述，突出主要成分和使用方法；relayout_after为true。'
    )
    assert request_contains_product_facts('产品名称：Hydra Serum；净含量：30 ml；核心成分：甘油、泛醇。')
    assert request_contains_product_facts('Our pump runs at 120 L/min and uses a 750 W motor.')


def test_comprehensive_copy_needs_distinct_non_identity_source_facts():
    sparse = ('请生成一篇完整详细的产品描述。产品名称：Hydra Repair Serum。产品类别：面部精华。'
              '核心成分：甘油、泛醇。净含量：30 ml。使用方法：洁面后取2-3滴。功效：保湿与修护。')
    rich = ('完整详细产品介绍。名称：Hydra Serum。类别：面部精华。成分：甘油和泛醇。'
            '使用方法：洁面后涂抹。净含量：30 ml。质地：水状精华。包装：滴管瓶。'
            '主要特点：质地轻薄。适用方式：日常护肤。')

    assert is_detailed_description_request(sparse)
    assert not has_sufficient_detail_source(sparse)
    assert not has_sufficient_detail_source(rich)

    narrative = ('官方产品介绍原文：该产品面向日常使用，主要围绕稳定的保湿护理需求进行设计，官方资料说明其使用后帮助保持肌肤水润。'
                 '使用时建议洁面后取适量均匀涂抹面部。配方资料列出甘油和泛醇，并分别说明其在保湿和屏障护理中的作用。'
                 '产品提供滴管瓶包装，净含量为30 ml；产品说明同时指出使用步骤为洁面后取适量涂抹面部，包装形态为滴管瓶，'
                 '净含量标注为30 ml。页面所列主要成分为甘油和泛醇，资料分别注明其保湿和屏障护理作用，产品定位为日常使用。')
    assert has_sufficient_detail_source(narrative)
