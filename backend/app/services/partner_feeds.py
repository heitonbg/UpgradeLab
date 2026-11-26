"""Bounded, offline parsers for the owner-supplied e2e4 XLSX and KNS XLS feeds.

These adapters only read uploaded files. They do not contact either shop.
"""
import hashlib
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import PurePosixPath
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree as ET

from app.core.price_time import as_utc
from app.services.catalog_files import CatalogError, checked, lname, xml

MAX_UPLOAD_ROWS = 150_000
MAX_SELECTED_ROWS = 20_000
MAX_EXPANDED_XLSX = 128 * 1024 * 1024
MOSCOW = timezone(timedelta(hours=3))


def _money(value):
    try:
        number = Decimal(str(value).replace('\u00a0', '').replace(' ', '').replace(',', '.'))
    except (InvalidOperation, ValueError):
        raise CatalogError('invalid_price') from None
    if not number.is_finite() or number <= 0 or number > 100_000_000:
        raise CatalogError('invalid_price')
    return format(number.normalize(), 'f')


def _category(title):
    from app.services.offers import title_category

    title = title.strip()
    category = title_category(title)
    # title_category also recognizes model-like strings in unrelated products
    # (for example an accessory named GT802). Native feeds need stricter gates.
    if category == 'CPU' and not re.match(r'^\s*(?:процессор\s+)?(?:AMD|Intel)\b', title, re.I):
        return None
    if category == 'GPU' and not re.match(
            r'^\s*(?:видеокарта\s+)?(?:NVIDIA|GeForce|Radeon|AMD|Intel|ASUS|MSI|Gigabyte|Palit|Sapphire|XFX|PowerColor|Zotac|Inno3D|Colorful|Gainward|PNY|AFOX|Biostar|KFA2|Manli|Acer|RTX|GTX|RX|Arc)\b',
            title, re.I):
        return None
    if category is None or category not in {'CPU', 'GPU', 'motherboard', 'memory', 'storage', 'psu', 'case', 'cooler'}:
        return None
    if re.search(r'\b(?:ноутбук|laptop|моноблок|системный блок|готовый компьютер|nettop)\b', title, re.I):
        return None
    return category


def _safe_xlsx(data):
    archive = ZipFile(BytesIO(data))
    infos = archive.infolist()
    names = [info.filename for info in infos]
    if len(infos) > 512 or len(set(names)) != len(names) or sum(i.file_size for i in infos) > MAX_EXPANDED_XLSX:
        raise CatalogError('zip_limit')
    for info in infos:
        path = PurePosixPath(info.filename)
        low = info.filename.lower()
        if path.is_absolute() or '..' in path.parts or '\\' in info.filename:
            raise CatalogError('unsafe_zip_path')
        if info.file_size > MAX_EXPANDED_XLSX or info.file_size > max(1, info.compress_size) * 150:
            raise CatalogError('zip_ratio_limit')
        if any(token in low for token in ('vba', 'macrosheet', 'activex', 'embeddings/', 'externallinks/')):
            raise CatalogError('active_xlsx_content')
    types = xml(archive.read('[Content_Types].xml'))
    if any('macroenabled' in str(item.attrib).lower() for item in types):
        raise CatalogError('macros_forbidden')
    if not any(item.get('PartName') == '/xl/workbook.xml' and item.get('ContentType') ==
               'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml' for item in types):
        raise CatalogError('wrong_workbook_content_type')
    book = xml(archive.read('xl/workbook.xml'))
    sheets = [item for item in book.iter() if lname(item) == 'sheet']
    if len(sheets) != 1:
        raise CatalogError('partner_sheet_structure_changed')
    rid = next((value for key, value in sheets[0].attrib.items() if key.endswith('}id')), None)
    rels = xml(archive.read('xl/_rels/workbook.xml.rels'))
    rel = next((item for item in rels if item.get('Id') == rid), None)
    if rel is None or rel.get('TargetMode') == 'External':
        raise CatalogError('invalid_sheet_target')
    target = rel.get('Target', '')
    if target.startswith('/'):
        target = target.lstrip('/')
    else:
        target = 'xl/' + target
    if not target.startswith('xl/worksheets/') or '..' in PurePosixPath(target).parts or '\\' in target:
        raise CatalogError('invalid_sheet_target')
    return archive, names, target, sheets[0].get('name', '')


