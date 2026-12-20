"""Small, dependency-free XLSX reader/writer for ChronosAI import templates."""
from __future__ import annotations

from io import BytesIO
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile
from xml.sax.saxutils import escape

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

HEADERS = {
    "Groups": ["code*", "department*", "program*", "year*", "section", "students*"],
    "Rooms": ["id*", "name*", "room_type*", "capacity*", "building", "department", "accessible"],
    "Faculty": ["id*", "name*", "max_hours_week*", "unavailable", "preferred"],
    "Allocations": ["course_code*", "course_name*", "cohort*", "instructor_id*", "allocation_type*", "hours*", "block_size", "accessible_room"],
    "Configuration": ["lunch_time*"],
}

OPTIONAL_HEADERS = {
    "Allocations": ["room_type"],
}

SAMPLES = {
    "Groups": [["CSE-S3-A", "CSE", "B.Tech", "3rd Year", "A", 60]],
    "Rooms": [["LH1", "Lecture Hall 1", "LECTURE", 80, "A", "CSE", "TRUE"], ["LAB1", "Computing Lab", "LAB", 40, "B", "CSE", "TRUE"]],
    "Faculty": [["T1", "Dr. Sharma", 18, "Wed-2", "Mon-1, Tue-1"]],
    "Allocations": [["CS301", "Data Structures", "CSE-S3-A", "T1", "CLASS", 3, 1, "FALSE"]],
    "Configuration": [["13:00"]],
}

_SLOT_RE = re.compile(r"^(mon|tue|wed|thu|fri)[a-z]*[\s\-_:]*([1-8])$", re.IGNORECASE)


def normalize_slot(value: str) -> str:
    m = _SLOT_RE.match(value.strip())
    if not m:
        return value.strip()
    day = m.group(1)[0].upper() + m.group(1)[1:3].lower()
    return f"{day}-{m.group(2)}"


def _col(n):
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _col_index(col_letters: str) -> int:
    idx = 0
    for ch in col_letters.upper():
        idx = idx * 26 + (ord(ch) - 64)
    return idx


def _sheet_xml(rows):
    xml = []
    for r, values in enumerate(rows, 1):
        cells = []
        for c, value in enumerate(values, 1):
            if value is None:
                continue
            ref = f"{_col(c)}{r}"
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>')
        xml.append(f'<row r="{r}">{"".join(cells)}</row>')
    return '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + ''.join(xml) + '</sheetData></worksheet>'


