"""Excel export for the staff course analytics page."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from django.db.models import Count
from django.utils import timezone
from django.utils.dates import WEEKDAYS
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext

REPORT_PERIOD_LABELS = {
    "week": gettext_lazy("Current week"),
    "month": gettext_lazy("Current month"),
    "half_year": gettext_lazy("Current half-year"),
}

TABLE_HEADER_ROW = 8
FIRST_DATA_ROW = TABLE_HEADER_ROW + 1
CHART_HEADER_ROW = 4
CHART_TOP_LIMIT = 10

# Cell style indexes, see _styles_xml().
S_TITLE = 1
S_PERIOD = 2
S_META = 3
S_KPI_LABEL = 4
S_KPI_VALUE = 5
S_HEADER = 6
S_TEXT = 7
S_TEXT_ALT = 8
S_NUMBER = 9
S_NUMBER_ALT = 10
S_TOTAL_LABEL = 11
S_TOTAL_NUMBER = 12
S_EMPTY = 13
S_CENTER = 14
S_CENTER_ALT = 15


@dataclass(frozen=True)
class ReportPeriod:
    """Inclusive report start (Monday / 1st day, 00:00) and the current moment."""

    key: str
    title: str
    start: datetime
    end: datetime

    @property
    def is_single_day(self):
        return self.start.date() == self.end.date()

    @property
    def short_label(self):
        """Compact range for the period selector, e.g. 23.11 – 27.11.2026."""
        if self.is_single_day:
            return f"{self.end:%d.%m.%Y}"
        return f"{self.start:%d.%m} – {self.end:%d.%m.%Y}"

    @property
    def date_label(self):
        """Readable range with weekdays, e.g. 23.11.2026 (Monday) – 27.11.2026 (Friday, today)."""
        today = _("{weekday}, today").format(weekday=WEEKDAYS[self.end.weekday()])
        end_label = f"{self.end:%d.%m.%Y} ({today})"
        if self.is_single_day:
            return end_label
        start_label = f"{self.start:%d.%m.%Y} ({WEEKDAYS[self.start.weekday()]})"
        return f"{start_label} – {end_label}"

    @property
    def filename_label(self):
        return f"{self.start:%Y-%m-%d}_{self.end:%Y-%m-%d}"


def get_report_period(period_key, now=None):
    """
    Return the current calendar week, month, or half-year up to now.

    The week always starts on Monday: on Friday the report covers Monday–Friday,
    and on Monday it covers only that Monday. The month starts on its first day.
    """
    if period_key not in REPORT_PERIOD_LABELS:
        raise ValueError("Unsupported report period")

    now = timezone.localtime(now or timezone.now())
    if period_key == "week":
        start_date = now.date() - timedelta(days=now.weekday())
    elif period_key == "month":
        start_date = now.date().replace(day=1)
    else:
        start_date = now.date().replace(month=1 if now.month <= 6 else 7, day=1)

    start = now.replace(
        year=start_date.year,
        month=start_date.month,
        day=start_date.day,
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    return ReportPeriod(period_key, str(REPORT_PERIOD_LABELS[period_key]), start, now)


def get_report_period_choices(now=None):
    """(key, label) pairs for the period selector, labels include the actual dates."""
    choices = []
    for key in REPORT_PERIOD_LABELS:
        period = get_report_period(key, now)
        choices.append((key, f"{period.title} · {period.short_label}"))
    return choices


def _course_year_start(period):
    return period.end.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)


def _format_course_date(value):
    if value is None:
        return ""
    if timezone.is_aware(value):
        value = timezone.localtime(value)
    return value.strftime("%d.%m.%Y")


def get_report_rows(period):
    """Build course rows using the selected activity period and year-start cutoff."""
    # Import locally so the standalone workbook builder remains easy to test.
    from common.djangoapps.student.models import CourseEnrollment
    from lms.djangoapps.certificates.data import CertificateStatuses
    from lms.djangoapps.certificates.models import GeneratedCertificate
    from openedx.core.djangoapps.content.course_overviews.models import CourseOverview

    courses = list(
        CourseOverview.objects.filter(start__gte=_course_year_start(period)).order_by("id")
    )
    if not courses:
        return []

    course_ids = [course.id for course in courses]
    enrollment_rows = (
        CourseEnrollment.objects.filter(
            course_id__in=course_ids,
            is_active=True,
            created__gte=period.start,
            created__lte=period.end,
        )
        .values("course_id")
        .annotate(active_users=Count("user_id", distinct=True))
    )
    enrollment_by_course = {
        str(row["course_id"]): row["active_users"] for row in enrollment_rows
    }

    certificate_rows = (
        GeneratedCertificate.objects.filter(
            course_id__in=course_ids,
            status=CertificateStatuses.downloadable,
            created_date__gte=period.start,
            created_date__lte=period.end,
        )
        .values("course_id")
        .annotate(finished_students=Count("user_id", distinct=True))
    )
    certificates_by_course = {
        str(row["course_id"]): row["finished_students"] for row in certificate_rows
    }

    report_rows = []
    for course in courses:
        course_id = str(course.id)
        course_dates = " – ".join(
            value
            for value in (
                _format_course_date(course.start),
                _format_course_date(course.end),
            )
            if value
        )
        report_rows.append(
            {
                "course_id": course_id,
                "course_name": course.display_name or course_id,
                "course_period": course_dates,
                "active_users": enrollment_by_course.get(course_id, 0),
                "finished_students": certificates_by_course.get(course_id, 0),
            }
        )

    return sorted(report_rows, key=lambda row: row["course_id"].casefold())


# --------------------------------------------------------------------------- XML helpers


def _column_name(index):
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _xml_text(value, max_length=32767):
    """Escape text and remove characters forbidden by the XML 1.0 spec."""
    cleaned = "".join(
        character
        for character in str(value)[:max_length]
        if character in "\t\n\r"
        or 0x20 <= ord(character) <= 0xD7FF
        or 0xE000 <= ord(character) <= 0xFFFD
    )
    return escape(cleaned, {'"': "&quot;"})


def _sheet_name(value):
    """Excel sheet names: max 31 characters, without []:*?/\\."""
    cleaned = "".join(ch for ch in str(value) if ch not in "[]:*?/\\").strip("'")
    return cleaned[:31] or "Sheet"


def _sheet_ref(sheet_name):
    return "'" + sheet_name.replace("'", "''") + "'"


def _text_cell(reference, value, style):
    text = _xml_text(value)
    preserve = ' xml:space="preserve"' if text != text.strip() else ""
    return f'<c r="{reference}" s="{style}" t="inlineStr"><is><t{preserve}>{text}</t></is></c>'


def _number_cell(reference, value, style):
    return f'<c r="{reference}" s="{style}"><v>{int(value)}</v></c>'


def _formula_cell(reference, formula, cached_value, style):
    return (
        f'<c r="{reference}" s="{style}"><f>{escape(formula)}</f>'
        f"<v>{int(cached_value)}</v></c>"
    )


def _blank_cell(reference, style):
    return f'<c r="{reference}" s="{style}"/>'


def _row(index, cells, height=None):
    height_attr = f' ht="{height}" customHeight="1"' if height else ""
    return f'<row r="{index}"{height_attr}>{"".join(cells)}</row>'


def _merged_text_row(row_index, text, style, last_column, height=None):
    """A text cell spanning A..last_column; blank cells keep the fill/border styled."""
    cells = [_text_cell(f"A{row_index}", text, style)]
    for column in range(2, last_column + 1):
        cells.append(_blank_cell(f"{_column_name(column)}{row_index}", style))
    return _row(row_index, cells, height)


def _merge_xml(merge_refs):
    if not merge_refs:
        return ""
    cells = "".join(f'<mergeCell ref="{ref}"/>' for ref in merge_refs)
    return f'<mergeCells count="{len(merge_refs)}">{cells}</mergeCells>'


def _header_block(title, period, generated_at, last_column, meta_height=30):
    """Title, period and generation rows shared by both worksheets (rows 1–3)."""
    last = _column_name(last_column)
    period_line = _("Period: {period}, {dates}").format(
        period=period.title, dates=period.date_label
    )
    meta_line = _(
        "Generated: {generated_at}. Registrations and completions are counted within "
        "the period; courses starting on or after {year_start} are included."
    ).format(
        generated_at=f"{generated_at:%d.%m.%Y %H:%M}",
        year_start=f"{_course_year_start(period):%d.%m.%Y}",
    )
    rows = [
        _merged_text_row(1, title, S_TITLE, last_column, 34),
        _merged_text_row(2, period_line, S_PERIOD, last_column, 24),
        _merged_text_row(3, meta_line, S_META, last_column, meta_height),
    ]
    merges = [f"A1:{last}1", f"A2:{last}2", f"A3:{last}3"]
    return rows, merges


# --------------------------------------------------------------------------- worksheets


def _report_sheet(rows, period, generated_at):
    """Sheet 1: header, KPI cards, course table and totals."""
    last_column = 6
    row_xml, merges = _header_block(
        _("Course analytics report"), period, generated_at, last_column
    )

    first, last = FIRST_DATA_ROW, FIRST_DATA_ROW + len(rows) - 1
    total_registered = sum(row["active_users"] for row in rows)
    total_completed = sum(row["finished_students"] for row in rows)
    active_courses = sum(
        1 for row in rows if row["active_users"] or row["finished_students"]
    )

    # KPI cards (rows 5–6): A:B | C | D | E:F
    kpis = (
        ("A", "B", _("Courses"), f"COUNTA(B{first}:B{last})", len(rows)),
        (
            "C",
            "C",
            _("Courses with activity"),
            f'SUMPRODUCT(--((E{first}:E{last}+F{first}:F{last})>0))',
            active_courses,
        ),
        ("D", "D", _("Registered"), f"SUM(E{first}:E{last})", total_registered),
        ("E", "F", pgettext("course analytics report", "Completed"), f"SUM(F{first}:F{last})", total_completed),
    )
    label_cells, value_cells = [], []
    for start_col, end_col, label, formula, value in kpis:
        label_cells.append(_text_cell(f"{start_col}5", label, S_KPI_LABEL))
        if rows:
            value_cells.append(_formula_cell(f"{start_col}6", formula, value, S_KPI_VALUE))
        else:
            value_cells.append(_number_cell(f"{start_col}6", 0, S_KPI_VALUE))
        if start_col != end_col:
            label_cells.append(_blank_cell(f"{end_col}5", S_KPI_LABEL))
            value_cells.append(_blank_cell(f"{end_col}6", S_KPI_VALUE))
            merges += [f"{start_col}5:{end_col}5", f"{start_col}6:{end_col}6"]
    row_xml.append(_row(5, label_cells, 22))
    row_xml.append(_row(6, value_cells, 36))

    headers = (
        pgettext("course analytics report", "No."),
        _("Course code"),
        _("Course name"),
        _("Course dates"),
        _("Registered"),
        pgettext("course analytics report", "Completed"),
    )
    row_xml.append(
        _row(
            TABLE_HEADER_ROW,
            [
                _text_cell(f"{_column_name(index)}{TABLE_HEADER_ROW}", header, S_HEADER)
                for index, header in enumerate(headers, 1)
            ],
            30,
        )
    )

    for position, row in enumerate(rows, 1):
        row_index = TABLE_HEADER_ROW + position
        alt = position % 2 == 0
        text_style = S_TEXT_ALT if alt else S_TEXT
        number_style = S_NUMBER_ALT if alt else S_NUMBER
        center_style = S_CENTER_ALT if alt else S_CENTER
        row_xml.append(
            _row(
                row_index,
                [
                    _number_cell(f"A{row_index}", position, center_style),
                    _text_cell(f"B{row_index}", row["course_id"], text_style),
                    _text_cell(f"C{row_index}", row["course_name"], text_style),
                    _text_cell(f"D{row_index}", row["course_period"], center_style),
                    _number_cell(f"E{row_index}", row["active_users"], number_style),
                    _number_cell(f"F{row_index}", row["finished_students"], number_style),
                ],
                21,
            )
        )

    if rows:
        total_row = last + 1
        row_xml.append(
            _row(
                total_row,
                [
                    _text_cell(f"A{total_row}", _("Total"), S_TOTAL_LABEL),
                    _blank_cell(f"B{total_row}", S_TOTAL_LABEL),
                    _blank_cell(f"C{total_row}", S_TOTAL_LABEL),
                    _blank_cell(f"D{total_row}", S_TOTAL_LABEL),
                    _formula_cell(
                        f"E{total_row}", f"SUM(E{first}:E{last})", total_registered, S_TOTAL_NUMBER
                    ),
                    _formula_cell(
                        f"F{total_row}", f"SUM(F{first}:F{last})", total_completed, S_TOTAL_NUMBER
                    ),
                ],
                24,
            )
        )
        merges.append(f"A{total_row}:D{total_row}")
        auto_filter = f'<autoFilter ref="A{TABLE_HEADER_ROW}:F{last}"/>'
        dimension_end = total_row
    else:
        row_xml.append(
            _merged_text_row(
                FIRST_DATA_ROW,
                _("No data is available for the selected period."),
                S_EMPTY,
                last_column,
                30,
            )
        )
        merges.append(f"A{FIRST_DATA_ROW}:F{FIRST_DATA_ROW}")
        auto_filter = ""
        dimension_end = FIRST_DATA_ROW

    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheetPr><tabColor rgb="FF2F6F95"/><pageSetUpPr fitToPage="1"/></sheetPr>
  <dimension ref="A1:F{dimension_end}"/>
  <sheetViews><sheetView showGridLines="0" tabSelected="1" workbookViewId="0"><pane ySplit="{TABLE_HEADER_ROW}" topLeftCell="A{FIRST_DATA_ROW}" activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft" activeCell="A{FIRST_DATA_ROW}" sqref="A{FIRST_DATA_ROW}"/></sheetView></sheetViews>
  <sheetFormatPr defaultRowHeight="18"/>
  <cols>
    <col min="1" max="1" width="7" customWidth="1"/><col min="2" max="2" width="36" customWidth="1"/>
    <col min="3" max="3" width="64" customWidth="1"/><col min="4" max="4" width="26" customWidth="1"/>
    <col min="5" max="5" width="17" customWidth="1"/><col min="6" max="6" width="17" customWidth="1"/>
  </cols>
  <sheetData>{"".join(row_xml)}</sheetData>
  {auto_filter}
  {_merge_xml(merges)}
  <printOptions horizontalCentered="1"/>
  <pageMargins left="0.35" right="0.35" top="0.5" bottom="0.5" header="0.2" footer="0.2"/>
  <pageSetup paperSize="9" orientation="landscape" fitToWidth="1" fitToHeight="0"/>
</worksheet>"""


