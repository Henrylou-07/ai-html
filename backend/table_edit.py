"""Deterministic, content-preserving table structure edits."""
import copy
import re

from bs4 import NavigableString

from .validation import canonical, parse, safety_errors


UNIT_SUFFIXES = ('m³/h', 'm3/h', 'L/min', 'L/s', 'kVA', 'kW', 'rpm', 'MPa', 'bar', 'psi', 'mm', 'cm', 'kg', 'g', 'm', 'V', 'Hz', '°C', '℃')
SIMPLE_MEASUREMENT = re.compile(
    r'^\s*([+\-]?\d+(?:\.\d+)?(?:\s*[–—-]\s*[+\-]?\d+(?:\.\d+)?)?)\s+('
    + '|'.join(re.escape(unit) for unit in UNIT_SUFFIXES)
    + r')\s*$'
)


def resolve_table_selector(html, selector=''):
    doc = parse(html)
    if selector:
        try:
            matches = doc.select(selector)
        except Exception as exc:
            raise ValueError('表格定位条件无效，请明确需要修改的表格。') from exc
        if len(matches) != 1 or matches[0].name != 'table':
            raise ValueError('表格定位条件必须唯一匹配一张表格。')
        return selector
    tables = doc.body.find_all('table')
    if len(tables) != 1:
        raise ValueError('页面存在多张表格，请说明要修改哪一张。')
    from .validation import selector_for_node
    return selector_for_node(html, tables[0])


def split_simple_measurement(value):
    match = SIMPLE_MEASUREMENT.fullmatch(value)
    if not match:
        return None
    return match.group(1).strip(), match.group(2)


def resize_table_columns(source, selector, target_columns):
    if target_columns != 3:
        raise ValueError('当前程序只支持将两列表格调整为三列。')
    doc = parse(source)
    try:
        tables = doc.select(selector)
    except Exception as exc:
        raise ValueError('表格定位条件无效，请重新说明需要修改的表格。') from exc
    if len(tables) != 1 or tables[0].name != 'table':
        raise ValueError('表格定位条件必须唯一匹配一张表格。')
    table = tables[0]
    rows = table.find_all('tr')
    if not rows:
        raise ValueError('目标表格没有可调整的行。')
    header_rows = set(table.find('thead').find_all('tr') if table.find('thead') else [])
    if not header_rows and all(cell.name == 'th' for cell in rows[0].find_all(['th', 'td'], recursive=False)):
        header_rows.add(rows[0])
    for row_index, row in enumerate(rows):
        cells = row.find_all(['th', 'td'], recursive=False)
        if len(cells) != 2 or any(cell.has_attr('colspan') or cell.has_attr('rowspan') for cell in cells):
            raise ValueError('目标表格不是结构一致的两列表格，无法在不改动原数据的前提下自动调整。')
        if row in header_rows:
            if any(cell.name != 'th' for cell in cells):
                raise ValueError('表头结构不一致，无法安全添加第三列。')
            unit_header = copy.copy(cells[-1])
            unit_header.clear()
            unit_header.append(NavigableString('Unit'))
            cells[-1].insert_after(unit_header)
            continue
        value_cell = cells[1]
        original_value = value_cell.get_text(' ', strip=True)
        split = split_simple_measurement(original_value) if not value_cell.find(True) else None
        unit_cell = copy.copy(value_cell)
        unit_cell.clear()
        if split:
            value_cell.clear()
            value_cell.append(NavigableString(split[0]))
            unit_cell.append(NavigableString(split[1]))
        value_cell.insert_after(unit_cell)
    return str(doc)


def validate_table_column_change(source, candidate, selector, target_columns):
    errors = []
    try:
        expected = resize_table_columns(source, selector, target_columns)
    except ValueError as exc:
        return {'valid': False, 'errors': [str(exc)]}
    output = parse(candidate)
    errors.extend(safety_errors(output))
    if canonical(parse(expected)) != canonical(parse(candidate)):
        errors.append('表格列调整结果与程序确认的结构不一致，或修改了目标表格以外的内容。')
    return {'valid': not errors, 'errors': list(dict.fromkeys(errors))}


