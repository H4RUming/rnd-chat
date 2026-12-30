"""HWPX 를 XML 로 직접 고치는 일 가운데 rhwp 명령줄이 못 하는 두 가지.

1. 표 안의 표(중첩 표) 칸 쓰기 — 엔진의 set-cell 은 본문 맨 위층 표만 다룬다. 양식의 신청서·요약서는 큰 틀 표의 칸 안에
   실제 입력 표가 들어 있는 일이 많다(예: 앵커 사업 지원신청서 첫 쪽).
2. 칸 문단의 내어쓰기 풀기 — 양식 칸에는 "- 내용" 꼴 안내문에 맞춘 내어쓰기(첫 줄 뒤 약 19mm 들여씀)가 걸려 있는 일이
   많다. 글머리표 없는 값을 넣으면 둘째 줄부터 들여써지고, 좁은 칸에서는 남는 폭이 없어 한 글자씩 세로로 떨어진다.

표 번호와 칸 좌표는 엔진의 export-tables 와 같게 맞춘다: 맨 위층 표는 구역 파일 순서대로 다른 표 안에 들지 않은 hp:tbl,
칸은 hp:cellAddr 의 (rowAddr, colAddr), 칸 안의 표는 그 칸에 바로 든 hp:tbl 을 문서 순서대로. 쓰기 전에 XML 에서 읽은 칸 글과
엔진이 읽은 칸 글이 같은지 대조하고, 다르면 쓰지 않는다(엉뚱한 칸에 쓰는 일을 막는다).
"""
from __future__ import annotations

import copy
import io
import re
import zipfile
from typing import Any

from lxml import etree

HP = 'http://www.hancom.co.kr/hwpml/2011/paragraph'
HH = 'http://www.hancom.co.kr/hwpml/2011/head'
HC = 'http://www.hancom.co.kr/hwpml/2011/core'
NS = {'hp': HP, 'hh': HH, 'hc': HC}
_DECLARATION = b'<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
_SECTION = re.compile(r'^Contents/section(\d+)\.xml$')
# 글머리표·번호로 시작하는 글은 양식의 내어쓰기가 제 역할을 하므로 그대로 둔다
_MARKER = re.compile(r'^\s*([-–·•∙○●◦□■▢▣◇◆※*>▶▷]|[①-⑳㉠-㉭]|\(?\d{1,2}[.)]|\(?[가-하][.)]|[ⅰ-ⅹⅠ-Ⅹ][.)])')


class HwpxError(ValueError):
    pass


def _q(prefix: str, name: str) -> str:
    return f'{{{NS[prefix]}}}{name}'


def _bare(text: str) -> str:
    return re.sub(r'\s+', '', text or '')