def _stream_elements(archive, name, tag):
    # Inspect the full member for declarations before the safe stdlib parser sees it.
    with archive.open(name) as stream:
        tail = b''
        while block := stream.read(65536):
            sample = (tail + block).upper()
            if b'<!DOCTYPE' in sample or b'<!ENTITY' in sample or b'\x00' in sample:
                raise CatalogError('unsafe_xml')
            tail = sample[-16:]
    with archive.open(name) as stream:
        parents = []
        for event, element in ET.iterparse(stream, events=('start', 'end')):
            if event == 'start':
                parents.append(element)
                continue
            if lname(element) == tag:
                yield element
                if len(parents) > 1:
                    parents[-2].remove(element)
                element.clear()
            parents.pop()


def _xlsx_row(element, expected_row, shared, *, allow_id_hyperlink=False, e2e4_host='moscow.e2e4online.ru'):
    values = {}
    for cell in element:
        if lname(cell) != 'c':
            continue
        ref = cell.get('r', '')
        match = re.fullmatch(r'([A-Z]{1,2})' + str(expected_row), ref)
        if not match:
            raise CatalogError('partner_columns_changed')
        column = match.group(1)
        formula = next((item.text or '' for item in cell if lname(item) == 'f'), None)
        safe_link = None
        if formula is not None:
            safe_link = (allow_id_hyperlink and column == 'A' and re.fullmatch(
                r'HYPERLINK\("https://' + re.escape(e2e4_host) +
                r'/shop/catalog/item/\?id=([1-9][0-9]{0,15})","([1-9][0-9]{0,15})"\)',
                formula, re.I))
            if not safe_link or safe_link.group(1) != safe_link.group(2):
                raise CatalogError('formula_forbidden')
        raw = next((item.text or '' for item in cell if lname(item) == 'v'), '')
        kind = cell.get('t', 'n')
        if kind == 's':
            try:
                raw = shared[int(raw)]
            except (ValueError, IndexError):
                raise CatalogError('invalid_shared_string') from None
        elif kind == 'inlineStr':
            raw = ''.join(item.text or '' for item in cell.iter() if lname(item) == 't')
        elif kind not in ('n', 'str', 'b'):
            raise CatalogError('unsupported_cell_type')
        if safe_link and raw.strip() != safe_link.group(1):
            raise CatalogError('formula_forbidden')
        values[column] = checked(raw)
    return values


def _shared_strings(archive, names):
    if 'xl/sharedStrings.xml' not in names:
        return []
    result = []
    for item in _stream_elements(archive, 'xl/sharedStrings.xml', 'si'):
        result.append(checked(''.join(node.text or '' for node in item.iter() if lname(node) == 't')))
        if len(result) > 100_000:
            raise CatalogError('shared_string_limit')
    return result


def _date_stamp(text, *, seconds):
    pattern = r'(\d{2}\.\d{2}\.\d{4})\s+(\d{2}:\d{2}:\d{2})' if seconds else r'(\d{2}\.\d{2}\.\d{4})'
    match = re.search(pattern, text)
    if not match:
        raise CatalogError('partner_date_structure_changed')
    fmt = '%d.%m.%Y %H:%M:%S' if seconds else '%d.%m.%Y'
    try:
        local = datetime.strptime(' '.join(match.groups()), fmt).replace(tzinfo=MOSCOW)
    except ValueError:
        raise CatalogError('invalid_source_date') from None
    return local.isoformat()


def _e2e4_stamp(metadata, archive):
    fallback = _date_stamp(metadata, seconds=True)
    try:
        info = archive.getinfo('docProps/core.xml')
    except KeyError:
        return fallback
    if info.file_size > 16 * 1024:
        return fallback
    core = xml(archive.read(info))
    value = core.findtext('{http://purl.org/dc/terms/}created', '').strip()
    # The exporter writes the same instant in local time in A1 and in UTC
    # in the workbook metadata. Require an explicit UTC offset and agreement
    # to the second at a plausible Russian timezone before using that metadata.
    if not value.endswith(('Z', '+00:00')):
        return fallback
    created = as_utc(value)
    if created is None:
        return fallback
    wall_time = datetime.fromisoformat(fallback).replace(tzinfo=None)
    offset = wall_time - created.replace(tzinfo=None)
    if timedelta(hours=2) <= offset <= timedelta(hours=12) and not offset % timedelta(hours=1):
        return created.isoformat()
    return fallback


