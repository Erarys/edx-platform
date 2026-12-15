from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from common.djangoapps.edxmako.shortcuts import render_to_response
from .models import News
from .forms import NewsForm
from .sdg4.constants import NEWS_PREFIX
from django.contrib.auth.decorators import user_passes_test
from common.djangoapps.student.models import CourseEnrollment, UserProfile
from lms.djangoapps.certificates.data import CertificateStatuses
from lms.djangoapps.certificates.models import GeneratedCertificate
from lms.djangoapps.grades.models import PersistentCourseGrade
from opaque_keys import InvalidKeyError
from opaque_keys.edx.keys import CourseKey

import json
from django.utils import timezone
from collections import Counter
from openedx.core.djangoapps.content.course_overviews.models import CourseOverview
# from ..commerce.api.v1.models import Course
import logging
import jwt
import urllib.parse
import random
import unicodedata
from datetime import datetime, timedelta

from django.http import HttpResponseRedirect

from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings


from django.db.models.functions import ExtractYear, TruncMonth
from django.db.models import Avg, Count, Exists, Min, OuterRef, Q

from .analytics_export import (
    build_analytics_workbook,
    get_report_period_choices,
    get_report_period,
    get_report_rows,
)

logger = logging.getLogger(__name__)

def news_list(request):
    news = News.objects.exclude(content_type=News.ContentType.SDG4).exclude(title__startswith=NEWS_PREFIX)
    context = {
        'news_list': news,
        'create_url': reverse('news_create'),
    }
    return render_to_response('news/list.html', context, request=request)

def news_detail(request, news_id):  # используем news_id
    news = get_object_or_404(
        News.objects.exclude(content_type=News.ContentType.SDG4).exclude(title__startswith=NEWS_PREFIX),
        pk=news_id,
    )
    context = {
        'news': news,
        'list_url': reverse('news_list'),
    }
    return render_to_response('news/detail.html', context, request=request)


@user_passes_test(lambda u: u.is_staff)
def news_create(request):
    if request.method == 'POST':
        form = NewsForm(request.POST, request.FILES)
        if form.is_valid():
            news = form.save(commit=False)
            news.author = request.user
            news.moderation_status = News.ModerationStatus.PUBLISHED
            news.published_at = timezone.now()
            news.save()
            return redirect('news_list')
    else:
        form = NewsForm()

    context = {
        'form': form,
        'list_url': reverse('news_list'),
    }
    return render_to_response('news/form.html', context, request=request)

#
from django.utils.translation import get_language, gettext as _

FACULTY_TRANSLATIONS = {
    "Биология и биотехнология": {
        "kk": "Биология және биотехнология",
        "en": "Biology and Biotechnology",
    },
    "Востоковедение": {
        "kk": "Шығыстану",
        "en": "Oriental Studies",
    },
    "Высшая школа экономики и бизнеса": {
        "kk": "Экономика және бизнес жоғары мектебі",
        "en": "Higher School of Economics and Business",
    },
    "Довузовское образование": {
        "kk": "Жоғары оқу орнына дейінгі білім беру",
        "en": "Pre-university Education",
    },
    "Журналистика": {
        "kk": "Журналистика",
        "en": "Journalism",
    },
    "Офис академических и цифровых инноваций": {
        "kk": "Академиялық және цифрлық инновациялар кеңсесі",
        "en": "Office of Academic and Digital Innovations",
    },
    "Информационные технологии и искусственный интеллект": {
        "kk": "Ақпараттық технологиялар және жасанды интеллект",
        "en": "Information Technology and Artificial Intelligence",
    },
    "История": {
        "kk": "Тарих",
        "en": "History",
    },
    "Кластер инжиниринга и наукоемких технологий": {
        "kk": "Инжиниринг және жоғары технологиялар кластері",
        "en": "Cluster of Engineering and High Technologies",
    },
    "Механико-математический": {
        "kk": "Механика-математика",
        "en": "Mechanics and Mathematics",
    },
    "Физико-технический": {
        "kk": "Физика-техникалық",
        "en": "Physics and Technology",
    },
    "Филологический": {
        "kk": "Филология",
        "en": "Philology",
    },
    "Философии и политологии": {
        "kk": "Философия және саясаттану",
        "en": "Philosophy and Political Science",
    },
    "Химии и химической технологии": {
        "kk": "Химия және химиялық технологиялар",
        "en": "Chemistry and Chemical Technology",
    },
    "Юридический": {
        "kk": "Заң",
        "en": "Law",
    },
    "Международных отношений": {
        "kk": "Халықаралық қатынастар",
        "en": "International Relations",
    },
    "Медицины и здравоохранения": {
        "kk": "Медицина және денсаулық сақтау",
        "en": "Medicine and Healthcare",
    },
}