def _chart_sheet(rows, period, generated_at):
    """Sheet 2: top courses table with a native bar chart next to it."""
    last_column = 3
    row_xml, merges = _header_block(
        _("Top {count} courses by registrations").format(count=CHART_TOP_LIMIT),
        period,
        generated_at,
        last_column,
        meta_height=46,
    )
    row_xml.append(
        _row(
            CHART_HEADER_ROW,
            [
                _text_cell(f"A{CHART_HEADER_ROW}", _("Course name"), S_HEADER),
                _text_cell(f"B{CHART_HEADER_ROW}", _("Registered"), S_HEADER),
                _text_cell(f"C{CHART_HEADER_ROW}", pgettext("course analytics report", "Completed"), S_HEADER),
            ],
            30,
        )
    )
    for position, row in enumerate(rows, 1):
        row_index = CHART_HEADER_ROW + position
        alt = position % 2 == 0
        row_xml.append(
            _row(
                row_index,
                [
                    _text_cell(f"A{row_index}", row["course_name"], S_TEXT_ALT if alt else S_TEXT),
                    _number_cell(
                        f"B{row_index}", row["active_users"], S_NUMBER_ALT if alt else S_NUMBER
                    ),
                    _number_cell(
                        f"C{row_index}", row["finished_students"], S_NUMBER_ALT if alt else S_NUMBER
                    ),
                ],
                21,
            )
        )

    drawing = ""
    if rows:
        drawing = '<drawing r:id="rId1"/>'
        dimension_end = CHART_HEADER_ROW + len(rows)
    else:
        empty_row = CHART_HEADER_ROW + 1
        row_xml.append(
            _merged_text_row(
                empty_row, _("No data to build the chart."), S_EMPTY, last_column, 30
            )
        )
        merges.append(f"A{empty_row}:C{empty_row}")
        dimension_end = empty_row

    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheetPr><tabColor rgb="FF3FA37A"/><pageSetUpPr fitToPage="1"/></sheetPr>
  <dimension ref="A1:C{dimension_end}"/>
  <sheetViews><sheetView showGridLines="0" workbookViewId="0"/></sheetViews>
  <sheetFormatPr defaultRowHeight="18"/>
  <cols><col min="1" max="1" width="60" customWidth="1"/><col min="2" max="3" width="16" customWidth="1"/><col min="4" max="4" width="3" customWidth="1"/><col min="5" max="15" width="11" customWidth="1"/></cols>
  <sheetData>{"".join(row_xml)}</sheetData>
  {_merge_xml(merges)}
  <pageMargins left="0.35" right="0.35" top="0.5" bottom="0.5" header="0.2" footer="0.2"/>
  <pageSetup paperSize="9" orientation="landscape" fitToWidth="1" fitToHeight="0"/>
  {drawing}
