"""Tests for helpers of the staff course analytics page."""

from datetime import datetime
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from lms.djangoapps.news.views import _month_starts, _percent

TZ = ZoneInfo("Asia/Qyzylorda")


class AnalyzeHelpersTests(SimpleTestCase):
    def test_percent(self):
        assert _percent(1, 3) == 33.3
        assert _percent(5, 0) == 0

    def test_month_starts_cross_year(self):
        now = datetime(2026, 2, 15, 10, 30, tzinfo=TZ)
        months = _month_starts(now, 12)
        assert len(months) == 12
        assert months[0] == datetime(2025, 3, 1, tzinfo=TZ)
        assert months[-1] == datetime(2026, 2, 1, tzinfo=TZ)
        assert all(month.day == 1 and month.hour == 0 for month in months)
