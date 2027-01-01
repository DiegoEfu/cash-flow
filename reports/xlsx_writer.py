"""
Pure-Python OOXML (.xlsx) workbook generator with zero external dependencies.
Supports multiple worksheets, styled headers, number formats, column widths,
frozen panes, auto-filters, and Excel SUM formulas.
"""
from io import BytesIO
import re
import zipfile
from xml.sax.saxutils import escape

_INVALID_XML_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def _xml_text(val) -> str:
    s = '' if val is None else str(val)
    s = _INVALID_XML_RE.sub('', s)
    return escape(s)


def _col_letter(idx: int) -> str:
    """Converts 1-based column index to Excel column letter (1 -> A, 27 -> AA)."""
    out = ''
    n = idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


class SimpleXlsxBuilder:
    """
    Minimalist XLSX builder producing valid Office Open XML workbooks.

    Style indices (defined in _styles_xml):
      0: Default text
      1: Title (bold 14pt white on slate-navy)
      2: Subtitle / meta (italic gray 10pt)
      3: Table header (bold white on dark blue #1E3A5F, centered)
      4: Body text (left, thin border)
      5: Body text alt row (light tint, thin border)
      6: Body number 0.00 (right, thin border)
      7: Body number 0.00 alt row
      8: Body rate 0.000000 (right, thin border)
      9: Body rate 0.000000 alt row
     10: Body integer (center, thin border)
     11: Body integer alt row
     12: Total label (bold, light slate fill, top/bottom border)
     13: Total number 0.00 (bold, light slate fill, top/bottom border)
     14: Section header (bold 11pt dark blue, soft blue fill)
     15: Body income number 0.00 (green text)
     16: Body expense number 0.00 (red text)
     17: Body centered text
     18: Body centered text alt row
    """

    def __init__(self):
        self.sheets = []

    def add_sheet(self, name: str, rows: list, col_widths: list = None,
                  freeze_row: int = 0, autofilter_range: str = None,
                  merges: list = None):
        """
        rows: list of row dicts or list of cell tuples:
          Each cell is (value, style_idx, cell_type) where cell_type in ('str', 'num', 'formula').
          If cell is None, it is skipped.
        """
        clean_name = re.sub(r'[\\/*?:\[\]]', ' ', name)[:31].strip() or 'Sheet'
        self.sheets.append({
            'name': clean_name,
            'rows': rows,
            'col_widths': col_widths or [],
            'freeze_row': freeze_row,
            'autofilter_range': autofilter_range,
            'merges': merges or [],
        })

    def _styles_xml(self) -> str:
        return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <numFmts count="2">
    <numFmt numFmtId="164" formatCode="#,##0.00"/>
    <numFmt numFmtId="165" formatCode="0.000000"/>
  </numFmts>
  <fonts count="8">
    <font><sz val="10"/><name val="Calibri"/><color rgb="FF1F2937"/></font>
    <font><b/><sz val="14"/><name val="Calibri"/><color rgb="FFFFFFFF"/></font>
    <font><i/><sz val="9"/><name val="Calibri"/><color rgb="FF4B5563"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/><color rgb="FFFFFFFF"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/><color rgb="FF0F172A"/></font>
    <font><b/><sz val="11"/><name val="Calibri"/><color rgb="FF1E3A5F"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/><color rgb="FF15803D"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/><color rgb="FFB91C1C"/></font>
  </fonts>
  <fills count="7">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF0F172A"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF1E3A5F"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF3F6FA"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFE2E8F0"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFDBEAFE"/></patternFill></fill>
  </fills>
  <borders count="3">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFD1D5DB"/></left>
      <right style="thin"><color rgb="FFD1D5DB"/></right>
      <top style="thin"><color rgb="FFD1D5DB"/></top>
      <bottom style="thin"><color rgb="FFD1D5DB"/></bottom>
      <diagonal/>
    </border>
    <border>
      <left style="thin"><color rgb="FF94A3B8"/></left>
      <right style="thin"><color rgb="FF94A3B8"/></right>
      <top style="medium"><color rgb="FF1E3A5F"/></top>
      <bottom style="double"><color rgb="FF1E3A5F"/></bottom>
      <diagonal/>
    </border>
  </borders>
  <cellStyleXfs count="1">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
  </cellStyleXfs>
  <cellXfs count="19">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment horizontal="left" vertical="center" indent="1"/></xf>
    <xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment horizontal="left" vertical="center" indent="1"/></xf>
    <xf numFmtId="0" fontId="3" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="4" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="165" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="165" fontId="0" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="4" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>
    <xf numFmtId="0" fontId="4" fillId="5" borderId="2" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="164" fontId="4" fillId="5" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="5" fillId="6" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="164" fontId="6" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="7" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="4" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>
  </cellXfs>