DIRECTION_TRANSLATIONS = {
    "Социальные науки, журналистика и информация": {
        "kk": "Әлеуметтік ғылымдар, журналистика және ақпарат",
        "en": "Social sciences, Journalism and Information",
    },
    "Естественные науки, математика и статистика": {
        "kk": "Жаратылыстану ғылымдары, математика және статистика",
        "en": "Natural Sciences, Mathematics and Statistics",
    },
    "Искусство и гуманитарные науки": {
        "kk": "Өнер және гуманитарлық ғылымдар",
        "en": "Arts and Humanities",
    },
    "Бизнес, управление и право": {
        "kk": "Бизнес, басқару және құқық",
        "en": "Business, Management and Law",
    },
    "Педагогические науки": {
        "kk": "Педагогикалық ғылымдар",
        "en": "Pedagogical sciences",
    },
    "Информационно-коммуникационные технологии": {
        "kk": "Ақпараттық-коммуникациялық технологиялар",
        "en": "Information and communication technologies",
    },
    "Инженерные, обрабатывающие и строительные отрасли": {
        "kk": "Инженерлік, өңдеу және құрылыс салалары",
        "en": "Engineering, manufacturing and construction branches",
    },
    "Здравоохранение": {
        "kk": "Денсаулық сақтау",
        "en": "Healthcare",
    },
}


def normalize_language_code():
    language = get_language() or "ru"
    return language.split("-")[0].split("_")[0]


def translate_faculty(value):
    if not value:
        return ""

    language = normalize_language_code()

    if language == "ru":
        return value

    return FACULTY_TRANSLATIONS.get(value, {}).get(language, value)


def translate_direction(value):
    if not value:
        return ""

    language = normalize_language_code()

    if language == "ru":
        return value

    return DIRECTION_TRANSLATIONS.get(value, {}).get(language, value)
#


def _normalize_course_identity_value(value):
    """Normalize editable course metadata before using it for grouping."""
    if not value:
        return ""
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def _course_group_key(course):
    """Return the fields that must match for records to be runs of one course."""
    return (
        course.id.org,
        course.id.course,
        _normalize_course_identity_value(course.display_name),
        _normalize_course_identity_value(course.faculty),
        _normalize_course_identity_value(course.directions),
        _normalize_course_identity_value(course.language),
    )


def _deduplicate_courses(courses):
    """Keep the first (normally newest) course from each course group."""
    unique_courses = []
    seen_groups = set()
    for course in courses:
        group_key = _course_group_key(course)
        if group_key not in seen_groups:
            seen_groups.add(group_key)
            unique_courses.append(course)
    return unique_courses


ANALYTICS_EXCLUDED_ORGS = ["Test_kaznu", "rty", "123", "Demo"]
ANALYTICS_EXCLUDED_NAMES = ["AI Tools in Action: Boosting Productivity with Modern Workflows"]
TREND_MONTHS = 12
RECENT_DAYS = 30


def _percent(part, whole):
    return round(part * 100 / whole, 1) if whole else 0


def _month_starts(now, count):
    """First moments of the last `count` calendar months, oldest first."""
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    months = [month]
    for _index in range(count - 1):
        month = (month - timedelta(days=1)).replace(day=1)
        months.append(month)
    return list(reversed(months))


def _monthly_counts(queryset, field, months, now):
    rows = (
        queryset.filter(**{f"{field}__gte": months[0], f"{field}__lte": now})
        .order_by()
        .annotate(month=TruncMonth(field, tzinfo=now.tzinfo))
        .values("month")
        .annotate(total=Count("id"))
    )
    counts = {(row["month"].year, row["month"].month): row["total"] for row in rows if row["month"]}
    return [counts.get((month.year, month.month), 0) for month in months]