def numbered_nested(tables_raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """엔진의 export-tables 결과에서 칸 안의 표들을 꺼내 번호를 붙인다. 맨 위층 표 다음 번호부터, 부모 표 순서 → 칸 순서 →
    칸 안 순서로(안의 안도 같은 식으로 이어서). 각 항목: index, parent(부모 표 번호), path(맨 위층 표 번호, (행, 열, 칸 안 순번)…),
    rows, cols, cells(엔진 모양 그대로), inside(사람이 읽을 위치)."""
    found: list[dict[str, Any]] = []
    next_index = len(tables_raw)

    def walk(table: dict[str, Any], number: int, path: tuple) -> None:
        nonlocal next_index
        for cell in table.get('cells') or []:
            nested = cell.get('nested')
            if not isinstance(nested, list):
                continue
            for order, inner in enumerate(nested):
                if not isinstance(inner, dict):
                    continue
                row, col = int(cell.get('row', 0)), int(cell.get('col', 0))
                entry = {'index': next_index, 'parent': number, 'path': path + ((row, col, order),),
                         'rows': int(inner.get('rows', 0)), 'cols': int(inner.get('cols', 0)), 'cells': inner.get('cells') or [],
                         'inside': f'표 {number}의 r{row}c{col} 칸'}
                next_index += 1
                found.append(entry)
                walk(inner, entry['index'], entry['path'])

    for position, table in enumerate(tables_raw):
        if isinstance(table, dict):
            walk(table, int(table.get('index', position)), (int(table.get('index', position)),))
    return found


_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


class Package:
    """HWPX 묶음 하나. 고친 XML 만 다시 쓰고 나머지 항목은 바이트 그대로(순서·압축 방식까지) 둔다."""

    def __init__(self, data: bytes):
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(data))
            self.infos = self.zip.infolist()
            names = sorted((int(m.group(1)), info.filename) for info in self.infos if (m := _SECTION.match(info.filename)))
            self.sections = [(name, etree.fromstring(self.zip.read(name), parser=_PARSER)) for _, name in names]
            self.header = etree.fromstring(self.zip.read('Contents/header.xml'), parser=_PARSER)
        except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError) as exc:
            raise HwpxError('HWPX 문서의 XML 을 읽지 못했습니다') from exc
        self.changed: set[str] = set()
        self._plain_char: dict[str, str] = {}
        self._flat_para: dict[str, str] = {}

    def data(self) -> bytes:
        out = io.BytesIO()
        roots = dict(self.sections)
        roots['Contents/header.xml'] = self.header
        with zipfile.ZipFile(out, 'w') as target:
            for info in self.infos:
                if info.filename in self.changed:
                    body = _DECLARATION + etree.tostring(roots[info.filename], encoding='UTF-8', xml_declaration=False)      # 한컴이 쓰는 선언 모양 그대로
                else:
                    body = self.zip.read(info.filename)
                target.writestr(info, body, compress_type=info.compress_type)
        return out.getvalue()

    # ── 표 찾기 ──────────────────────────────────────────────────────────
    def top_tables(self) -> list[tuple[str, Any]]:
        found = []
        for name, root in self.sections:
            for tbl in root.iter(_q('hp', 'tbl')):
                if not tbl.xpath('ancestor::hp:tbl', namespaces=NS):
                    found.append((name, tbl))
        return found

    @staticmethod
    def cell(tbl: Any, row: int, col: int) -> Any | None:
        for tc in tbl.iterfind('hp:tr/hp:tc', NS):
            addr = tc.find('hp:cellAddr', NS)
            if addr is not None and int(addr.get('rowAddr', -1)) == row and int(addr.get('colAddr', -1)) == col:
                return tc
        return None

    @staticmethod
    def nested_in(tc: Any) -> list[Any]:
        """칸에 바로 든 표들(그 표 안의 표는 빼고), 문서 순서."""
        own = tc.xpath('ancestor::hp:tbl[1]', namespaces=NS)
        return [tbl for tbl in tc.iter(_q('hp', 'tbl')) if tbl.xpath('ancestor::hp:tbl[1]', namespaces=NS) != [] and
                tbl.xpath('ancestor::hp:tbl[1]', namespaces=NS)[0] is own[0]] if own else []

    def resolve(self, path: tuple) -> tuple[str, Any]:
        """(맨 위층 표 번호, (행, 열, 순번)…) → (구역 파일 이름, hp:tbl)."""
        tops = self.top_tables()
        if not path or path[0] >= len(tops):
            raise HwpxError('표를 찾지 못했습니다')
        name, tbl = tops[path[0]]
        for row, col, order in path[1:]:
            tc = self.cell(tbl, row, col)
            inner = self.nested_in(tc) if tc is not None else []
            if order >= len(inner):
                raise HwpxError('칸 안의 표를 찾지 못했습니다')
            tbl = inner[order]
        return name, tbl

    @staticmethod
    def text(tc: Any) -> str:
        """칸의 글(칸 안의 표에 든 글은 빼고 — 엔진의 export-tables 와 같게)."""
        sub = tc.find('hp:subList', NS)
        if sub is None:
            return ''
        lines = []
        for p in sub.iterfind('hp:p', NS):
            parts = []
            for t in p.iter(_q('hp', 't')):
                node, inside = t.getparent(), False
                while node is not None and node is not p:
                    if node.tag == _q('hp', 'tbl'):
                        inside = True
                        break
                    node = node.getparent()
                if not inside:
                    parts.append(t.text or '')
            lines.append(''.join(parts))
        return '\n'.join(lines)

    # ── 쓰기 ────────────────────────────────────────────────────────────
    def write(self, section: str, tc: Any, lines: list[str], keep_style: bool = False) -> str:
        """칸의 글을 lines 로 바꾼다(한 줄 = 한 문단). 칸 안에 표·그림 같은 개체가 있으면 거절한다. 돌려주는 것: 옛 글."""
        sub = tc.find('hp:subList', NS)
        paragraphs = sub.findall('hp:p', NS) if sub is not None else []
        if not paragraphs:
            raise HwpxError('칸에 문단이 없어 쓸 수 없습니다')
        for p in paragraphs:
            for run in p.iterfind('hp:run', NS):
                if any(etree.QName(child).localname not in ('t',) for child in run):
                    raise HwpxError('칸 안에 표나 그림 같은 개체가 있어 칸째 바꿀 수 없습니다. 그 안의 표를 고치거나 replace_text 를 쓰세요')
        old = self.text(tc)
        first = paragraphs[0]
        runs = first.findall('hp:run', NS)
        char = runs[0].get('charPrIDRef', '0') if runs else '0'
        if not keep_style:
            char = self.plain_char(char)
        for p in paragraphs[1:]:
            sub.remove(p)
        template = copy.deepcopy(first)
        for child in list(template):
            template.remove(child)
        position = list(sub).index(first)
        sub.remove(first)
        for offset, line in enumerate(lines or ['']):
            p = copy.deepcopy(template)
            run = etree.SubElement(p, _q('hp', 'run'))
            run.set('charPrIDRef', char)
            if line:
                etree.SubElement(run, _q('hp', 't')).text = line
            sub.insert(position + offset, p)                 # 줄 배치(linesegarray)는 넣지 않는다 — 읽는 쪽이 다시 계산한다
        self.changed.add(section)
        return old

    def unindent(self, section: str, tc: Any, text: str) -> bool:
        """글머리표 없이 시작하는 값이 들어간 칸의 내어쓰기를 푼다. 바꿨으면 True."""
        if not text.strip() or _MARKER.match(text):
            return False
        sub = tc.find('hp:subList', NS)
        changed = False
        for p in (sub.findall('hp:p', NS) if sub is not None else []):
            flat = self.flat_para(p.get('paraPrIDRef', '0'))
            if flat != p.get('paraPrIDRef', '0'):
                p.set('paraPrIDRef', flat)
                changed = True
        if changed:
            self.changed.add(section)
        return changed

    # ── 모양 정의(header.xml) ─────────────────────────────────────────────
    def _clone(self, kind: str, source: str, change) -> str:
        """header 의 charPr·paraPr 하나를 복제해 change 로 고치고 새 번호를 돌려준다. 고칠 것이 없으면 원래 번호."""
        group = self.header.find(f'.//hh:{kind}Properties', NS)
        found = next((item for item in group.iterfind(f'hh:{kind}Pr', NS) if item.get('id') == source), None) if group is not None else None
        if found is None:
            return source
        clone = copy.deepcopy(found)
        if not change(clone):
            return source
        new_id = str(max(int(item.get('id', 0)) for item in group) + 1)
        clone.set('id', new_id)
        group.append(clone)
        group.set('itemCnt', str(len(group)))
        self.changed.add('Contents/header.xml')
        return new_id

    def plain_char(self, source: str) -> str:
        """안내문 글자 모양(파란 글씨·기울임)을 검정·바로 선 글씨로. 엔진의 set-cell 기본 동작과 같다."""
        if source not in self._plain_char:
            def change(char: Any) -> bool:
                touched = False
                if (char.get('textColor') or '#000000').upper() != '#000000':
                    char.set('textColor', '#000000')
                    touched = True
                for italic in char.findall('hh:italic', NS):
                    char.remove(italic)
                    touched = True
                return touched
            self._plain_char[source] = self._clone('char', source, change)
        return self._plain_char[source]

    def flat_para(self, source: str) -> str:
        """내어쓰기(첫 줄 들여쓰기 값이 음수)를 0 으로 한 문단 모양."""
        if source not in self._flat_para:
            def change(para: Any) -> bool:
                touched = False
                for intent in para.iter(_q('hc', 'intent')):
                    if int(intent.get('value', '0') or 0) < 0:
                        intent.set('value', '0')
                        touched = True
                return touched
            self._flat_para[source] = self._clone('para', source, change)
        return self._flat_para[source]


def check(tbl: Any, cells: list[dict[str, Any]]) -> None:
    """XML 표의 칸 글이 엔진이 읽은 칸 글과 같은지 대조한다. 다르면 HwpxError."""
    for cell in cells:
        tc = Package.cell(tbl, int(cell.get('row', 0)), int(cell.get('col', 0)))
        if tc is None or _bare(Package.text(tc)) != _bare(str(cell.get('text') or '')):
            raise HwpxError('문서의 표 구조를 확실히 맞추지 못해 이 칸은 쓰지 않았습니다')