</styleSheet>'''

    def _sheet_xml(self, sheet: dict) -> str:
        parts = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        ]

        if sheet['freeze_row'] > 0:
            parts.append(
                '<sheetViews><sheetView workbookViewId="0">'
                f'<pane ySplit="{sheet["freeze_row"]}" topLeftCell="A{sheet["freeze_row"] + 1}" '
                'activePane="bottomLeft" state="frozen"/>'
                '</sheetView></sheetViews>'
            )
        else:
            parts.append('<sheetViews><sheetView workbookViewId="0"/></sheetViews>')

        if sheet['col_widths']:
            parts.append('<cols>')
            for i, w in enumerate(sheet['col_widths'], start=1):
                parts.append(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>')
            parts.append('</cols>')

        parts.append('<sheetData>')
        for r_idx, row in enumerate(sheet['rows'], start=1):
            if isinstance(row, dict):
                cells = row.get('cells', [])
                height = row.get('height')
            else:
                cells = row
                height = None

            row_attr = f'r="{r_idx}"'
            if height:
                row_attr += f' ht="{height}" customHeight="1"'
            parts.append(f'<row {row_attr}>')

            for c_idx, cell in enumerate(cells, start=1):
                if cell is None:
                    continue
                val, style, ctype = cell
                ref = f'{_col_letter(c_idx)}{r_idx}'
                if ctype == 'num' and val is not None and val != '':
                    parts.append(f'<c r="{ref}" s="{style}"><v>{float(val):.6f}</v></c>' if style in (8, 9)
                                 else f'<c r="{ref}" s="{style}"><v>{val}</v></c>')
                elif ctype == 'formula':
                    parts.append(f'<c r="{ref}" s="{style}"><f>{_xml_text(val)}</f></c>')
                else:
                    parts.append(
                        f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{_xml_text(val)}</t></is></c>'
                    )
            parts.append('</row>')
        parts.append('</sheetData>')

        if sheet['autofilter_range']:
            parts.append(f'<autoFilter ref="{sheet["autofilter_range"]}"/>')

        if sheet['merges']:
            parts.append(f'<mergeCells count="{len(sheet["merges"])}">')
            for rng in sheet['merges']:
                parts.append(f'<mergeCell ref="{rng}"/>')
            parts.append('</mergeCells>')

        parts.append('</worksheet>')
        return ''.join(parts)

    def to_bytes(self) -> bytes:
        buf = BytesIO()
        n = len(self.sheets)

        content_types = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
            '<Default Extension="xml" ContentType="application/xml"/>',
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        ]
        for i in range(1, n + 1):
            content_types.append(
                f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
        content_types.append('</Types>')

        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'
        )

        wb_sheets = ''.join(
            f'<sheet name="{_xml_text(s["name"])}" sheetId="{i}" r:id="rId{i}"/>'
            for i, s in enumerate(self.sheets, start=1)
        )
        workbook_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{wb_sheets}</sheets></workbook>'
        )

        wb_rels_items = [
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, n + 1)
        ]
        wb_rels_items.append(
            f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        )
        wb_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + ''.join(wb_rels_items)
            + '</Relationships>'
        )

        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('[Content_Types].xml', ''.join(content_types))
            zf.writestr('_rels/.rels', root_rels)
            zf.writestr('xl/workbook.xml', workbook_xml)
            zf.writestr('xl/_rels/workbook.xml.rels', wb_rels_xml)
            zf.writestr('xl/styles.xml', self._styles_xml())
            for i, s in enumerate(self.sheets, start=1):
                zf.writestr(f'xl/worksheets/sheet{i}.xml', self._sheet_xml(s))

        return buf.getvalue()