def read_e2e4_xlsx(data):
    try:
        archive, names, target, _ = _safe_xlsx(data)
        shared = _shared_strings(archive, names)
        stamp = None
        source_host = None
        headers = None
        output = []
        previous = 0
        category_context = None
        category_root_indent = None
        top_heading = ''
        top_categories = {
            'Процессоры': 'CPU', 'Материнские платы': 'motherboard',
            'Видеокарты': 'GPU', 'Оперативная память': 'memory',
            'Твердотельные накопители (SSD)': 'storage', 'Блоки питания': 'psu',
            'Корпуса': 'case',
        }
        for element in _stream_elements(archive, target, 'row'):
            try:
                row_number = int(element.get('r', '0'))
            except ValueError:
                raise CatalogError('invalid_row_reference') from None
            if row_number <= previous or row_number > MAX_UPLOAD_ROWS:
                raise CatalogError('row_limit')
            previous = row_number
            try:
                values = _xlsx_row(element, row_number, shared, allow_id_hyperlink=True,
                                    e2e4_host=source_host or 'moscow.e2e4online.ru')
            except CatalogError as error:
                # Formula-bearing data rows are not accepted; unrelated summary
                # formulas in a vendor sheet must not abort valid product rows.
                if str(error) == 'formula_forbidden' and row_number > 5:
                    continue
                raise
            if row_number == 1:
                metadata = values.get('A', '')
                stamp = _e2e4_stamp(metadata, archive)
                hosts = re.findall(r'https?://([^/\s"<>]+)', metadata, re.I)
                if hosts:
                    host = hosts[0].casefold().rstrip('.')
                    if not host.endswith('.e2e4online.ru') or host.count('.') < 2:
                        raise CatalogError('e2e4_region_host_invalid')
                    source_host = host
            if row_number == 5:
                headers = {key: value.strip() for key, value in values.items()}
                expected = {'A': 'Код', 'B': 'Наименование', 'D': 'Наличие', 'E': 'Цена'}
                if any(headers.get(column) != label for column, label in expected.items()):
                    raise CatalogError('e2e4_header_changed')
                continue
            if row_number < 6:
                continue
            raw_id, raw_title = values.get('A', ''), values.get('B', '')
            product_id, title = raw_id.strip(), raw_title.strip()
            if product_id and not product_id.isdecimal() and not title and not values.get('E', '').strip():
                heading = product_id
                indent = len(raw_id) - len(raw_id.lstrip())
                if indent <= 10:
                    top_heading = heading
                    category_context = top_categories.get(heading)
                    category_root_indent = indent
                elif category_root_indent is not None and indent == category_root_indent + 10:
                    child = heading.casefold()
                    root_category = top_categories.get(top_heading)
                    category_context = None
                    if (root_category in {'CPU', 'GPU'}
                            or root_category == 'motherboard' and child.startswith('для процессоров ')
                            or root_category == 'memory' and child == 'для компьютера (dimm)'
                            or root_category == 'storage' and child in {'sata', 'm.2', 'прочие'}
                            or root_category == 'psu' and re.fullmatch(r'\d+-\d+\s+вт', child)):
                        category_context = root_category
                    elif top_heading == 'Охлаждение компьютера' and child == 'кулеры для процессоров':
                        category_context = 'cooler'
                continue
            category = category_context
            if category in {'CPU', 'GPU'} and _category(title) != category:
                continue
            if category == 'storage' and re.search(r'\b(?:внешн\w*|usb|флеш|карта памяти|nas|сервер)\b', title, re.I):
                continue
            if category == 'memory' and re.search(r'\b(?:so-dimm|sodimm|сервер|rdimm|lrdimm)\b', title, re.I):
                continue
            if category == 'motherboard' and re.search(r'\bс процессором\b', title, re.I):
                continue
            if not category:
                continue
            if not re.fullmatch(r'[1-9][0-9]{0,15}', product_id) or not title:
                continue
            raw_price = values.get('E', '')
            if raw_price:
                try:
                    price = _money(raw_price)
                except CatalogError:
                    continue
            else:
                continue
            stock = values.get('D', '').casefold().strip()
            if stock not in {'склад', 'приход/заказ'}:
                stock = 'unknown'
            url = f'https://{source_host or "moscow.e2e4online.ru"}/catalog/item/{product_id}/'
            output.append((row_number, {
                'external_product_id': product_id,
                'sku': product_id,
                'source_id': 'e2e4',
                'title': title,
                'category': category,
                'price': price,
                'currency': 'RUB',
                'availability': stock,
                'source_updated_at': stamp or '',
                'product_url': url,
                'description': ('Остаток по региональному прайсу: ' + stock) if stock != 'unknown' else '',
            }))
            if len(output) > MAX_SELECTED_ROWS:
                raise CatalogError('selected_row_limit')
        if not stamp or not headers:
            raise CatalogError('e2e4_structure_changed')
        if not output:
            raise CatalogError('e2e4_no_pc_components')
        return output
    except CatalogError:
        raise
    except (BadZipFile, KeyError, ET.ParseError, UnicodeError, RuntimeError, ValueError, OSError):
        raise CatalogError('invalid_e2e4_xlsx') from None