def build_template(samples=None, extra_headers=None):
    """Return a valid Excel template containing every accepted import field."""
    src_samples = samples if samples is not None else SAMPLES
    extra = extra_headers or {}
    sheets = []
    for name in HEADERS:
        hdr = list(HEADERS[name]) + list(extra.get(name, []))
        sheets.append((name, [hdr] + src_samples[name]))
    instructions = [["ChronosAI Excel import instructions"], ["Fields marked * are mandatory."], ["Use one row per record. Delete sample rows before importing your own data."], ["room_type: LECTURE, CLASSROOM, or LAB."], ["allocation_type: CLASS, TUTORIAL, or LAB."], ["Unavailable/preferred slots use Mon-1, Tue-2 format separated by commas."], ["lunch_time is a 24-hour time on the hour from 09:00 through 16:00."]]
    sheets.append(("Instructions", instructions))
    content = ["<?xml version=\"1.0\" encoding=\"UTF-8\"?><Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/xl/workbook.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/>"]
    for i in range(1, len(sheets)+1): content.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
    content.append('</Types>')
    rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    wb_rels = ['<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    wb_sheets = []
    for i, (name, _) in enumerate(sheets, 1):
        wb_sheets.append(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>')
        wb_rels.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
    wb_rels.append('</Relationships>')
    wb = '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + ''.join(wb_sheets) + '</sheets></workbook>'
    out = BytesIO()
    with ZipFile(out, 'w', ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ''.join(content)); z.writestr('_rels/.rels', rels)
        z.writestr('xl/workbook.xml', wb); z.writestr('xl/_rels/workbook.xml.rels', ''.join(wb_rels))
        for i, (_, rows) in enumerate(sheets, 1): z.writestr(f'xl/worksheets/sheet{i}.xml', _sheet_xml(rows))
    return out.getvalue()


def _text(cell, shared):
    kind = cell.get('t')
    value = cell.findtext(NS + 'v', '')
    if kind == 's':
        return shared[int(value)] if value else ''
    if kind == 'b':
        return 'TRUE' if value.strip() in ('1', 'true', 'TRUE') else 'FALSE'
    if kind == 'inlineStr':
        return ''.join(cell.itertext())
    return value


def _rows(z, name, shared):
    root = ET.fromstring(z.read(name))
    result = []
    for row in root.findall('.//' + NS + 'row'):
        values = {}
        for cell in row.findall(NS + 'c'):
            col = ''.join(ch for ch in cell.get('r', '') if ch.isalpha())
            if col:
                values[_col_index(col)] = _text(cell, shared).strip()
        max_col = max(values.keys(), default=0)
        result.append([values.get(i, '') for i in range(1, max_col + 1)])
    return result


def _normalize_target(target: str) -> str:
    cleaned = target.lstrip('/')
    if cleaned.startswith('xl/'):
        return cleaned
    return 'xl/' + cleaned


def parse_upload(blob):
    """Validate and convert a template-compatible XLSX into the manual input payload."""
    try:
        z = ZipFile(BytesIO(blob))
    except Exception as exc:
        raise ValueError('Upload a valid .xlsx file.') from exc
    try:
        shared = []
        if 'xl/sharedStrings.xml' in z.namelist():
            shared = [''.join(x.itertext()) for x in ET.fromstring(z.read('xl/sharedStrings.xml')).findall(NS + 'si')]
        wb = ET.fromstring(z.read('xl/workbook.xml'))
        rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        targets = {r.get('Id'): _normalize_target(r.get('Target') or '') for r in rels.findall(REL + 'Relationship')}
        sheets = {s.get('name'): _rows(z, targets[s.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')], shared) for s in wb.findall('.//' + NS + 'sheet')}
    except Exception as exc:
        raise ValueError('The workbook structure could not be read.') from exc
    errors = []
    records = {}
    for sheet, headers in HEADERS.items():
        rows = sheets.get(sheet)
        if not rows:
            errors.append(f'Missing required sheet: {sheet}.')
            continue
        actual = [h.strip().lower() for h in rows[0]]
        if actual[:len(headers)] != headers:
            errors.append(f'{sheet}: expected columns: {", ".join(headers)}.')
            continue
        opt_headers = [h for h in actual[len(headers):] if h in OPTIONAL_HEADERS.get(sheet, [])]
        full_headers = list(headers) + [h for h in actual[len(headers):]]
        records[sheet] = [
            dict(zip(full_headers, row + [''] * max(0, len(full_headers) - len(row))))
            for row in rows[1:]
            if any(v.strip() for v in row)
        ]
    if errors:
        raise ValueError(' '.join(errors))

    def required(sheet):
        for n, row in enumerate(records[sheet], 2):
            missing = [h for h in HEADERS[sheet] if h.endswith('*') and not row.get(h, '').strip()]
            if missing:
                errors.append(f'{sheet} row {n}: missing {", ".join(missing)}.')

    for sheet in HEADERS:
        required(sheet)

    def num(value, label, minimum=1):
        s = str(value).strip()
        try:
            f = float(s)
        except ValueError:
            errors.append(f'{label} must be a whole number.')
            return 0
        if not f.is_integer():
            errors.append(f'{label} must be a whole number (got {s}).')
            return 0
        iv = int(f)
        if iv < minimum:
            errors.append(f'{label} must be at least {minimum} (got {iv}).')
        return iv

    groups = []
    rooms = []
    faculty = []
    allocations = []
    for r in records['Groups']:
        groups.append({
            'code': r['code*'],
            'department': r['department*'],
            'program': r['program*'],
            'year': r['year*'],
            'section': r['section'],
            'students': num(r['students*'], f"Group {r['code*']} students"),
        })
    for r in records['Rooms']:
        typ = r['room_type*'].upper()
        if typ not in ('LECTURE', 'CLASSROOM', 'LAB'):
            errors.append(f"Room {r['id*']}: room_type must be LECTURE, CLASSROOM, or LAB.")
        acc_raw = r['accessible'].strip().upper()
        rooms.append({
            'id': r['id*'],
            'name': r['name*'],
            'room_type': typ,
            'capacity': num(r['capacity*'], f"Room {r['id*']} capacity"),
            'building': r['building'] or 'Main',
            'department': r['department'] or 'General',
            'accessible': acc_raw not in ('FALSE', '0', 'NO'),
        })
    for r in records['Faculty']:
        faculty.append({
            'id': r['id*'],
            'name': r['name*'],
            'max_hours_week': num(r['max_hours_week*'], f"Faculty {r['id*']} max_hours_week"),
            'unavailable': [normalize_slot(x) for x in r['unavailable'].split(',') if x.strip()],
            'preferred': [normalize_slot(x) for x in r['preferred'].split(',') if x.strip()],
        })
    group_ids = {x['code'] for x in groups}
    faculty_ids = {x['id'] for x in faculty}
    for label, values, expected in (
        ("group code", group_ids, len(groups)),
        ("room ID", {x['id'] for x in rooms}, len(rooms)),
        ("faculty ID", faculty_ids, len(faculty)),
    ):
        if len(values) != expected:
            errors.append(f"Duplicate {label} values are not allowed.")
    seen_allocs = set()
    for r in records['Allocations']:
        typ = r['allocation_type*'].upper()
        if typ not in ('CLASS', 'TUTORIAL', 'LAB'):
            errors.append(f"Allocation {r['course_code*']}: allocation_type must be CLASS, TUTORIAL, or LAB.")
        if r['cohort*'] not in group_ids:
            errors.append(f"Allocation {r['course_code*']}: unknown cohort {r['cohort*']}.")
        if r['instructor_id*'] not in faculty_ids:
            errors.append(f"Allocation {r['course_code*']}: unknown instructor {r['instructor_id*']}.")
        hours = num(r['hours*'], f"Allocation {r['course_code*']} hours")
        block_size = num(r['block_size'] or ('2' if typ == 'LAB' else '1'), f"Allocation {r['course_code*']} block_size")
        if hours > 0 and block_size > 0:
            if block_size > hours:
                errors.append(f"Allocation {r['course_code*']}: block_size ({block_size}) cannot exceed hours ({hours}).")
            elif hours % block_size != 0:
                errors.append(f"Allocation {r['course_code*']}: hours ({hours}) must be divisible by block_size ({block_size}).")
        explicit_rt = r.get('room_type', '').strip().upper()
        if explicit_rt and explicit_rt not in ('LECTURE', 'CLASSROOM', 'LAB'):
            errors.append(f"Allocation {r['course_code*']}: room_type must be LECTURE, CLASSROOM, or LAB.")
        default_rt = 'LAB' if typ == 'LAB' else ('CLASSROOM' if typ == 'TUTORIAL' else 'LECTURE')
        room_type = explicit_rt or default_rt
        course_full = f"{r['course_code*']} {r['course_name*']}"
        identity = (course_full.strip().lower(), r['cohort*'].strip().lower(), typ)
        if identity in seen_allocs:
            errors.append(f"Duplicate allocation for {course_full} ({r['cohort*']}, {typ}).")
        seen_allocs.add(identity)
        acc_room_raw = r['accessible_room'].strip().upper()
        allocations.append({
            'id': f"{r['cohort*']}-{r['course_code*']}-{typ}",
            'course': course_full,
            'cohort': r['cohort*'],
            'instructor': r['instructor_id*'],
            'students': next((x['students'] for x in groups if x['code'] == r['cohort*']), 0),
            'hours': hours,
            'block_size': block_size,
            'room_type': room_type,
            'accessible_room': acc_room_raw in ('TRUE', '1', 'YES'),
            'allocation_type': typ,
        })
    lunch = records['Configuration'][0]['lunch_time*'] if records['Configuration'] else ''
    if not re.match(r'^(09|10|11|12|13|14|15|16):00$', lunch):
        errors.append('Configuration lunch_time must be on the hour from 09:00 through 16:00 (for example 13:00).')
    if errors:
        raise ValueError(' '.join(errors))
    return {'class_groups': groups, 'rooms': rooms, 'instructors': faculty, 'requirements': allocations, 'config': {'lunch_time': lunch}}