def _course_activity(year_runs, now):
    """
    Learner metrics per run for the given runs, plus distinct learners per course group.

    Certificates count only learners enrolled in the same run, like course_details.
    """
    run_ids = [run.id for run in year_runs]
    if not run_ids:
        return {}, {}, 0
    enrollments = CourseEnrollment.objects.filter(course_id__in=run_ids).order_by()
    per_run = {
        str(row["course_id"]): {"learners": row["learners"], "recent": row["recent"]}
        for row in enrollments.values("course_id").annotate(
            learners=Count("user_id", distinct=True),
            recent=Count(
                "user_id",
                filter=Q(created__gte=now - timedelta(days=RECENT_DAYS), created__lte=now),
                distinct=True,
            ),
        )
    }
    matching_enrollment = CourseEnrollment.objects.filter(
        course_id=OuterRef("course_id"), user_id=OuterRef("user_id"),
    )
    certificates = {
        str(row["course_id"]): row["certificates"]
        for row in GeneratedCertificate.objects.filter(
            Exists(matching_enrollment),
            course_id__in=run_ids,
            status=CertificateStatuses.downloadable,
        ).order_by().values("course_id").annotate(certificates=Count("user_id", distinct=True))
    }
    for run_id, count in certificates.items():
        per_run.setdefault(run_id, {"learners": 0, "recent": 0})["certificates"] = count

    # A learner can be in several runs of one course: count such groups distinctly,
    # so the list matches the course details page for the same runs.
    runs_by_group = {}
    for run in year_runs:
        runs_by_group.setdefault(_course_group_key(run), []).append(run.id)
    distinct_by_group = {}
    for group_key, group_run_ids in runs_by_group.items():
        if len(group_run_ids) > 1:
            group_enrollments = CourseEnrollment.objects.filter(course_id__in=group_run_ids).order_by()
            distinct_by_group[group_key] = group_enrollments.aggregate(
                learners=Count("user_id", distinct=True),
                recent=Count(
                    "user_id",
                    filter=Q(created__gte=now - timedelta(days=RECENT_DAYS), created__lte=now),
                    distinct=True,
                ),
            )
            distinct_by_group[group_key]["certificates"] = GeneratedCertificate.objects.filter(
                Exists(matching_enrollment),
                course_id__in=group_run_ids,
                status=CertificateStatuses.downloadable,
            ).order_by().aggregate(total=Count("user_id", distinct=True))["total"]

    unique_learners = enrollments.aggregate(total=Count("user_id", distinct=True))["total"]
    return per_run, distinct_by_group, unique_learners


