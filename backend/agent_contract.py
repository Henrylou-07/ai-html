"""Shared parameter contract for the Demo Agent and Hermes proposal tool."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field


class TextEdit(BaseModel):
    old: str = Field(
        min_length=1, max_length=10000,
        description=('需要逐字匹配的现有文案；必须来自当前文档或用户明确提供的原文。'
                     '操作会在确认的目标范围内替换所有不重叠的匹配项，目标范围必须和用户要求一致。'),
    )
    new: str = Field(
        max_length=10000,
        description=('执行用户明确要求的替换或确定性文字变换后的精确结果；可从原文直接推导，'
                     '但不得增加创作文案或用户未要求的措辞。需要新写、扩写、润色或改写文案时，'
                     '不要使用此字段，应使用 describe 及已确认的文案范围。'),
    )


class LinkUpdate(BaseModel):
    selector: str = Field(
        min_length=1, max_length=300,
        description='当前 HTML 中唯一定位目标链接的 CSS selector；链接文字与其他链接保持不变',
    )
    href: str = Field(
        min_length=1, max_length=2048,
        description='用户本轮明确提供的新链接地址；不得生成或猜测地址',
    )


class StyleRule(BaseModel):
    selector: str = Field(
        min_length=1, max_length=300,
        description=('唯一定位当前 HTML 中的现有元素；组合排版后程序会尝试将同一目标映射到新结构。'
                     '只选择当前文档中可确认的目标，不为尚未生成的元素虚构选择器。'),
    )
    style_changes: dict[str, str] = Field(
        default_factory=dict, max_length=8,
        description=('重叠目标按 style_rules 顺序应用；后续规则覆盖重叠元素上的同名样式。'
                     '请先列较宽范围，再列需要覆盖的具体子项。'
                     '用户明确要求且可唯一定位的样式属性和值应作为结构化规则提交；即使主操作是整页排版或组合编辑，'
                     '这些值也会在排版后由程序补齐并验证。只提交确认方案中说明的属性和值，不增加方案未授权的额外样式。'
                     '新建元素的样式由生成/排版要求处理，不要为其编造现有选择器。'
                     '每个键只写一个 CSS 属性名，每个值只写该属性的 CSS 值（允许空格，例如 `1px solid #ccc`）；'
                     '不要把属性名、分号或其他 CSS 声明放进值中。'),
    )


class ImageReplacement(BaseModel):
    selector: str = Field(min_length=1, max_length=300, description='当前 HTML 中唯一定位目标 img 的 CSS selector')
    src: str = Field(min_length=1, max_length=2048, description='用户上传或明确提供的图片 URL，必须原样复制')
    alt: str | None = Field(default=None, max_length=500, description='仅当用户明确要求时修改图片替代文本')


class ImageInsertion(BaseModel):
    src: str = Field(
        min_length=1, max_length=2048,
        description=('本轮用户明确授权插入现有页面的图片 URL，必须原样复制。'
                     '仅要求根据图片撰写、生成或分析内容时，不得填写该字段。'),
    )
    alt: str = Field(default='', max_length=500, description='仅使用用户明确提供的替代文本；否则留空')


class ImageDeletion(BaseModel):
    selector: str = Field(min_length=1, max_length=300, description='当前 HTML 中唯一定位目标 img 的 CSS selector')


class TableColumnAddition(BaseModel):
    header: str = Field(min_length=1, max_length=120, description='用户要求新增的表头文字')
    position: int = Field(
        ge=1, le=20,
        description='新增列在最终表格中的列序号，从 1 开始；新列的数据单元格由程序留空。',
    )


class GenerateArgs(BaseModel):
    task_type: Literal['relayout', 'modify', 'describe'] = Field(
        description=('describe=AI 新建、补充、扩写或改写文案；modify=对已有内容执行明确的结构化局部改动；'
                     'relayout=重新组织整体图文构图与视觉布局，只重组已有内容，不新增或改写文案；'
                     '新增或改写文案应使用 describe。组合任务以 describe 作为含 AI 文案的主类型，'
                     '并用其他已确认参数表达修改及排版阶段。'))
    requirements: str = Field(
        min_length=1, max_length=4000,
        description=('描述用户实际授权的编辑动作、对象和预期结果，必须足以执行本次操作；'
                     '不要填写内部判断、尚待询问的信息、占位说明或笼统的“先执行编辑”。'
                     '若未确定信息会导致显著不同的用户可见结果，且无法用能实质满足目标、不扩大授权的通用方案完成，应先澄清；'
                     '非关键资料或参数缺失时，可使用通用草稿、合理默认或空白模板继续。'),
    )
    content_scope: Literal['target', 'whole_page'] | None = Field(
        default=None,
        description=('已有内容文案操作的执行范围。根据用户原始需求、当前 HTML、产品资料和澄清回答自行判断；'
                     'whole_page 表示完整页面，target 表示局部内容。现有文档的 describe 操作必须明确选择其一；'
                     '不要把范围选择当成固定澄清步骤。'),
    )
    image_intent: Literal['none', 'reference', 'page_asset', 'insert', 'replace', 'delete', 'presentation', 'mixed'] = Field(
        default='none',
        description=(
            '本轮图片语义：none=无图片任务；reference=图片仅作内容/风格/截图参考；'
            '用户要求根据图片写/生成/分析文字时选 reference 且不得填写 image_insertions；'
            'page_asset=用户明确要求把图片加入新生成的页面；insert=明确新增到已有详情（页面必须有实际插入目标）；'
            'replace=替换已有图片；delete=删除指定图片；presentation=调整现有图片的尺寸、样式或图文布局；'
            'mixed=本轮含有多种明确授权的图片操作。'
            '参考图不得自动插入、替换或删除。'
        ),
    )
    execution_plan: str = Field(
        default='', max_length=360,
        description=('确认前向用户展示的具体操作说明。结合用户原始要求和本提案的范围、内容动作、排版动作及图片角色，'
                     '说明将改哪里、如何处理参考图、哪些内容保持不变以及组合操作的先后关系；需要影响验收的具体细节必须在此说明，'
                     '不能只藏在 content_requirements 或 layout_requirements 中。只描述参数实际授权的内容，'
                     '不使用内部工具名或技术参数，不增加未请求的文案改写。'),
    )
    reference_image_urls: list[str] = Field(
        default_factory=list, max_length=12,
        description=('本任务仅用于视觉参考的已上传图片 URL。它们只指导样式、构图或截图修改，不授权插入页面；'
                     '混合图片任务中只列实际用作参考的图片。'),
    )
    target_selector: str = Field(
        default='', max_length=300,
        description=('当前 HTML 中唯一的文案或局部修改目标。目标节点内部改写才直接选该节点；'
                     '要在段落/模块前后新增同级内容时，使用 layout_range_start_selector / '
                     'layout_range_end_selector 包住位置锚点并设置 content_target_is_layout_range。'),
    )
    table_target_selector: str = Field(
        default='', max_length=300,
        description='参数表结构调整的独立目标；为空时兼容使用 target_selector',
    )
    image_target_selector: str = Field(
        default='', max_length=300,
        description='新增图片的插入位置；为空时兼容使用 target_selector',
    )
    table_columns: Literal[3] | None = Field(
        default=None,
        description='将两列规格表程序化转换为三列并拆分可确认的单位；新增自定义空白列使用 table_column_additions',
    )
    table_column_additions: list[TableColumnAddition] = Field(
        default_factory=list, max_length=8,
        description=('对唯一目标表格程序化新增一列或多列；每项提供新表头和最终列序号，'
                     '所有新数据格留空，现有行与单元格文字保持原样。仅用于用户明确要求的表格列结构变化。'),
    )
    table_content_editable: bool = Field(
        default=False,
        description='仅当用户本轮明确要求修改参数表/规格表内容且提供可信替换资料时为 true；不得仅凭整篇改写授权修改表格数据',
    )
    table_template_only: bool = Field(
        default=False,
        description='整篇描述改写时，如现有参数表不适用于目标产品且没有可信新参数，可将旧表转为通用可填写空白模板；不得填入推测参数',
    )
    text_edits: list[TextEdit] = Field(default_factory=list, max_length=20)
    link_updates: list[LinkUpdate] = Field(
        default_factory=list, max_length=20,
        description='仅修改用户明确指定的现有链接地址；保留链接文字、其他链接和页面内容',
    )
    style_changes: dict[str, str] = Field(
        default_factory=dict, max_length=8,
        description=('键为 CSS 属性名，值为该属性的单一 CSS 值；每个属性单独一个键。'
                     '值可包含空格（例如 `1px solid #ccc`），不要包含属性名、分号或其他 CSS 声明。'),
    )
    style_rules: list[StyleRule] = Field(
        default_factory=list, max_length=12,
        description=('多个样式目标按列表顺序执行；重叠范围中后面的规则覆盖前面的同名属性，'
                     '可用于整块统一样式并为标题、卡片等子项设置明确强调。'
                     '把用户和确认方案中已明确、且当前 HTML 可唯一定位的具体样式要求放入此字段；'
                     '这项要求适用于 modify、整页 relayout 和组合任务。整页的抽象视觉方向仍写入 requirements/layout_requirements；'
                     '重排生成后，程序会把此处的精确样式应用到映射后的同一元素并校验。字段中的属性和值必须与确认方案一致，'
                     '不得加入用户未要求且方案未说明的样式。'),
    )
    image_replacements: list[ImageReplacement] = Field(default_factory=list)
    image_insertions: list[ImageInsertion] = Field(default_factory=list,
        description='明确授权新增的本轮图片素材；具体位置按 requirements 与 target_selector 确定')
    image_deletions: list[ImageDeletion] = Field(default_factory=list,
        description='仅删除用户明确指定的现有图片；每个选择器必须唯一指向一张图片')
    relayout_after: bool = Field(
        default=False,
        description='在文案生成/扩写或局部内容修改之后，对整页执行重排；局部排版组合使用 scoped_layout_after',
    )
    layout_change_required: bool | None = Field(default=None, description='整页重排或生成后重排时，是否按用户语义改变整体构图；保留构图仅调视觉时为 false')
    style_only: bool = False
    scoped_layout_after: bool = False
    content_requirements: str = Field(
        default='', max_length=4000,
        description=('仅用于 describe，补充本次 AI 撰写、扩写或改写的具体文案要求；一般可直接写在 requirements，'
                     '无需重复填写。modify 不得使用此字段；组合需求中只要包含 AI 生成文案，主 task_type 就是 describe，'
                     '其他明确修改通过对应结构化参数表达。'),
    )
    layout_requirements: str = Field(default='', max_length=4000)
    layout_range_start_selector: str = Field(
        default='', max_length=300,
        description='局部排版范围，或局部文案新增/改写需要覆盖多个连续同级节点时的起始元素；与结束元素共同限定范围，不代表整页范围',
    )
    layout_range_end_selector: str = Field(
        default='', max_length=300,
        description='局部排版范围，或局部文案新增/改写范围的结束元素；用于限定需要作为一个目标处理的连续节点',
    )
    layout_target_selector: str = Field(default='', max_length=300)
    content_target_is_layout_range: bool = Field(
        default=False,
        description=('当局部 describe 的目标跨越多个连续同级节点时设为 true，并提供起止元素；'
                     '新增、扩写或改写均适用。单节点目标用 target_selector。不要把定位章节的标题误作正文目标。'),
    )


def generate_args_contract_version():
    """Stable fingerprint shared by the backend and the MCP tool worker."""
    schema = GenerateArgs.model_json_schema(mode='validation')
    canonical = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:16]
