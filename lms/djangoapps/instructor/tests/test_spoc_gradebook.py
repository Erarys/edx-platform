"""
Tests of the instructor dashboard spoc gradebook
"""
import io
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from django.urls import reverse

from xmodule.capa.tests.response_xml_factory import StringResponseXMLFactory
from common.djangoapps.student.models import CourseEnrollment
from common.djangoapps.student.tests.factories import AdminFactory, CourseEnrollmentFactory, UserFactory
from lms.djangoapps.courseware.tests.factories import StudentModuleFactory
from lms.djangoapps.grades.api import task_compute_all_grades_for_course
from lms.djangoapps.instructor.views.gradebook_api import _gradebook_xlsx
from xmodule.modulestore.tests.django_utils import SharedModuleStoreTestCase  # lint-amnesty, pylint: disable=wrong-import-order
from xmodule.modulestore.tests.factories import CourseFactory, BlockFactory  # lint-amnesty, pylint: disable=wrong-import-order

USER_COUNT = 11


def test_gradebook_xlsx_supports_multiple_subsection_columns():
    content = _gradebook_xlsx(
        ['Username', 'Full name', 'Test 1 (/14)', 'Test 2 (/14)', 'Total (/28)'],
        [['student', 'Student Name', 12, 13.5, 25.5]],
    )

    with ZipFile(io.BytesIO(content)) as archive:
        worksheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))

    namespace = {'xlsx': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    assert worksheet.find('xlsx:dimension', namespace).attrib['ref'] == 'A1:E2'
    assert worksheet.find('xlsx:autoFilter', namespace).attrib['ref'] == 'A1:E2'
    pane = worksheet.find('xlsx:sheetViews/xlsx:sheetView/xlsx:pane', namespace)
    assert pane.attrib['xSplit'] == '2'

    learner_row = worksheet.findall('xlsx:sheetData/xlsx:row', namespace)[1]
    numeric_values = [
        cell.find('xlsx:v', namespace).text
        for cell in learner_row.findall('xlsx:c', namespace)
        if cell.find('xlsx:v', namespace) is not None
    ]
    assert numeric_values == ['12', '13.5', '25.5']


class TestGradebook(SharedModuleStoreTestCase):
    """
    Test functionality of the spoc gradebook. Sets up a course with assignments and
    students who've scored various scores on these assignments. Base class for further
    gradebook tests.
    """
    grading_policy = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        # Create a course with the desired grading policy (from our class attribute)
        kwargs = {}
        if cls.grading_policy is not None:
            kwargs['grading_policy'] = cls.grading_policy
        cls.course = CourseFactory.create(**kwargs)

        # Now give it some content
        with cls.store.bulk_operations(cls.course.id, emit_signals=False):
            chapter = BlockFactory.create(
                parent_location=cls.course.location,
                category="sequential",
            )
            cls.section = BlockFactory.create(
                parent_location=chapter.location,
                category="sequential",
                metadata={'graded': True, 'format': 'Homework'}
            )
            cls.items = [
                BlockFactory.create(
                    parent_location=cls.section.location,
                    category="problem",
                    data=StringResponseXMLFactory().build_xml(answer='foo'),
                    metadata={'rerandomize': 'always'}
                )
                for __ in range(USER_COUNT - 1)
            ]

    def setUp(self):
        super().setUp()

        instructor = AdminFactory.create()
        self.client.login(username=instructor.username, password=self.TEST_PASSWORD)
        self.users = [UserFactory.create() for _ in range(USER_COUNT)]
        for user in self.users:
            CourseEnrollmentFactory.create(user=user, course_id=self.course.id)

        for i, item in enumerate(self.items):
            for j, user in enumerate(self.users):
                StudentModuleFactory.create(
                    grade=1 if i < j else 0,
                    max_grade=1,
                    student=user,
                    course_id=self.course.id,
                    module_state_key=item.location
                )
        task_compute_all_grades_for_course.apply_async(kwargs={'course_key': str(self.course.id)})

        self.response = self.client.get(reverse(
            'spoc_gradebook',
            args=(str(self.course.id),)
        ))

        assert self.response.status_code == 200


class TestDefaultGradingPolicy(TestGradebook):
    """
    Tests that the grading policy is properly applied for all users in the course
    Uses the default policy (50% passing rate)
    """
    def test_all_users_listed(self):
        for user in self.users:
            assert user.username in str(self.response.content, 'utf-8')

    def test_excel_export_lists_all_active_users(self):
        inactive_user = self.users[-1]
        CourseEnrollment.objects.filter(
            user=inactive_user,
            course_id=self.course.id,
        ).update(is_active=False)

        response = self.client.get(reverse(
            'spoc_gradebook_excel',
            args=(str(self.course.id),),
        ))

        assert response.status_code == 200
        assert response['Content-Type'] == (
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        assert response['Content-Disposition'].endswith('.xlsx"')

        with ZipFile(io.BytesIO(response.content)) as archive:
            assert {
                '[Content_Types].xml',
                'xl/workbook.xml',
                'xl/worksheets/sheet1.xml',
                'xl/styles.xml',
            }.issubset(archive.namelist())
            workbook = ET.fromstring(archive.read('xl/workbook.xml'))
            worksheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
            styles = archive.read('xl/styles.xml')

        namespace = {'xlsx': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        sheet = workbook.find('xlsx:sheets/xlsx:sheet', namespace)
        assert sheet.attrib['name'] == self.course.display_name
        rows = worksheet.findall('xlsx:sheetData/xlsx:row', namespace)
        assert len(rows) == USER_COUNT

        header = [
            ''.join(node.text or '' for node in cell.findall('.//xlsx:t', namespace))
            for cell in rows[0].findall('xlsx:c', namespace)
        ]
        assert header == [
            'Username',
            'Full name',
            f'{self.section.display_name} (/10)',
            'Total (/10)',
        ]
        assert b'formatCode="0.##"' in styles
        assert b'%' not in styles

        text = ''.join(node.text or '' for node in worksheet.findall('.//xlsx:t', namespace))
        for user in self.users[:-1]:
            assert user.username in text
        assert inactive_user.username not in text

        learner = self.users[5]
        learner_row = next(
            row for row in rows[1:]
            if learner.username in ''.join(node.text or '' for node in row.findall('.//xlsx:t', namespace))
        )
        numeric_values = {
            cell.attrib['r'][0]: float(cell.find('xlsx:v', namespace).text)
            for cell in learner_row.findall('xlsx:c', namespace)
            if cell.find('xlsx:v', namespace) is not None
        }
        assert numeric_values == {'C': 5.0, 'D': 5.0}

    def test_excel_export_percent_and_course_grade_options(self):
        response = self.client.get(
            reverse('spoc_gradebook_excel', args=(str(self.course.id),)),
            {'scores': 'both', 'total': ['0', '1'], 'course_grade': ['0', '1'], 'email': ['0', '1']},
        )
        assert response.status_code == 200
        assert '_grades_both_' in response['Content-Disposition']

        with ZipFile(io.BytesIO(response.content)) as archive:
            worksheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
        namespace = {'xlsx': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        rows = worksheet.findall('xlsx:sheetData/xlsx:row', namespace)
        header = [
            ''.join(node.text or '' for node in cell.findall('.//xlsx:t', namespace))
            for cell in rows[0].findall('xlsx:c', namespace)
        ]
        assert header == [
            'Username',
            'Full name',
            'Email',
            f'{self.section.display_name} (/10)',
            f'{self.section.display_name} (%)',
            'Total (/10)',
            'Total (%)',
            'Course grade (%)',
            'Letter grade',
        ]
        pane = worksheet.find('xlsx:sheetViews/xlsx:sheetView/xlsx:pane', namespace)
        assert pane.attrib['xSplit'] == '3'

        learner = self.users[5]
        learner_row = next(
            row for row in rows[1:]
            if learner.username in ''.join(node.text or '' for node in row.findall('.//xlsx:t', namespace))
        )
        numeric_values = {
            cell.attrib['r'][0]: float(cell.find('xlsx:v', namespace).text)
            for cell in learner_row.findall('xlsx:c', namespace)
            if cell.find('xlsx:v', namespace) is not None
        }
        assert numeric_values['D'] == 5.0
        assert numeric_values['E'] == 50.0
        assert numeric_values['F'] == 5.0
        assert numeric_values['G'] == 50.0

    def test_excel_export_without_total(self):
        response = self.client.get(
            reverse('spoc_gradebook_excel', args=(str(self.course.id),)),
            {'scores': 'percent', 'total': '0'},
        )
        with ZipFile(io.BytesIO(response.content)) as archive:
            worksheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
        namespace = {'xlsx': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        header_row = worksheet.findall('xlsx:sheetData/xlsx:row', namespace)[0]
        header = [
            ''.join(node.text or '' for node in cell.findall('.//xlsx:t', namespace))
            for cell in header_row.findall('xlsx:c', namespace)
        ]
        assert header == ['Username', 'Full name', f'{self.section.display_name} (%)']

    def test_excel_export_requires_course_staff_permission(self):
        learner = self.users[0]
        self.client.login(username=learner.username, password=self.TEST_PASSWORD)

        response = self.client.get(reverse(
            'spoc_gradebook_excel',
            args=(str(self.course.id),),
        ))

        assert response.status_code == 403

    def test_default_policy(self):
        # Default >= 50% passes, so Users 5-10 should be passing for Homework 1 [6]
        # One use at the top of the page [1]
        assert 7 == self.response.content.count(b'grade_Pass')

        # Users 1-5 attempted Homework 1 (and get Fs) [4]
        # Users 1-10 attempted any homework (and get Fs) [10]
        # Users 4-10 scored enough to not get rounded to 0 for the class (and get Fs) [7]
        # One use at top of the page [1]
        assert 23 == self.response.content.count(b'grade_F')

        # All other grades are None [29 categories * 11 users - 27 non-empty grades = 292]
        # One use at the top of the page [1]
        assert 292 == self.response.content.count(b'grade_None')


class TestLetterCutoffPolicy(TestGradebook):
    """
    Tests advanced grading policy (with letter grade cutoffs). Includes tests of
    UX display (color, etc).
    """
    grading_policy = {
        "GRADER": [
            {
                "type": "Homework",
                "min_count": 1,
                "drop_count": 0,
                "short_label": "HW",
                "weight": 1
            },
        ],
        "GRADE_CUTOFFS": {
            'A': .9,
            'B': .8,
            'C': .7,
            'D': .6,
        }
    }

    def test_styles(self):

        self.assertContains(self.response, "grade_A {color:green;}")
        self.assertContains(self.response, "grade_B {color:Chocolate;}")
        self.assertContains(self.response, "grade_C {color:DarkSlateGray;}")
        self.assertContains(self.response, "grade_D {color:DarkSlateGray;}")

    def test_assigned_grades(self):
        # Users 9-10 have >= 90% on Homeworks [2]
        # Users 9-10 have >= 90% on the class [2]
        # One use at the top of the page [1]
        assert 5 == self.response.content.count(b'grade_A')

        # User 8 has 80 <= Homeworks < 90 [1]
        # User 8 has 80 <= class < 90 [1]
        # One use at the top of the page [1]
        assert 3 == self.response.content.count(b'grade_B')

        # User 7 has 70 <= Homeworks < 80 [1]
        # User 7 has 70 <= class < 80 [1]
        # One use at the top of the page [1]
        assert 3 == self.response.content.count(b'grade_C')

        # User 6 has 60 <= Homeworks < 70 [1]
        # User 6 has 60 <= class < 70 [1]
        # One use at the top of the page [1]
        assert 3 == self.response.content.count(b'grade_C')

        # Users 1-5 have 60% > grades > 0 on Homeworks [5]
        # Users 1-5 have 60% > grades > 0 on the class [5]
        # One use at top of the page [1]
        assert 11 == self.response.content.count(b'grade_F')

        # User 0 has 0 on Homeworks [1]
        # User 0 has 0 on the class [1]
        # One use at the top of the page [1]
        assert 3 == self.response.content.count(b'grade_None')