</worksheet>"""


# --------------------------------------------------------------------------- chart


def _rich_text_xml(text, size=1200, bold=True):
    bold_attr = ' b="1"' if bold else ""
    return (
        f'<c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="{size}"{bold_attr}/></a:pPr>'
        f'<a:r><a:rPr lang="en-US" sz="{size}"{bold_attr}><a:solidFill><a:srgbClr val="172033"/></a:solidFill></a:rPr>'
        f"<a:t>{_xml_text(text)}</a:t></a:r></a:p></c:rich></c:tx>"
    )


def _string_cache(values):
    points = "".join(
        f'<c:pt idx="{index}"><c:v>{_xml_text(value)}</c:v></c:pt>'
        for index, value in enumerate(values)
    )
    return f'<c:strCache><c:ptCount val="{len(values)}"/>{points}</c:strCache>'


def _number_cache(values):
    points = "".join(
        f'<c:pt idx="{index}"><c:v>{int(value)}</c:v></c:pt>'
        for index, value in enumerate(values)
    )
    return f'<c:numCache><c:formatCode>0</c:formatCode><c:ptCount val="{len(values)}"/>{points}</c:numCache>'


def _series_xml(index, name, column, categories, values, color, sheet_name):
    first, last = CHART_HEADER_ROW + 1, CHART_HEADER_ROW + len(values)
    ref = _sheet_ref(sheet_name)
    name_formula = f"{ref}!${column}${CHART_HEADER_ROW}"
    category_formula = f"{ref}!$A${first}:$A${last}"
    value_formula = f"{ref}!${column}${first}:${column}${last}"
    return f"""<c:ser>
      <c:idx val="{index}"/><c:order val="{index}"/>
      <c:tx><c:strRef><c:f>{escape(name_formula)}</c:f>{_string_cache([name])}</c:strRef></c:tx>
      <c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>
      <c:invertIfNegative val="0"/>
      <c:cat><c:strRef><c:f>{escape(category_formula)}</c:f>{_string_cache(categories)}</c:strRef></c:cat>
      <c:val><c:numRef><c:f>{escape(value_formula)}</c:f>{_number_cache(values)}</c:numRef></c:val>
    </c:ser>"""


def _chart_xml(title, rows, sheet_name):
    categories = [row["course_name"] for row in rows]
    series = (
        (_("Registered"), "active_users", "B", "2F6F95"),
        (pgettext("course analytics report", "Completed"), "finished_students", "C", "3FA37A"),
    )
    series_parts = [
        _series_xml(
            index, name, column, categories, [row[key] for row in rows], color, sheet_name
        )
        for index, (name, key, column, color) in enumerate(series)
    ]
    cat_axis_id = 100010
    value_axis_id = 100011
    axis_text = (
        '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="900">'
        '<a:solidFill><a:srgbClr val="475467"/></a:solidFill></a:defRPr></a:pPr>'
        '<a:endParaRPr lang="en-US"/></a:p></c:txPr>'
    )
    no_line = '<c:spPr><a:ln><a:noFill/></a:ln></c:spPr>'
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <c:date1904 val="0"/><c:roundedCorners val="0"/>
  <c:chart>
    <c:title>{_rich_text_xml(title)}<c:overlay val="0"/></c:title>
    <c:autoTitleDeleted val="0"/>
    <c:plotArea><c:layout/>
      <c:barChart><c:barDir val="bar"/><c:grouping val="clustered"/><c:varyColors val="0"/>
        {"".join(series_parts)}
        <c:dLbls><c:numFmt formatCode="#,##0" sourceLinked="0"/><c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>{axis_text}<c:dLblPos val="outEnd"/><c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/><c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>
        <c:gapWidth val="60"/><c:overlap val="-10"/><c:axId val="{cat_axis_id}"/><c:axId val="{value_axis_id}"/>
      </c:barChart>
      <c:catAx><c:axId val="{cat_axis_id}"/><c:scaling><c:orientation val="maxMin"/></c:scaling><c:delete val="0"/><c:axPos val="l"/>
        <c:numFmt formatCode="General" sourceLinked="0"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>
        <c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="D7E0EA"/></a:solidFill></a:ln></c:spPr>{axis_text}
        <c:crossAx val="{value_axis_id}"/><c:crosses val="autoZero"/><c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/><c:noMultiLvlLbl val="0"/>
      </c:catAx>
      <c:valAx><c:axId val="{value_axis_id}"/><c:scaling><c:orientation val="minMax"/><c:min val="0"/></c:scaling><c:delete val="0"/><c:axPos val="b"/>
        <c:majorGridlines><c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="E7EDF4"/></a:solidFill></a:ln></c:spPr></c:majorGridlines>
        <c:numFmt formatCode="#,##0" sourceLinked="0"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>{no_line}{axis_text}
        <c:crossAx val="{cat_axis_id}"/><c:crosses val="max"/><c:crossBetween val="between"/>
      </c:valAx>
      <c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>
    </c:plotArea>
    <c:legend><c:legendPos val="t"/><c:overlay val="0"/>{axis_text}</c:legend>
    <c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/>
  </c:chart>
  <c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:ln w="9525"><a:solidFill><a:srgbClr val="D7E0EA"/></a:solidFill></a:ln></c:spPr>
  <c:printSettings><c:headerFooter/><c:pageMargins b="0.75" l="0.7" r="0.7" t="0.75" header="0.3" footer="0.3"/><c:pageSetup/></c:printSettings>
</c:chartSpace>"""


