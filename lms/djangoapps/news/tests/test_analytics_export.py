"""Tests for the analytics Excel export."""

from datetime import datetime
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase, override_settings
from django.utils import translation

from lms.djangoapps.news.analytics_export import (
    build_analytics_workbook,
    get_report_period,
    get_report_period_choices,
)

TZ = ZoneInfo("Asia/Qyzylorda")


@override_settings(USE_TZ=True, TIME_ZONE="Asia/Qyzylorda")
class AnalyticsExportTests(SimpleTestCase):
    def setUp(self):
        # Friday
        self.now = datetime(2026, 11, 27, 15, 30, tzinfo=TZ)
        translation.activate("en")
        self.addCleanup(translation.deactivate)

    def _rows(self, period):
        return [
            {
                "course_id": "course-v1:KazNU+TEST+2026",
                "course_name": "Test course",
                "course_period": "01.11.2026 – 30.11.2026",
                "active_users": 25,
                "finished_students": 12,
            },
            {
                "course_id": "course-v1:KazNU+IDLE+2026",
                "course_name": "Idle course",
                "course_period": "01.11.2026 – 30.11.2026",
                "active_users": 0,
                "finished_students": 0,
            },
        ]

    def test_week_on_friday_covers_monday_to_today(self):
        week = get_report_period("week", self.now)
        self.assertEqual(week.start, datetime(2026, 11, 23, tzinfo=TZ))
        self.assertEqual(week.end, self.now)
        self.assertEqual(
            week.date_label, "23.11.2026 (Monday) – 27.11.2026 (Friday, today)"
        )

    def test_week_on_monday_covers_only_monday(self):
        monday = datetime(2026, 11, 30, 9, 0, tzinfo=TZ)
        week = get_report_period("week", monday)
        self.assertEqual(week.start, datetime(2026, 11, 30, tzinfo=TZ))
        self.assertTrue(week.is_single_day)
        self.assertEqual(week.date_label, "30.11.2026 (Monday, today)")

    def test_month_and_half_year_start(self):
        month = get_report_period("month", self.now)
        half_year = get_report_period("half_year", self.now)
        self.assertEqual(month.start, datetime(2026, 11, 1, tzinfo=TZ))
        self.assertEqual(month.end, self.now)
        self.assertEqual(half_year.start, datetime(2026, 7, 1, tzinfo=TZ))

    def test_period_choices_show_dates(self):
        choices = dict(get_report_period_choices(self.now))
        self.assertEqual(choices["week"], "Current week · 23.11 – 27.11.2026")
        self.assertEqual(choices["month"], "Current month · 01.11 – 27.11.2026")

    def test_unknown_period_is_rejected(self):
        with self.assertRaises(ValueError):
            get_report_period("year", self.now)

    def test_workbook_contains_summary_table_totals_and_chart(self):
        period = get_report_period("week", self.now)
        workbook = build_analytics_workbook(self._rows(period), period, self.now)

        with ZipFile(BytesIO(workbook)) as archive:
            names = set(archive.namelist())
            self.assertIn("xl/charts/chart1.xml", names)
            for name in names:
                if name.endswith((".xml", ".rels")):
                    ElementTree.fromstring(archive.read(name))

            workbook_xml = archive.read("xl/workbook.xml").decode()
            self.assertIn('name="Report"', workbook_xml)
            self.assertIn('name="Top 10"', workbook_xml)

            report_xml = archive.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn("Course analytics report", report_xml)
            self.assertIn("23.11.2026 (Monday) – 27.11.2026 (Friday, today)", report_xml)
            self.assertIn("Test course", report_xml)
            self.assertIn("Registered", report_xml)
            self.assertIn("Total", report_xml)
            self.assertIn("<f>SUM(E9:E10)</f><v>25</v>", report_xml)

            chart_sheet_xml = archive.read("xl/worksheets/sheet2.xml").decode()
            # Courses without activity are not shown in the top list.
            self.assertNotIn("Idle course", chart_sheet_xml)
            chart_xml = archive.read("xl/charts/chart1.xml").decode()
            self.assertIn("'Top 10'!$A$5:$A$5", chart_xml)

    def test_workbook_is_translated(self):
        period = get_report_period("week", self.now)
        with translation.override("ru"):
            workbook = build_analytics_workbook(self._rows(period), period, self.now)
        with ZipFile(BytesIO(workbook)) as archive:
            for name in archive.namelist():
                if name.endswith((".xml", ".rels")):
                    ElementTree.fromstring(archive.read(name))

    def test_empty_workbook_explains_that_no_data_is_available(self):
        period = get_report_period("month", self.now)
        workbook = build_analytics_workbook([], period, self.now)

        with ZipFile(BytesIO(workbook)) as archive:
            self.assertNotIn("xl/drawings/drawing1.xml", archive.namelist())
            report_xml = archive.read("xl/worksheets/sheet1.xml").decode()
            charts_xml = archive.read("xl/worksheets/sheet2.xml").decode()
            self.assertIn("No data is available for the selected period.", report_xml)
            self.assertIn("No data to build the chart.", charts_xml)
