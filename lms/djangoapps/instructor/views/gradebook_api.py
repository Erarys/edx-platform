"""
Grade book view for instructor and pagination work (for grade book)
which is currently use by ccx and instructor apps.
"""


import hashlib
import io
import json
import logging
import math
import re
import zlib
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from django.contrib.auth.models import User  # lint-amnesty, pylint: disable=imported-auth-user
from django.core.cache import cache
from django.db import transaction
from django.db.models import Max
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import cache_control
from opaque_keys.edx.keys import CourseKey

from common.djangoapps.edxmako.shortcuts import render_to_response
from lms.djangoapps.courseware.courses import get_course_with_access
from lms.djangoapps.grades.api import CourseGradeFactory
from lms.djangoapps.grades.models import (
    PersistentCourseGrade,
    PersistentSubsectionGrade,
    PersistentSubsectionGradeOverride,
)
from lms.djangoapps.grades.rest_api.v1.gradebook_views import bulk_gradebook_view_context
from lms.djangoapps.instructor.views.api import require_course_permission
from xmodule.modulestore.django import modulestore  # lint-amnesty, pylint: disable=wrong-import-order

from .. import permissions

log = logging.getLogger(__name__)

# Grade book: max students per page
MAX_STUDENTS_PER_PAGE_GRADE_BOOK = 20