def _drawing_xml(row_count):
    end_row = max(CHART_HEADER_ROW + 18, CHART_HEADER_ROW + row_count * 2 + 6)
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><xdr:twoCellAnchor>
  <xdr:from><xdr:col>4</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{CHART_HEADER_ROW - 1}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>
  <xdr:to><xdr:col>15</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{end_row}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>
  <xdr:graphicFrame macro=""><xdr:nvGraphicFramePr><xdr:cNvPr id="2" name="Chart 1"/><xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr>
    <xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rId1"/></a:graphicData></a:graphic>
  </xdr:graphicFrame><xdr:clientData/>
</xdr:twoCellAnchor></xdr:wsDr>"""


# --------------------------------------------------------------------------- styles


def _styles_xml():
    border = (
        '<border><left style="thin"><color rgb="FFD7E0EA"/></left><right style="thin"><color rgb="FFD7E0EA"/></right>'
        '<top style="thin"><color rgb="FFD7E0EA"/></top><bottom style="thin"><color rgb="FFD7E0EA"/></bottom><diagonal/></border>'
    )
    total_border = (
        '<border><left style="thin"><color rgb="FFD7E0EA"/></left><right style="thin"><color rgb="FFD7E0EA"/></right>'
        '<top style="medium"><color rgb="FF244B66"/></top><bottom style="thin"><color rgb="FFD7E0EA"/></bottom><diagonal/></border>'
    )
    fills = "".join(
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{color}"/><bgColor indexed="64"/></patternFill></fill>'
        for color in ("1F3B57", "EDF5FA", "F5F9FC", "2F6F95", "DCE8F1")
    )

    def xf(num_fmt, font, fill, border_id, horizontal=None, wrap=False, indent=0):
        alignment = ' vertical="center"'
        if horizontal:
            alignment += f' horizontal="{horizontal}"'
        if wrap:
            alignment += ' wrapText="1"'
        if indent:
            alignment += f' indent="{indent}"'
        return (
            f'<xf numFmtId="{num_fmt}" fontId="{font}" fillId="{fill}" borderId="{border_id}" xfId="0" '
            'applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
            f"<alignment{alignment}/></xf>"
        )

    cell_xfs = [
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>',
        xf(0, 2, 2, 0, "left", indent=1),  # 1 title
        xf(0, 7, 3, 0, "left", indent=1),  # 2 period
        xf(0, 3, 3, 0, "left", wrap=True, indent=1),  # 3 meta
        xf(0, 4, 4, 1, "center", wrap=True),  # 4 KPI label
        xf(3, 5, 4, 1, "center"),  # 5 KPI value
        xf(0, 6, 5, 1, "center", wrap=True),  # 6 table header
        xf(0, 0, 0, 1, "left", wrap=True),  # 7 text
        xf(0, 0, 4, 1, "left", wrap=True),  # 8 text alt
        xf(3, 0, 0, 1, "right"),  # 9 number
        xf(3, 0, 4, 1, "right"),  # 10 number alt
        xf(0, 1, 6, 2, "right"),  # 11 total label
        xf(3, 1, 6, 2, "right"),  # 12 total number
        xf(0, 3, 0, 1, "center"),  # 13 empty message
        xf(0, 0, 0, 1, "center"),  # 14 center
        xf(0, 0, 4, 1, "center"),  # 15 center alt
    ]
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="8">
    <font><sz val="11"/><color rgb="FF172033"/><name val="Calibri"/><family val="2"/></font>
    <font><b/><sz val="11"/><color rgb="FF172033"/><name val="Calibri"/><family val="2"/></font>
    <font><b/><sz val="16"/><color rgb="FFFFFFFF"/><name val="Calibri"/><family val="2"/></font>
    <font><i/><sz val="10"/><color rgb="FF667085"/><name val="Calibri"/><family val="2"/></font>
    <font><b/><sz val="10"/><color rgb="FF667085"/><name val="Calibri"/><family val="2"/></font>
    <font><b/><sz val="20"/><color rgb="FF244B66"/><name val="Calibri"/><family val="2"/></font>
    <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/><family val="2"/></font>
    <font><b/><sz val="12"/><color rgb="FF18384F"/><name val="Calibri"/><family val="2"/></font>
  </fonts>
  <fills count="7"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>{fills}</fills>
  <borders count="3"><border><left/><right/><top/><bottom/><diagonal/></border>{border}{total_border}</borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="{len(cell_xfs)}">{"".join(cell_xfs)}</cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
  <dxfs count="0"/><tableStyles count="0" defaultTableStyle="TableStyleMedium2" defaultPivotStyle="PivotStyleLight16"/>
</styleSheet>"""