@user_passes_test(lambda u: u.is_staff)
def analyze(request):
    now = timezone.now()
    current_year = timezone.localtime(now).year

    all_courses_qs = (
        CourseOverview.objects
        .exclude(org__in=ANALYTICS_EXCLUDED_ORGS)
        .exclude(display_name__in=ANALYTICS_EXCLUDED_NAMES)
    )
    # Count each normalized nonempty title once.
    unique_course_names = {
        _normalize_course_identity_value(name)
        for name in all_courses_qs.values_list("display_name", flat=True)
        if name and name.strip()
    }

    max_year = current_year + 1
    courses_by_year = [
        {"year": row["year"], "total": row["total"]}
        for row in (
            all_courses_qs
            .exclude(start__isnull=True)
            .filter(start__year__lte=max_year)
            .annotate(year=ExtractYear("start"))
            .values("year")
            .annotate(total=Count("id"))
            .order_by("year")
        )
    ]
    available_years = sorted({row["year"] for row in courses_by_year} | {current_year}, reverse=True)

    try:
        selected_year = int(request.GET.get("year", current_year))
    except (TypeError, ValueError):
        selected_year = current_year
    if selected_year not in available_years:
        selected_year = current_year

    local_now = timezone.localtime(now)
    year_start = local_now.replace(
        year=selected_year, month=1, day=1, hour=0, minute=0, second=0, microsecond=0,
    )
    next_year_start = year_start.replace(year=selected_year + 1)

    # Keep one row per course; its metrics cover all of its runs started that year.
    year_runs = sorted(
        all_courses_qs.filter(start__gte=year_start, start__lt=next_year_start),
        key=lambda course: course.start,
        reverse=True,
    )
    year_courses = _deduplicate_courses(year_runs)
    runs_in_year_by_group = {}
    for run in year_runs:
        runs_in_year_by_group.setdefault(_course_group_key(run), []).append(run)

    faculty_counter = Counter(course.faculty for course in year_courses if course.faculty)
    directions_counter = Counter(course.directions for course in year_courses if course.directions)
    language_counter = Counter(course.language for course in year_courses if course.language)
    courses_by_faculty = faculty_counter.most_common(12)
    courses_by_directions = directions_counter.most_common(12)

    # Do not combine courses that share an ID but differ by name or learning metadata.
    course_run_counts = Counter(_course_group_key(course) for course in all_courses_qs)

    per_run, distinct_by_group, unique_learners = _course_activity(year_runs, now)

    courses_json = []
    total_enrollments = total_certificates = total_recent = 0
    for course in year_courses:
        group_key = _course_group_key(course)
        group_runs = runs_in_year_by_group.get(group_key, [course])
        if group_key in distinct_by_group:
            metrics = distinct_by_group[group_key]
        else:
            metrics = per_run.get(str(course.id), {})
        learners = metrics.get("learners", 0) or 0
        certificates = metrics.get("certificates", 0) or 0
        recent = metrics.get("recent", 0) or 0
        total_enrollments += learners
        total_certificates += certificates
        total_recent += recent

        details_url = reverse("course_details", kwargs={"course_id": str(course.id)})
        if len(group_runs) > 1:
            details_url += "?" + urllib.parse.urlencode(
                [("selection", "1")] + [("run", str(run.id)) for run in group_runs]
            )
        courses_json.append({
            "id": str(course.id),
            "display_name": course.display_name or str(course.id),
            "faculty": translate_faculty(course.faculty),
            "directions": translate_direction(course.directions),
            "language": course.language or "",
            "start": course.start.strftime("%d.%m.%Y") if course.start else "",
            "start_sort": course.start.isoformat() if course.start else "",
            "run_count": course_run_counts.get(group_key, 1),
            "year_runs": len(group_runs),
            "learners": learners,
            "recent": recent,
            "certificates": certificates,
            "completion": _percent(certificates, learners),
            "url": details_url,
        })

    missing_counts = {
        "faculty": sum(1 for course in year_courses if not course.faculty),
        "directions": sum(1 for course in year_courses if not course.directions),
        "language": sum(1 for course in year_courses if not course.language),
    }

    # Platform-wide enrollments and certificates for the last 12 months.
    months = _month_starts(local_now, TREND_MONTHS)
    platform_course_ids = list(all_courses_qs.values_list("id", flat=True))
    trend_enrollments = _monthly_counts(
        CourseEnrollment.objects.filter(course_id__in=platform_course_ids), "created", months, local_now,
    )
    trend_certificates = _monthly_counts(
        GeneratedCertificate.objects.filter(
            course_id__in=platform_course_ids, status=CertificateStatuses.downloadable,
        ),
        "created_date", months, local_now,
    )

    context = {
        "courses_count": len(unique_course_names),
        "current_year": selected_year,
        "is_current_year": selected_year == current_year,
        "available_years": available_years,
        "current_year_courses_count": len(year_courses),
        "faculty_count": len(faculty_counter),
        "directions_count": len(directions_counter),
        "generated_at": local_now.strftime("%d.%m.%Y %H:%M"),

        "unique_learners": unique_learners,
        "total_enrollments": total_enrollments,
        "total_recent": total_recent,
        "total_certificates": total_certificates,
        "completion_rate": _percent(total_certificates, total_enrollments),
        "recent_days": RECENT_DAYS,
        "courses_without_learners": sum(1 for row in courses_json if not row["learners"]),
        "missing_counts": missing_counts,

        "language_summary": [
            {"label": language, "total": total} for language, total in language_counter.most_common()
        ],
        "faculty_labels": json.dumps([translate_faculty(name) for name, _total in courses_by_faculty], ensure_ascii=False),
        "faculty_data": json.dumps([total for _name, total in courses_by_faculty]),
        "directions_labels": json.dumps(
            [translate_direction(name) for name, _total in courses_by_directions], ensure_ascii=False,
        ),
        "directions_data": json.dumps([total for _name, total in courses_by_directions]),
        "year_labels": json.dumps([row["year"] for row in courses_by_year]),
        "year_data": json.dumps([row["total"] for row in courses_by_year]),
        "trend_labels": json.dumps([month.strftime("%m.%Y") for month in months]),
        "trend_enrollments": json.dumps(trend_enrollments),
        "trend_certificates": json.dumps(trend_certificates),

        "courses_json": json.dumps(courses_json, ensure_ascii=False),
        "report_download_url": reverse("analytics_report_download"),
        "report_periods": get_report_period_choices(),
    }

    return render_to_response("news/analyze.html", context, request=request)


