"""Example product data and generic source-selection helpers for the local demo."""

import re

from bs4 import BeautifulSoup

PRODUCT_INFO = {
    'name': 'Industrial Centrifugal Pump',
    'category': 'Industrial centrifugal pump',
    'model': 'CP-750',
    'material': '304 stainless steel',
    'flow_rate': '120 L/min',
    'maximum_head': '28 m',
    'motor_power': '750 W',
    'voltage': '220 V / 50 Hz',
    'features': ['High-efficiency motor', 'Precision-balanced impeller', 'Mechanical seal'],
    'contact': 'https://www.ueeshop.com/',
}

PRODUCT_FORM_FIELDS = {
    'product_name': '产品名称',
    'product_code': '编号',
    'short_description': '简短介绍',
    'core_information': '产品核心信息',
}


def normalize_product_fields(fields):
    """Keep only supported, size-bounded product form facts."""
    if hasattr(fields, 'model_dump'):
        fields = fields.model_dump()
    if not isinstance(fields, dict):
        return {}
    limits = {'product_name': 255, 'product_code': 255,
              'short_description': 500, 'core_information': 12000}
    return {key: str(fields.get(key, '') or '').strip()[:limit]
            for key, limit in limits.items()
            if isinstance(fields.get(key, ''), str) and str(fields.get(key, '')).strip()}


def product_fields_source(fields):
    fields = normalize_product_fields(fields)
    return '\n'.join(f'{PRODUCT_FORM_FIELDS[key]}：{value}'
                     for key, value in fields.items())


def product_fields_description_source(fields):
    fields = normalize_product_fields(fields)
    copy = [fields[key] for key in ('short_description', 'core_information') if fields.get(key)]
    if not copy:
        return ''
    return '产品介绍原文：\n' + '\n'.join(copy)


_DEMO_SOURCE_REQUEST = re.compile(
    r'(?:使用|采用|按|根据|基于|参考|照着|use|using|based\s+on|with).{0,24}'
    r'(?:示例产品资料|示例资料|示例产品信息|示例信息|demo\s*(?:product\s*)?(?:data|info))'
    r'|(?:示例产品资料|示例资料|示例产品信息).{0,12}(?:生成|撰写|写|制作|排版)',
    re.IGNORECASE,
)

_NON_PRODUCT_LABELS = {
    '要求', '用户要求', '生成要求', '修改要求', '风格', '文风', '排版', '布局',
    '字数', '语言', '语气', '需求', 'relayout_after', 'target_selector',
    'task_type', 'requirements', 'style', 'layout',
}
_IDENTITY_LABELS = {
    '产品', '商品', '产品名称', '商品名称', '产品名', '商品名', '名称',
    '产品类别', '商品类别', '类别', '品类', 'category', 'product category',
    'product name', 'name', 'model', '型号', '产品型号', '商品型号',
}

_KEY_VALUE = re.compile(
    r'(?:^|[\n;；。])\s*([^\n:：=;；。]{1,32})\s*[:：=]\s*([^\n;；。]{2,})'
)
_MEASURED_VALUE = re.compile(
    r'(?i)(?<![a-z0-9])\d+(?:\.\d+)?\s*(?:mm|cm|m³/?h|l/?min|ml|mg|g|kg|w|kw|v|hz|bar|mpa|°c|rpm|%|μm|microns?)(?![a-z])'
)


def request_contains_product_facts(request):
    """Recognize structured user-provided facts without identifying product categories."""
    text = str(request or '')
    for match in _KEY_VALUE.finditer(text):
        label = re.sub(r'\s+', ' ', match.group(1)).strip().casefold()
        value = match.group(2).strip()
        if label not in _NON_PRODUCT_LABELS and len(re.sub(r'\W', '', value)) >= 2:
            return True
    # Numeric values with units are usually concrete specifications even when
    # the user describes them in prose instead of using a key/value list.
    return bool(_MEASURED_VALUE.search(text))


def is_detailed_description_request(request):
    return bool(re.search(r'完整|详细|全面|深入|comprehensive|detailed|in-depth|full\s+(?:product\s+)?description',
                          str(request or ''), re.IGNORECASE))


def has_sufficient_detail_source(request, minimum_facts=5):
    """Check source depth for an explicitly comprehensive copy request.

    This is category-neutral: identity fields do not count as explanatory
    product information; distinct, user-supplied attribute/value fields do.
    A substantial prose source supplied as product material is also accepted.
    """
    text = str(request or '')
    labels = set()
    factual_text_length = 0
    for match in _KEY_VALUE.finditer(text):
        label = re.sub(r'\s+', ' ', match.group(1)).strip().casefold()
        value = match.group(2).strip()
        if label not in _NON_PRODUCT_LABELS | _IDENTITY_LABELS and len(re.sub(r'\W', '', value)) >= 2:
            labels.add(label)
            factual_text_length += len(value)
    if len(labels) >= minimum_facts and factual_text_length >= 180:
        return True

    source_marker = re.search(
        r'(?:官方产品介绍(?:原文)?|产品介绍原文|已确认的产品说明|'
        r'product\s+(?:description|copy)\s+source)\s*[:：]\s*',
        text, re.IGNORECASE,
    )
    if source_marker:
        material = text[source_marker.end():]
        if len(material) >= 100 and len(re.findall(r'[。！？.!?;；\n]', material)) >= 3:
            return True
    return False


def explicitly_selects_demo_product_info(request):
    """Only use the built-in demo profile when the user explicitly selects it."""
    return bool(_DEMO_SOURCE_REQUEST.search(str(request or '')))


def html_is_confirmed_as_fact_source(user_context):
    """Whether the user explicitly chose the current document as fact source."""
    text = '\n'.join(str(item) for item in (user_context or []))
    explicit_source = re.search(
        r'(?:根据|基于|按照|依照)\s*(?:当前|现在|现有|原有|已有|上面)?\s*'
        r'(?:html|详情|页面|内容|文案|文本|规格(?:表)?|参数)',
        text, re.I,
    )
    explicit_priority = re.search(
        r'(?:以|按|根据)\s*(?:当前|现有)?\s*(?:html|详情|页面|规格表)(?:内容)?\s*为准|'
        r'当前\s*(?:html|详情|页面)\s*正确',
        text, re.I,
    )
    return bool(explicit_source or explicit_priority)


def visible_html_text(source):
    """Return readable document text for source-provenance checks and diagnostics."""
    return BeautifulSoup(str(source or ''), 'html.parser').get_text(' ', strip=True)