def _kns_category(title):
    from app.services.offers import title_category
    detected = title_category(title)
    if detected in {'CPU', 'GPU'}:
        return _category(title)
    # KNS titles often include long descriptions; keep only named PC components.
    return detected if detected in {'motherboard', 'memory', 'storage', 'psu', 'case', 'cooler'} else None


def read_kns_xls(data):
    if not data.startswith(bytes.fromhex('D0CF11E0A1B11AE1')):
        raise CatalogError('wrong_file_type')
    try:
        import xlrd
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
        if book.nsheets != 1:
            raise CatalogError('kns_sheet_structure_changed')
        sheet = book.sheet_by_index(0)
        if sheet.nrows > 70_000 or sheet.ncols != 8:
            raise CatalogError('kns_dimensions_changed')
        headers = [str(value).strip() for value in sheet.row_values(11)]
        expected = ['Номенклатура', '+/-', 'Розн', 'При заказе через интернет', 'М.опт', 'Опт', 'Клуб', 'Валюта']
        if headers != expected:
            raise CatalogError('kns_header_changed')
        date_cell = str(sheet.cell_value(9, 0)).strip()
        stamp = _date_stamp(date_cell, seconds=False)
        output = []
        for index in range(13, sheet.nrows):
            cells = sheet.row_values(index)
            title = str(cells[0] or '').strip()
            category = _kns_category(title)
            if not category or re.search(r'\b(?:ноутбук|laptop|моноблок|сервер|готовый компьютер|nettop)\b', title, re.I):
                continue
            currency = str(cells[7] or '').strip().upper()
            # USD and blank-currency entries are retained out of the RUB offer catalogue.
            # No exchange rate or currency meaning is inferred from this sheet.
            if currency not in {'RUR', 'RUB'}:
                continue
            retail, online = cells[2], cells[3]
            chosen = online if isinstance(online, (int, float)) and online > 0 else retail
            if not isinstance(chosen, (int, float)) or chosen <= 0:
                continue
            price = _money(chosen)
            stable_id = hashlib.sha256(' '.join(title.casefold().split()).encode('utf-8')).hexdigest()[:24]
            url = 'https://www.kns.ru/search.html?s_word=' + quote(title, safe='')
            output.append((index + 1, {
                'external_product_id': stable_id,
                'sku': stable_id,
                'source_id': 'kns',
                'title': title,
                'category': category,
                'price': price,
                'currency': 'RUB',
                'availability': 'unknown',
                'source_updated_at': stamp,
                'product_url': url,
                'description': 'Поиск товара по названию в KNS; прайс не подтверждает наличие.',
            }))
            if len(output) > MAX_SELECTED_ROWS:
                raise CatalogError('selected_row_limit')
        book.release_resources()
        if not output:
            raise CatalogError('kns_no_ruble_pc_components')
        return output
    except CatalogError:
        raise
    except ImportError:
        raise CatalogError('xls_support_unavailable') from None
    except Exception:
        raise CatalogError('invalid_kns_xls') from None