@user_passes_test(lambda u: u.is_staff)
def download_analytics_report(request):
    """Download course analytics for the selected current calendar period."""
    try:
        period = get_report_period(request.GET.get("period", "week"))
    except ValueError:
        return HttpResponseBadRequest(_("Select a valid report period."))

    report_rows = get_report_rows(period)
    workbook = build_analytics_workbook(report_rows, period)
    filename = f"course_analytics_{period.key}_{period.filename_label}.xlsx"
    response = HttpResponse(
        workbook,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


@user_passes_test(lambda u: u.is_staff)
def course_details(request, course_id):
    """Aggregate selected runs of the same course, deduplicating learner totals."""
    try:
        course_key = CourseKey.from_string(course_id)
    except InvalidKeyError as exc:
        raise Http404("Invalid course ID") from exc

    course = get_object_or_404(CourseOverview, id=course_key)
    # Match the stable course ID and normalized learning metadata. This prevents
    # unrelated courses that reused an ID from being merged into the statistics.
    course_group_key = _course_group_key(course)
    available_runs_by_id = {}
    for run in CourseOverview.objects.filter(org=course_key.org).order_by("-start", "id"):
        if _course_group_key(run) == course_group_key:
            available_runs_by_id.setdefault(str(run.id), run)
    available_runs = list(available_runs_by_id.values())
    available_ids = {str(run.id) for run in available_runs}
    if request.GET.get("scope") == "all":
        selected_ids = available_ids
    elif "selection" in request.GET or "run" in request.GET:
        selected_ids = set(request.GET.getlist("run"))
        if not selected_ids or not selected_ids.issubset(available_ids):
            return HttpResponseBadRequest(_("Select at least one valid run of this course."))
    else:
        selected_ids = {str(course_key)}
    selected_runs = [run for run in available_runs if str(run.id) in selected_ids]
    selected_keys = [run.id for run in selected_runs]
    # A single selection displays that run's metadata and course link.
    if len(selected_runs) == 1:
        course = selected_runs[0]
    now = timezone.now()
    enrollments = CourseEnrollment.objects.filter(course_id__in=selected_keys).order_by()
    enrollment_stats = enrollments.aggregate(
        total=Count("user_id", distinct=True),
        enrollment_records=Count("id"),
        first_enrollment=Min("created"),
        active=Count("user_id", filter=Q(is_active=True), distinct=True),
        recent=Count("user_id", filter=Q(created__gte=now - timedelta(days=30), created__lte=now), distinct=True),
    )
    # Use the same enrollment population for outcomes and their denominators.
    # Match BOTH the learner and run, not just enrollment in any selected run.
    matching_enrollment = CourseEnrollment.objects.filter(
        course_id=OuterRef("course_id"), user_id=OuterRef("user_id"),
    )
    certificate_stats = GeneratedCertificate.objects.filter(
        Exists(matching_enrollment),
        course_id__in=selected_keys,
        status=CertificateStatuses.downloadable,
    ).aggregate(recipients=Count("user_id", distinct=True), issued=Count("id"))
    certificate_count = certificate_stats["recipients"]
    grade_stats = PersistentCourseGrade.objects.filter(
        Exists(matching_enrollment),
        course_id__in=selected_keys,
    ).aggregate(
        recorded=Count("user_id", distinct=True),
        passed=Count("user_id", filter=Q(passed_timestamp__isnull=False), distinct=True),
        average=Avg("percent_grade"),
    )
    first_enrollment = enrollment_stats.pop("first_enrollment")
    total = enrollment_stats["total"]
    stats = {
        **enrollment_stats,
        "inactive": total - enrollment_stats["active"],
        "certificates": certificate_count,
        "issued_certificates": certificate_stats["issued"],
        "certificate_rate": round(certificate_count * 100 / total, 1) if total else 0,
        "grades_recorded": grade_stats["recorded"],
        "passed": grade_stats["passed"],
        "average_grade": round(grade_stats["average"] * 100, 1) if grade_stats["average"] is not None else None,
    }

    # Include the complete enrollment history, with empty calendar months filled in.
    current_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month = min(first_enrollment or now, now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    months = []
    while month <= current_month:
        months.append(month)
        month = (month + timedelta(days=32)).replace(day=1)
    monthly_counts = {
        (row["month"].year, row["month"].month): row["total"]
        for row in enrollments.filter(created__gte=months[0], created__lte=now)
        .annotate(month=TruncMonth("created", tzinfo=now.tzinfo))
        .values("month")
        .annotate(total=Count("id"))
        .order_by("month")
    }
    peak = max(monthly_counts.values(), default=0)
    enrollment_history = []
    for month in months:
        count = monthly_counts.get((month.year, month.month), 0)
        enrollment_history.append({
            "label": month.strftime("%m.%Y"),
            "total": count,
            "height": round(count * 100 / peak, 1) if peak else 0,
        })

    context = {
        "course": course,
        "available_runs": available_runs,
        "selected_ids": selected_ids,
        "selected_runs": selected_runs,
        "selection_url": reverse("course_details", kwargs={"course_id": str(course_key)}),
        "stats": stats,
        "faculty": translate_faculty(course.faculty),
        "directions": translate_direction(course.directions),
        "enrollment_history": enrollment_history,
        "history_total": sum(row["total"] for row in enrollment_history),
        "analysis_url": reverse("analyze"),
        "course_url": reverse("about_course", kwargs={"course_id": str(course.id)}),
        "generated_at": timezone.localtime(now).strftime("%d.%m.%Y %H:%M"),
    }
    return render_to_response("news/course_details.html", context, request=request)



PROCTORING_URL = "https://farabi-proctoring.kaznu.kz/integration/simple/kaznu_open/start/"

def go_to_exam(request):
    SECRET_KEY = str(settings.PROCTORING_API_KEY)
    # ✅ 1. Берем данные из frontend
    user_id = request.user.id
    username = request.user.username
    unit_url = request.GET.get("unit_url", "/")
    course_name = request.GET.get("course_name", "empty")
    section_name = request.GET.get("section_name", "empty")


    # можно взять реальные данные если нужно
    try:
        name = request.user.profile.name.strip()
        parts = name.split(maxsplit=1)

        firstname = parts[0] if len(parts) > 0 else ""
        lastname = parts[1] if len(parts) > 1 else ""
    except:
        firstname, lastname = "None", "None"

    exam_id = random.randint(10**7, 10**8 - 1)
    session_id = random.randint(10**10, 10**11 - 1)
    exam_name = f"Экзамен по {course_name}"
    request.session["proctoring_session_id"] = session_id
    logger.info(f"my-log: exam start {session_id}")


    # 2. Время
    now = datetime.utcnow()
    start_iso = now.isoformat() + "Z"
    end_iso = (now + timedelta(hours=2)).isoformat() + "Z"

    # ✅ 3. Payload с динамическим возвратом
    payload = {
        "userId": user_id,
        "lastName": lastname,
        "firstName": firstname,
        "thirdName": username,
        "language": "ru",
        "accountName": "kaznu_open",
        "examId": exam_id,
        "examName": exam_name,
        "duration": 30,
        "schedule": False,
        "proctoring": "online",
        "examDesc": f"<b>Курс:</b> {course_name}<br><b>Модуль:</b> {section_name}<br><br>Ссылка на задание</b> {unit_url}",
        "rules": {
            "websites": True,
            "look_away": True,
            "move_away": False,
            "voices": True,
        },
        "startDate": start_iso,
        "endDate": end_iso,
        "sessionId": session_id,

        # 🔥 ВАЖНО: возвращаем туда откуда пришли
        "sessionUrl": unit_url,
        "redirectUrl": unit_url,
    }

    # 4. JWT
    token = jwt.encode(payload, SECRET_KEY, algorithm="HS256")

    # 5. URL
    encoded_token = urllib.parse.quote(token)
    final_url = f"{PROCTORING_URL}?token={encoded_token}"

    logger.info(f"my-log: request get {request.GET}")

    return HttpResponseRedirect(final_url)


def finish_exam(request):
    session_id = request.session.get("proctoring_session_id")
    logger.info(f"my-log: exam finished {session_id}")

    redirect_url = request.GET.get("redirectUrl", "/")
    logger.info(f"my-log: exam finished {redirect_url}")

    url = f"https://farabi-proctoring.kaznu.kz/integration/simple/kaznu_open/finish/{session_id}/?redirectUrl={redirect_url}"

    return HttpResponseRedirect(url)
