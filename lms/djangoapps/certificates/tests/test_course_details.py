"""Tests for learner history and module progress on certificate pages."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from lms.djangoapps.certificates.views.webview import (
    _course_progress_from_blocks,
    _short_date,
    _update_learner_course_context,
)


class FakeBlockData:
    """Minimal block tree used to verify the progress aggregation rules."""

    def __init__(self, children, fields):
        self.children = children
        self.fields = fields

    def get_children(self, key):
        return self.children.get(key, [])

    def get_xblock_field(self, key, field, default=None):
        return self.fields.get((key, field), default)


class CourseProgressDetailsTests(TestCase):
    def test_progress_is_grouped_by_course_section(self):
        blocks = FakeBlockData(
            children={
                "course": ["module-1", "module-2"],
                "module-1": ["subsection-1"],
                "subsection-1": ["unit-1", "unit-2", "unit-3"],
                "module-2": ["subsection-2"],
                "subsection-2": [],
            },
            fields={
                ("module-1", "display_name"): "Introduction",
                ("module-2", "display_name"): "Final module",
                ("unit-1", "complete"): True,
                ("unit-2", "complete"): False,
                ("unit-3", "contains_gated_content"): True,
            },
        )

        progress = _course_progress_from_blocks(blocks, "course")

        self.assertEqual(progress["complete_count"], 1)
        self.assertEqual(progress["available_count"], 2)
        self.assertEqual(progress["locked_count"], 1)
        self.assertEqual(progress["progress_percent"], 50)
        self.assertEqual(
            progress["modules"][0],
            {
                "name": "Introduction",
                "complete_count": 1,
                "available_count": 2,
                "locked_count": 1,
                "progress_percent": 50,
            },
        )
        self.assertIsNone(progress["modules"][1]["progress_percent"])

    def test_short_date_localizes_aware_datetime(self):
        self.assertEqual(
            _short_date(datetime(2026, 12, 9, 8, 30, tzinfo=UTC)), "09.12.2026"
        )
        self.assertIsNone(_short_date(None))

    @patch("lms.djangoapps.certificates.views.webview._course_progress")
    @patch("lms.djangoapps.certificates.views.webview.CourseEnrollment.get_enrollment")
    def test_email_is_only_added_for_certificate_owner(
        self, get_enrollment, get_progress
    ):
        get_enrollment.return_value = SimpleNamespace(
            created=datetime(2026, 1, 12, tzinfo=UTC)
        )
        get_progress.return_value = {"modules": [], "progress_percent": None}
        course = SimpleNamespace(id="course-key", start=None, end=None)
        user = SimpleNamespace(id=7, email="learner@example.com")
        certificate = SimpleNamespace(user_id=7)

        owner_context = {}
        owner_request = SimpleNamespace(
            user=SimpleNamespace(is_authenticated=True, id=7)
        )
        _update_learner_course_context(
            owner_request, owner_context, course, user, certificate
        )
        self.assertEqual(owner_context["learner_email"], "learner@example.com")
        self.assertEqual(owner_context["learner_enrollment_date"], "12.01.2026")

        public_context = {}
        public_request = SimpleNamespace(
            user=SimpleNamespace(is_authenticated=False, id=None)
        )
        _update_learner_course_context(
            public_request, public_context, course, user, certificate
        )
        self.assertIsNone(public_context["learner_email"])
