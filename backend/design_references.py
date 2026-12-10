"""Small, optional design cues distilled from awesome-design-md references.

The source skill is for coding agents and its full DESIGN.md files are much too
large (and too brand-specific) for every product-detail generation request.
Only an explicitly requested visual direction selects one of these cues.
"""

import re


_REFERENCES = {
    'ibm': {
        'name': 'IBM-inspired',
        'source': 'awesome-design-md/references/design-md/ibm/DESIGN.md',
        'direction': '技术资料式层级：扁平分区、明确的对齐线和细分隔；参数表优先可读，标题简洁，留白按信息密度分配。',
        'visual_cues': '克制的深色正文与单一强调色；少阴影、少圆角。实际字号和列宽须适配编辑器容器。',
    },
    'shopify': {
        'name': 'Shopify-inspired',
        'source': 'awesome-design-md/references/design-md/shopify/DESIGN.md',
        'direction': '产品叙事式层级：利用现有产品图片、较强的标题对比和清楚的章节节奏呈现采购信息。',
        'visual_cues': '让图文比例和版面节奏承担视觉重点；不要照搬官网巨幅标题、按钮或品牌配色。',
    },
    'apple': {
        'name': 'Apple-inspired',
        'source': 'awesome-design-md/references/design-md/apple/DESIGN.md',
        'direction': '克制的产品陈列：现有图片与标题成为重点，正文和参数保持清晰的阅读顺序。',
        'visual_cues': '开放留白、少装饰、明确字号级差；避免按品牌官网的大屏比例压缩实际内容。',
    },
    'nvidia': {
        'name': 'NVIDIA-inspired',
        'source': 'awesome-design-md/references/design-md/nvidia/DESIGN.md',
        'direction': '工程型信息排版：密集规格按清楚的网格和分隔组织，产品图与技术内容形成重点对照。',
        'visual_cues': '强对比、方正边界和克制的强调色；不要复制品牌色、标志或装饰图形。',
    },
}


def select_design_reference(requirements):
    """Return one compact cue only when the user actually specifies a direction."""
    text = str(requirements or '').lower()
    if not text:
        return None
    explicit = [
        ('ibm', r'(?<![a-z])ibm(?![a-z])'),
        ('shopify', r'(?<![a-z])shopify(?![a-z])'),
        ('apple', r'(?<![a-z])apple(?![a-z])|苹果(?:官网|风格|式)'),
        ('nvidia', r'(?<![a-z])nvidia(?![a-z])|英伟达'),
    ]
    for key, pattern in explicit:
        if re.search(pattern, text):
            return _REFERENCES[key]
    directions = [
        ('ibm', r'技术型录|技术目录|工业手册'),
        ('shopify', r'电商画册|产品叙事|商品画册'),
        ('apple', r'极简产品展示|极简陈列'),
        ('nvidia', r'工程科技风|工程型排版'),
    ]
    for key, pattern in directions:
        if re.search(pattern, text):
            return _REFERENCES[key]
    return None