XLSX_CONTENT_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
XLSX_NAMESPACE = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
XLSX_RELATIONSHIP_NAMESPACE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
INVALID_XML_CHARACTERS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')
INVALID_SHEET_NAME_CHARACTERS = re.compile(r'[\[\]:*?/\\]')
GRADEBOOK_IDENTITY_COLUMN_WIDTHS = (29, 34)
GRADEBOOK_SCORE_COLUMN_WIDTH = 18
GRADEBOOK_TOTAL_COLUMN_WIDTH = 16
GRADEBOOK_EMAIL_COLUMN_WIDTH = 34
GRADEBOOK_SCORE_POINTS = 'points'
GRADEBOOK_SCORE_PERCENT = 'percent'
GRADEBOOK_SCORE_BOTH = 'both'
GRADEBOOK_SCORE_MODES = (GRADEBOOK_SCORE_POINTS, GRADEBOOK_SCORE_PERCENT, GRADEBOOK_SCORE_BOTH)
# Grades are cached briefly so switching report settings does not read them again.
GRADEBOOK_CACHE_TIMEOUT = 10 * 60
GRADEBOOK_CACHE_MAX_BYTES = 900 * 1024
GRADEBOOK_XLSX_STYLES = b'''<?xml version="1.0" encoding="utf-8"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <numFmts count="1"><numFmt numFmtId="164" formatCode="0.##"/></numFmts>
  <fonts count="2">
    <font><sz val="10"/><color rgb="FF1F2937"/><name val="Arial"/></font>
    <font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Arial"/></font>
  </fonts>
  <fills count="4">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill>
      <patternFill patternType="solid"><fgColor rgb="FF17365D"/><bgColor indexed="64"/></patternFill>
    </fill>
    <fill>
      <patternFill patternType="solid"><fgColor rgb="FFC6E6F5"/><bgColor indexed="64"/></patternFill>
    </fill>
  </fills>
  <borders count="3">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFFFFFFF"/></left>
      <right style="thin"><color rgb="FFFFFFFF"/></right>
      <top style="thin"><color rgb="FFFFFFFF"/></top>
      <bottom style="thin"><color rgb="FFFFFFFF"/></bottom>
      <diagonal/>
    </border>
    <border>
      <left style="thin"><color rgb="FF808080"/></left>
      <right style="thin"><color rgb="FF808080"/></right>
      <top style="thin"><color rgb="FF808080"/></top>
      <bottom style="thin"><color rgb="FF808080"/></bottom>
      <diagonal/>
    </border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="6">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0"
        applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="center" vertical="center" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="0" fillId="3" borderId="2" xfId="0"
        applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="center" vertical="center" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="2" xfId="0"
        applyFont="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="center" vertical="center" wrapText="1"/>
    </xf>
    <xf numFmtId="164" fontId="0" fillId="3" borderId="2" xfId="0"
        applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="center" vertical="center"/>
    </xf>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="2" xfId="0"
        applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="center" vertical="center"/>
    </xf>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''


def _xlsx_column(number):
    """Return an Excel column label for a one-based column number."""
    result = ''
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _xlsx_text(value):
    """Return text that is safe to include in an OOXML inline string."""
    return INVALID_XML_CHARACTERS.sub('', str(value or ''))


def _xlsx_xml(root):
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def _xlsx_sheet_name(value):
    """Return a valid Excel worksheet name."""
    name = INVALID_SHEET_NAME_CHARACTERS.sub('_', _xlsx_text(value)).strip("'")
    return (name or 'Grades')[:31]


def _xlsx_number(value):
    """Return an Excel-friendly number without unnecessary decimal places."""
    value = float(value or 0)
    return int(value) if value.is_integer() else value


def _xlsx_score_label(value):
    """Return the compact score used in a column heading, such as 14 or 2.5."""
    return f'{float(value or 0):g}'


def _gradebook_column_widths(headers):
    """Return readable widths for identity, subsection score, and total columns."""
    score_column_count = max(0, len(headers) - 3)
    return (
        *GRADEBOOK_IDENTITY_COLUMN_WIDTHS,
        *(GRADEBOOK_SCORE_COLUMN_WIDTH for _ in range(score_column_count)),
        GRADEBOOK_TOTAL_COLUMN_WIDTH,
    )


def _gradebook_sheet(headers, rows, column_widths=None, identity_columns=None):
    """Build the worksheet XML used by the gradebook export."""
    if identity_columns is None:
        identity_columns = len(GRADEBOOK_IDENTITY_COLUMN_WIDTHS)
    column_widths = tuple(column_widths) if column_widths else _gradebook_column_widths(headers)
    last_column = _xlsx_column(len(headers))
    last_row = max(1, len(rows) + 1)
    worksheet = ET.Element('worksheet', xmlns=XLSX_NAMESPACE)
    ET.SubElement(worksheet, 'dimension', ref=f'A1:{last_column}{last_row}')
    sheet_views = ET.SubElement(worksheet, 'sheetViews')
    sheet_view = ET.SubElement(sheet_views, 'sheetView', workbookViewId='0', showGridLines='0')
    ET.SubElement(
        sheet_view,
        'pane',
        xSplit=str(identity_columns),
        ySplit='1',
        topLeftCell=f'{_xlsx_column(identity_columns + 1)}2',
        activePane='bottomRight',
        state='frozen',
    )
    columns = ET.SubElement(worksheet, 'cols')
    for index, width in enumerate(column_widths, 1):
        ET.SubElement(columns, 'col', min=str(index), max=str(index), width=str(width), customWidth='1')

    sheet_data = ET.SubElement(worksheet, 'sheetData')
    column_labels = [_xlsx_column(number) for number in range(1, len(headers) + 1)]
    all_rows = [headers, *rows]
    for row_number, values in enumerate(all_rows, 1):
        line_count = max(
            (max(1, (len(_xlsx_text(value)) + width - 1) // width)
             for value, width in zip(values, column_widths)
             if not isinstance(value, (int, float))),
            default=1,
        )
        height = 28 if row_number == 1 else max(20, min(60, line_count * 15))
        row = ET.SubElement(sheet_data, 'row', r=str(row_number), ht=str(height), customHeight='1')
        for column_number, value in enumerate(values, 1):
            address = f'{column_labels[column_number - 1]}{row_number}'
            if row_number == 1:
                style = '1'
            elif column_number > identity_columns:
                style = '4' if row_number % 2 == 0 else '5'
            else:
                style = '2' if row_number % 2 == 0 else '3'

            if isinstance(value, (int, float)):
                cell = ET.SubElement(row, 'c', r=address, s=style)
                ET.SubElement(cell, 'v').text = str(value)
            else:
                cell = ET.SubElement(row, 'c', r=address, s=style, t='inlineStr')
                inline = ET.SubElement(cell, 'is')
                ET.SubElement(inline, 't', {'xml:space': 'preserve'}).text = _xlsx_text(value)

    ET.SubElement(worksheet, 'autoFilter', ref=f'A1:{last_column}{max(1, len(all_rows))}')
    return _xlsx_xml(worksheet)


def _gradebook_xlsx(headers, rows, sheet_name='Grades', column_widths=None, identity_columns=None):
    """Create a compact XLSX workbook containing the supplied gradebook rows."""
    workbook = ET.Element('workbook', xmlns=XLSX_NAMESPACE, attrib={'xmlns:r': XLSX_RELATIONSHIP_NAMESPACE})
    sheets = ET.SubElement(workbook, 'sheets')
    ET.SubElement(sheets, 'sheet', name=_xlsx_sheet_name(sheet_name), sheetId='1', attrib={'r:id': 'rId1'})

    relationships = ET.Element(
        'Relationships',
        xmlns='http://schemas.openxmlformats.org/package/2006/relationships',
    )
    ET.SubElement(
        relationships,
        'Relationship',
        Id='rId1',
        Type=XLSX_RELATIONSHIP_NAMESPACE + '/worksheet',
        Target='worksheets/sheet1.xml',
    )
    ET.SubElement(
        relationships,
        'Relationship',
        Id='styles',
        Type=XLSX_RELATIONSHIP_NAMESPACE + '/styles',
        Target='styles.xml',
    )

    content_types = ET.Element(
        'Types',
        xmlns='http://schemas.openxmlformats.org/package/2006/content-types',
    )
    ET.SubElement(
        content_types,
        'Default',
        Extension='rels',
        ContentType='application/vnd.openxmlformats-package.relationships+xml',
    )
    ET.SubElement(content_types, 'Default', Extension='xml', ContentType='application/xml')
    ET.SubElement(
        content_types,
        'Override',
        PartName='/xl/workbook.xml',
        ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml',
    )
    ET.SubElement(
        content_types,
        'Override',
        PartName='/xl/styles.xml',
        ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml',
    )
    ET.SubElement(
        content_types,
        'Override',
        PartName='/xl/worksheets/sheet1.xml',
        ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml',
    )

    output = io.BytesIO()
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        archive.writestr(
            'xl/worksheets/sheet1.xml',
            _gradebook_sheet(headers, rows, column_widths, identity_columns),
        )
        archive.writestr('xl/workbook.xml', _xlsx_xml(workbook))
        archive.writestr('xl/_rels/workbook.xml.rels', _xlsx_xml(relationships))
        archive.writestr('[Content_Types].xml', _xlsx_xml(content_types))
        archive.writestr(
            '_rels/.rels',
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{XLSX_RELATIONSHIP_NAMESPACE}/officeDocument" '
            f'Target="xl/workbook.xml"/></Relationships>',
        )
        archive.writestr('xl/styles.xml', GRADEBOOK_XLSX_STYLES)
    return output.getvalue()


def calculate_page_info(offset, total_students):
    """
    Takes care of sanitizing the offset of current page also calculates offsets for next and previous page
    and information like total number of pages and current page number.

    :param offset: offset for database query
    :return: tuple consist of page number, query offset for next and previous pages and valid offset
    """

    # validate offset.
    if not (isinstance(offset, int) or offset.isdigit()) or int(offset) < 0 or int(offset) >= total_students:
        offset = 0
    else:
        offset = int(offset)

    # calculate offsets for next and previous pages.
    next_offset = offset + MAX_STUDENTS_PER_PAGE_GRADE_BOOK
    previous_offset = offset - MAX_STUDENTS_PER_PAGE_GRADE_BOOK

    # calculate current page number.
    page_num = ((offset / MAX_STUDENTS_PER_PAGE_GRADE_BOOK) + 1)

    # calculate total number of pages.
    total_pages = int(math.ceil(float(total_students) / MAX_STUDENTS_PER_PAGE_GRADE_BOOK)) or 1

    if previous_offset < 0 or offset == 0:
        # We are at first page, so there's no previous page.
        previous_offset = None

    if next_offset >= total_students:
        # We've reached the last page, so there's no next page.
        next_offset = None

    return {
        "previous_offset": previous_offset,
        "next_offset": next_offset,
        "page_num": page_num,
        "offset": offset,
        "total_pages": total_pages
    }


def get_grade_book_page(request, course, course_key):
    """
    Get student records per page along with page information i.e current page, total pages and
    offset information.
    """
    # Unsanitized offset
    current_offset = request.GET.get('offset', 0)
    enrolled_students = User.objects.filter(
        courseenrollment__course_id=course_key,
        courseenrollment__is_active=1
    ).order_by('username').select_related("profile")

    total_students = enrolled_students.count()
    page = calculate_page_info(current_offset, total_students)
    offset = page["offset"]
    total_pages = page["total_pages"]

    if total_pages > 1:
        # Apply limit on queryset only if total number of students are greater then MAX_STUDENTS_PER_PAGE_GRADE_BOOK.
        enrolled_students = enrolled_students[offset: offset + MAX_STUDENTS_PER_PAGE_GRADE_BOOK]

    with modulestore().bulk_operations(course.location.course_key):
        student_info = [
            {
                'username': student.username,
                'id': student.id,
                'email': student.email,
                'grade_summary': CourseGradeFactory().read(student, course).summary
            }
            for student in enrolled_students
        ]
    return student_info, page


@transaction.non_atomic_requests
@cache_control(no_cache=True, no_store=True, must_revalidate=True)
@require_course_permission(permissions.OVERRIDE_GRADES)
def spoc_gradebook(request, course_id):
    """
    Show the gradebook for this course:
    - Only shown for courses with enrollment < settings.FEATURES.get("MAX_ENROLLMENT_INSTR_BUTTONS")
    - Only displayed to course staff
    """
    course_key = CourseKey.from_string(course_id)
    course = get_course_with_access(request.user, 'staff', course_key, depth=None)
    student_info, page = get_grade_book_page(request, course, course_key)

    return render_to_response('courseware/gradebook.html', {
        'page': page,
        'page_url': reverse('spoc_gradebook', kwargs={'course_id': str(course_key)}),
        'students': student_info,
        'course': course,
        'course_id': course_key,
        # Checked above
        'staff_access': True,
        'ordered_grades': sorted(list(course.grade_cutoffs.items()), key=lambda i: i[1], reverse=True),
    })


def _gradebook_export_options(params):
    """
    Read the report settings chosen on the instructor dashboard.

    Without any parameters the export is exactly the original report: raw points per
    graded subsection plus the total points column.
    """
    scores = params.get('scores', GRADEBOOK_SCORE_POINTS)
    if scores not in GRADEBOOK_SCORE_MODES:
        scores = GRADEBOOK_SCORE_POINTS

    def flag(name, default):
        # A form sends "name=0" from a hidden input followed by "name=1" from a checked
        # checkbox; QueryDict.get returns the last value, so a checked box wins.
        value = params.get(name)
        if value is None:
            return default
        return str(value).lower() in ('1', 'true', 'on', 'yes')

    return {
        'scores': scores,
        'total': flag('total', True),
        'course_grade': flag('course_grade', False),
        'email': flag('email', False),
        'refresh': flag('refresh', False),
    }


def _gradebook_cache_key(course, course_key, learner_ids):
    """
    Return a cache key that changes whenever the grades, the enrolled learners or the
    course content change, so a cached gradebook is never older than the data it shows
    (apart from the short timeout, which covers e.g. renamed learners or new cohorts).
    """
    versions = (
        PersistentCourseGrade.objects.filter(course_id=course_key).aggregate(value=Max('modified'))['value'],
        PersistentSubsectionGrade.objects.filter(course_id=course_key).aggregate(value=Max('modified'))['value'],
        PersistentSubsectionGradeOverride.objects.filter(
            grade__course_id=course_key,
        ).aggregate(value=Max('modified'))['value'],
        getattr(course, 'subtree_edited_on', None) or getattr(course, 'edited_on', None),
    )
    digest = hashlib.sha1()
    digest.update(str(course_key).encode('utf-8'))
    digest.update(','.join(str(learner_id) for learner_id in learner_ids).encode('utf-8'))
    digest.update(repr(versions).encode('utf-8'))
    return f'instructor.gradebook_xlsx.v1.{digest.hexdigest()}'


def _gradebook_cache_get(key):
    try:
        raw = cache.get(key)
        return json.loads(zlib.decompress(raw).decode('utf-8')) if raw else None
    except Exception:  # pylint: disable=broad-except
        log.warning('Could not read cached gradebook %s', key, exc_info=True)
        return None


def _gradebook_cache_set(key, data):
    try:
        raw = zlib.compress(json.dumps(data, separators=(',', ':')).encode('utf-8'))
        if len(raw) <= GRADEBOOK_CACHE_MAX_BYTES:
            cache.set(key, raw, GRADEBOOK_CACHE_TIMEOUT)
    except Exception:  # pylint: disable=broad-except
        log.warning('Could not cache gradebook %s', key, exc_info=True)


def _collect_gradebook_data(course, course_key, learners):
    """
    Read every learner's grades once and return everything any report variant needs.

    The grades are the same ones the original export read through CourseGradeFactory;
    the difference is that grades, enrollments, cohorts and roles for all learners are
    fetched in a few bulk queries up front (as the gradebook REST API does) instead of
    several queries per learner.
    """
    subsection_columns = {}
    learner_rows = []
    with modulestore().bulk_operations(course_key):
        with bulk_gradebook_view_context(course_key, learners):
            for learner, course_grade, __ in CourseGradeFactory().iter(learners, course):
                profile_name = getattr(getattr(learner, 'profile', None), 'name', '') or ''
                full_name = profile_name.strip() or learner.get_full_name().strip() or learner.username
                scores = None
                course_percent = ''
                letter_grade = ''
                if course_grade is not None:
                    scores = {}
                    for subsection_grade in course_grade.subsection_grades.values():
                        total = subsection_grade.graded_total
                        if not subsection_grade.graded or total.possible <= 0:
                            continue
                        location = str(subsection_grade.location)
                        possible = float(total.possible or 0)
                        scores[location] = [_xlsx_number(total.earned), possible]
                        existing = subsection_columns.get(location)
                        if existing is None:
                            subsection_columns[location] = {
                                'name': subsection_grade.display_name,
                                'possible': possible,
                            }
                        else:
                            existing['possible'] = max(existing['possible'], possible)
                    course_percent = _xlsx_number(round(float(course_grade.percent or 0) * 100, 2))
                    letter_grade = course_grade.letter_grade or ''
                learner_rows.append(
                    [learner.username, full_name, learner.email, scores, course_percent, letter_grade]
                )

    return {
        'columns': [
            [location, column['name'], column['possible']]
            for location, column in subsection_columns.items()
        ],
        'learners': learner_rows,
    }


def _percent(earned, possible):
    if not possible:
        return 0
    return _xlsx_number(round(float(earned) / float(possible) * 100, 2))


def _gradebook_table(data, options):
    """Turn the collected grades into worksheet headers, rows and column widths."""
    show_points = options['scores'] in (GRADEBOOK_SCORE_POINTS, GRADEBOOK_SCORE_BOTH)
    show_percent = options['scores'] in (GRADEBOOK_SCORE_PERCENT, GRADEBOOK_SCORE_BOTH)
    columns = data['columns']
    total_possible = sum(possible for __, __, possible in columns)

    headers = [_('Username'), _('Full name')]
    widths = list(GRADEBOOK_IDENTITY_COLUMN_WIDTHS)
    if options['email']:
        headers.append(_('Email'))
        widths.append(GRADEBOOK_EMAIL_COLUMN_WIDTH)
    identity_columns = len(headers)

    for __, name, possible in columns:
        if show_points:
            headers.append(f'{name} (/{_xlsx_score_label(possible)})')
            widths.append(GRADEBOOK_SCORE_COLUMN_WIDTH)
        if show_percent:
            headers.append(f'{name} (%)')
            widths.append(GRADEBOOK_SCORE_COLUMN_WIDTH)
    if options['total']:
        if show_points:
            headers.append(f"{_('Total')} (/{_xlsx_score_label(total_possible)})")
            widths.append(GRADEBOOK_TOTAL_COLUMN_WIDTH)
        if show_percent:
            headers.append(f"{_('Total')} (%)")
            widths.append(GRADEBOOK_TOTAL_COLUMN_WIDTH)
    if options['course_grade']:
        headers.extend([f"{_('Course grade')} (%)", _('Letter grade')])
        widths.extend([GRADEBOOK_TOTAL_COLUMN_WIDTH, GRADEBOOK_TOTAL_COLUMN_WIDTH])

    rows = []
    for username, full_name, email, scores, course_percent, letter_grade in data['learners']:
        row = [username, full_name]
        if options['email']:
            row.append(email)
        total_earned = 0
        for location, __, column_possible in columns:
            if scores is None:
                row.extend([''] * (show_points + show_percent))
                continue
            earned, possible = scores.get(location, (0, column_possible))
            total_earned += earned
            if show_points:
                row.append(earned)
            if show_percent:
                row.append(_percent(earned, possible))
        if options['total']:
            if scores is None:
                row.extend([''] * (show_points + show_percent))
            else:
                if show_points:
                    row.append(_xlsx_number(total_earned))
                if show_percent:
                    row.append(_percent(total_earned, total_possible))
        if options['course_grade']:
            row.extend([course_percent, letter_grade])
        rows.append(row)
    return headers, rows, widths, identity_columns


@transaction.non_atomic_requests
@cache_control(no_cache=True, no_store=True, must_revalidate=True)
@require_course_permission(permissions.OVERRIDE_GRADES)
def spoc_gradebook_excel(request, course_id):
    """
    Download active learners' graded-subsection scores as an XLSX workbook.

    Optional GET parameters (defaults reproduce the original report):
      scores=points|percent|both  per-subsection values (default: points)
      total=0|1                   total column(s) (default: 1)
      course_grade=0|1            course grade % by the grading policy and letter grade (default: 0)
      email=0|1                   learner email column (default: 0)
      refresh=1                   ignore the cached grades and read them again
    """
    course_key = CourseKey.from_string(course_id)
    course = get_course_with_access(request.user, 'staff', course_key, depth=None)
    options = _gradebook_export_options(request.GET)
    learners = list(
        User.objects.filter(
            courseenrollment__course_id=course_key,
            courseenrollment__is_active=True,
        ).order_by('username').select_related('profile')
    )

    cache_key = _gradebook_cache_key(course, course_key, [learner.id for learner in learners])
    data = None if options['refresh'] else _gradebook_cache_get(cache_key)
    if data is None:
        data = _collect_gradebook_data(course, course_key, learners)
        _gradebook_cache_set(cache_key, data)

    headers, rows, widths, identity_columns = _gradebook_table(data, options)
    report_date = timezone.localdate()
    course_name = str(getattr(course, 'display_name', course_key.course))
    filename_part = re.sub(r'[^A-Za-z0-9._-]+', '_', course_name).strip('_') or 'course'
    mode_suffix = '' if options['scores'] == GRADEBOOK_SCORE_POINTS else f"_{options['scores']}"
    filename = f'{filename_part}_grades{mode_suffix}_{report_date:%Y-%m-%d}.xlsx'
    content = _gradebook_xlsx(
        headers, rows, course_name, column_widths=widths, identity_columns=identity_columns,
    )
    response = HttpResponse(content, content_type=XLSX_CONTENT_TYPE)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response