def add_blank_table_columns(source, selector, additions):
    """Add user-named columns while preserving all existing table cell values."""
    if not isinstance(additions, list) or not additions:
        raise ValueError('新增表格列参数为空。')
    doc = parse(source)
    try:
        tables = doc.select(selector)
    except Exception as exc:
        raise ValueError('表格定位条件无效，请重新说明需要修改的表格。') from exc
    if len(tables) != 1 or tables[0].name != 'table':
        raise ValueError('表格定位条件必须唯一匹配一张表格。')

    table = tables[0]
    rows = table.find_all('tr')
    if not rows:
        raise ValueError('目标表格没有可调整的行。')
    header_rows = table.find('thead').find_all('tr') if table.find('thead') else []
    if not header_rows and all(cell.name == 'th' for cell in rows[0].find_all(['th', 'td'], recursive=False)):
        header_rows = [rows[0]]
    if len(header_rows) != 1:
        raise ValueError('表格必须有唯一表头行，才能安全新增命名列。')

    header_cells = header_rows[0].find_all(['th', 'td'], recursive=False)
    if not header_cells or any(cell.name != 'th' for cell in header_cells):
        raise ValueError('表头结构不一致，无法安全新增列。')
    original_columns = len(header_cells)
    for row in rows:
        cells = row.find_all(['th', 'td'], recursive=False)
        if len(cells) != original_columns or any(
                cell.has_attr('colspan') or cell.has_attr('rowspan') for cell in cells):
            raise ValueError('目标表格行列不一致或包含合并单元格，无法安全新增列。')
        if row is not header_rows[0] and any(cell.name != 'td' for cell in cells):
            raise ValueError('表体单元格结构不一致，无法安全新增列。')

    normalized = []
    for item in additions:
        if not isinstance(item, dict):
            raise ValueError('新增列参数格式无效。')
        header = item.get('header')
        position = item.get('position')
        if not isinstance(header, str) or not header.strip() or len(header) > 120:
            raise ValueError('新增列必须提供清晰的表头文字。')
        if not isinstance(position, int) or isinstance(position, bool):
            raise ValueError('新增列序号无效。')
        normalized.append({'header': header.strip(), 'position': position})
    positions = [item['position'] for item in normalized]
    if len(positions) != len(set(positions)):
        raise ValueError('多个新增列不能使用相同的列序号。')
    if any(position < 1 or position > original_columns + len(normalized) for position in positions):
        raise ValueError('新增列序号超出调整后的表格范围。')

    for item in sorted(normalized, key=lambda value: value['position']):
        column_index = item['position'] - 1
        for row in rows:
            cells = row.find_all(['th', 'td'], recursive=False)
            if row is header_rows[0]:
                cell = doc.new_tag('th')
                cell.append(NavigableString(item['header']))
            else:
                cell = doc.new_tag('td')
            if column_index >= len(cells):
                cells[-1].insert_after(cell)
            else:
                cells[column_index].insert_before(cell)
    return str(doc)


def validate_table_column_additions(source, candidate, selector, additions):
    errors = []
    try:
        expected = add_blank_table_columns(source, selector, additions)
    except ValueError as exc:
        return {'valid': False, 'errors': [str(exc)]}
    output = parse(candidate)
    errors.extend(safety_errors(output))
    if canonical(parse(expected)) != canonical(parse(candidate)):
        errors.append('新增表格列结果与确认的表头和位置不一致，或修改了原表格及其他内容。')
    return {'valid': not errors, 'errors': list(dict.fromkeys(errors))}


def validate_table_column_operations(source, candidate, selector, target_columns=None,
                                     additions=None):
    """Validate a combined deterministic table resize/addition against the source."""
    additions = additions or []
    try:
        expected = source
        if target_columns is not None:
            expected = resize_table_columns(expected, selector, target_columns)
        if additions:
            expected = add_blank_table_columns(expected, selector, additions)
    except ValueError as exc:
        return {'valid': False, 'errors': [str(exc)]}
    errors = safety_errors(parse(candidate))
    if canonical(parse(expected)) != canonical(parse(candidate)):
        errors.append('表格结构与确认的列数、表头或位置不一致，或修改了原表格及其他内容。')
    return {'valid': not errors, 'errors': list(dict.fromkeys(errors))}