def _theme_xml():
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Course report">
  <a:themeElements><a:clrScheme name="Course report"><a:dk1><a:srgbClr val="172033"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="1F3B57"/></a:dk2><a:lt2><a:srgbClr val="EDF5FA"/></a:lt2><a:accent1><a:srgbClr val="2F6F95"/></a:accent1><a:accent2><a:srgbClr val="3FA37A"/></a:accent2><a:accent3><a:srgbClr val="A5A5A5"/></a:accent3><a:accent4><a:srgbClr val="FFC000"/></a:accent4><a:accent5><a:srgbClr val="5B9BD5"/></a:accent5><a:accent6><a:srgbClr val="70AD47"/></a:accent6><a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme>
  <a:fontScheme name="Calibri"><a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont></a:fontScheme>
  <a:fmtScheme name="Analytics"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst><a:lnStyleLst><a:ln w="6350"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="12700"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme></a:themeElements>
</a:theme>"""


# --------------------------------------------------------------------------- workbook


def build_analytics_workbook(report_rows: Iterable[dict], period, generated_at=None):
    """Return an XLSX workbook: report table with totals and a top-10 sheet with a chart."""
    rows = list(report_rows)
    generated_at = timezone.localtime(generated_at or timezone.now())
    chart_rows = sorted(
        (row for row in rows if row["active_users"] or row["finished_students"]),
        key=lambda row: (
            -row["active_users"],
            -row["finished_students"],
            row["course_name"].casefold(),
        ),
    )[:CHART_TOP_LIMIT]

    report_sheet_name = _sheet_name(_("Report"))
    chart_sheet_name = _sheet_name(_("Top {count}").format(count=CHART_TOP_LIMIT))
    if chart_sheet_name.casefold() == report_sheet_name.casefold():
        chart_sheet_name = _sheet_name(f"{chart_sheet_name} 2")
    workbook_title = _("Course analytics")

    output = BytesIO()
    created_at = timezone.now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    chart_parts = (
        '<Override PartName="/xl/drawings/drawing1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'
        '<Override PartName="/xl/charts/chart1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>'
        if chart_rows
        else ""
    )

    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/><Override PartName="/xl/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>{chart_parts}<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/><Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>""",
        )
        archive.writestr(
            "_rels/.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/><Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/></Relationships>""",
        )
        archive.writestr(
            "docProps/app.xml",
            f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"><Application>Open edX</Application><DocSecurity>0</DocSecurity><ScaleCrop>false</ScaleCrop><HeadingPairs><vt:vector size="2" baseType="variant"><vt:variant><vt:lpstr>Worksheets</vt:lpstr></vt:variant><vt:variant><vt:i4>2</vt:i4></vt:variant></vt:vector></HeadingPairs><TitlesOfParts><vt:vector size="2" baseType="lpstr"><vt:lpstr>{_xml_text(report_sheet_name)}</vt:lpstr><vt:lpstr>{_xml_text(chart_sheet_name)}</vt:lpstr></vt:vector></TitlesOfParts><Company>KazNU</Company><LinksUpToDate>false</LinksUpToDate><SharedDoc>false</SharedDoc><HyperlinksChanged>false</HyperlinksChanged><AppVersion>16.0300</AppVersion></Properties>""",
        )
        archive.writestr(
            "docProps/core.xml",
            f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:creator>Open edX</dc:creator><cp:lastModifiedBy>Open edX</cp:lastModifiedBy><dcterms:created xsi:type="dcterms:W3CDTF">{created_at}</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">{created_at}</dcterms:modified><dc:title>{_xml_text(workbook_title)}</dc:title></cp:coreProperties>""",
        )
        archive.writestr(
            "xl/workbook.xml",
            f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><fileVersion appName="xl" lastEdited="7" lowestEdited="7" rupBuild="9303"/><workbookPr defaultThemeVersion="166925"/><bookViews><workbookView xWindow="0" yWindow="0" windowWidth="24000" windowHeight="12000" activeTab="0"/></bookViews><sheets><sheet name="{_xml_text(report_sheet_name)}" sheetId="1" r:id="rId1"/><sheet name="{_xml_text(chart_sheet_name)}" sheetId="2" r:id="rId2"/></sheets><calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>""",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/><Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/><Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/></Relationships>""",
        )
        archive.writestr("xl/styles.xml", _styles_xml())
        archive.writestr("xl/theme/theme1.xml", _theme_xml())
        archive.writestr("xl/worksheets/sheet1.xml", _report_sheet(rows, period, generated_at))
        archive.writestr(
            "xl/worksheets/sheet2.xml", _chart_sheet(chart_rows, period, generated_at)
        )

        if chart_rows:
            archive.writestr(
                "xl/worksheets/_rels/sheet2.xml.rels",
                """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/></Relationships>""",
            )
            archive.writestr("xl/drawings/drawing1.xml", _drawing_xml(len(chart_rows)))
            archive.writestr(
                "xl/drawings/_rels/drawing1.xml.rels",
                """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart1.xml"/></Relationships>""",
            )
            archive.writestr(
                "xl/charts/chart1.xml",
                _chart_xml(_("Registrations and completions"), chart_rows, chart_sheet_name),
            )

    return output.getvalue()
