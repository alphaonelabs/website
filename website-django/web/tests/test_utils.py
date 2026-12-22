from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase
from django.utils import timezone

from web.calendar_sync import (
    generate_google_calendar_link,
    generate_ical_feed,
    generate_outlook_calendar_link,
)
from web.models import ForumCategory, ForumTopic, Notification, Profile


class NotificationTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher", email="teacher@example.com", password="teacherpass123"
        )
        self.student = User.objects.create_user(
            username="student", email="student@example.com", password="studentpass123"
        )
        self.teacher_profile, _ = Profile.objects.get_or_create(user=self.teacher, defaults={"is_teacher": True})
        self.student_profile, _ = Profile.objects.get_or_create(user=self.student, defaults={"is_teacher": False})

    def test_notification_creation_defaults_and_str(self):
        notif = Notification.objects.create(
            user=self.student,
            title="Welcome",
            message="Welcome to Alpha One Labs!",
        )
        self.assertEqual(notif.notification_type, "info")
        self.assertFalse(notif.read)
        self.assertEqual(str(notif), "Welcome - student")

    def test_mark_notification_read(self):
        notif = Notification.objects.create(
            user=self.teacher,
            title="Reminder",
            message="Session starts soon",
            notification_type="warning",
        )
        notif.read = True
        notif.save()
        notif.refresh_from_db()
        self.assertTrue(notif.read)
        self.assertEqual(notif.notification_type, "warning")


class RecommendationTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher", email="teacher@example.com", password="teacherpass123"
        )
        self.student = User.objects.create_user(
            username="student", email="student@example.com", password="studentpass123"
        )
        self.teacher_profile, _ = Profile.objects.get_or_create(user=self.teacher)
        self.teacher_profile.is_teacher = True
        self.teacher_profile.save()
        self.student_profile, _ = Profile.objects.get_or_create(user=self.student)

    def test_profiles_distinguish_teacher_and_student_roles(self):
        self.assertTrue(self.teacher_profile.is_teacher)
        self.assertFalse(self.student_profile.is_teacher)


class CalendarSyncTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher", email="teacher@example.com", password="teacherpass123"
        )
        self.student = User.objects.create_user(
            username="student", email="student@example.com", password="studentpass123"
        )
        self.teacher_profile, _ = Profile.objects.get_or_create(user=self.teacher)
        self.teacher_profile.is_teacher = True
        self.teacher_profile.save()
        self.student_profile, _ = Profile.objects.get_or_create(user=self.student)

    def test_generate_ical_feed_returns_valid_vcalendar(self):
        ical = generate_ical_feed(self.student)
        self.assertIn(b"BEGIN:VCALENDAR", ical)
        self.assertIn(b"END:VCALENDAR", ical)

    def test_generate_google_and_outlook_calendar_links(self):
        start = timezone.now() + timedelta(days=1)
        end = start + timedelta(hours=1)
        fake_session = SimpleNamespace(
            title="Python Office Hours",
            description="Weekly Q&A",
            start_time=start,
            end_time=end,
            is_virtual=True,
            location="",
            meeting_link="https://meet.example.com/room",
            course=SimpleNamespace(title="Python 101"),
        )
        google_url = generate_google_calendar_link(fake_session)
        outlook_url = generate_outlook_calendar_link(fake_session)
        self.assertIn("calendar.google.com", google_url)
        self.assertIn("Python", google_url)
        self.assertIn("outlook.live.com", outlook_url)
        self.assertIn("Python", outlook_url)


class ForumTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher", email="teacher@example.com", password="teacherpass123"
        )
        self.student = User.objects.create_user(
            username="student", email="student@example.com", password="studentpass123"
        )
        self.teacher_profile, _ = Profile.objects.get_or_create(user=self.teacher, defaults={"is_teacher": True})
        self.student_profile, _ = Profile.objects.get_or_create(user=self.student, defaults={"is_teacher": False})

    def test_forum_category_auto_generates_slug(self):
        category = ForumCategory.objects.create(
            name="General Discussion",
            description="Talk about anything",
            icon="fa-comments",
        )
        self.assertEqual(category.slug, "general-discussion")
        self.assertEqual(str(category), "General Discussion")

    def test_forum_topic_initial_votes_and_anonymous_user_vote(self):
        category = ForumCategory.objects.create(
            name="Help Desk",
            description="Ask questions",
            slug="help-desk",
            icon="fa-question",
        )
        topic = ForumTopic.objects.create(
            title="How do I start?",
            content="Looking for beginner resources.",
            category=category,
            author=self.student,
        )
        self.assertEqual(topic.upvote_count(), 0)
        self.assertEqual(topic.downvote_count(), 0)
        self.assertEqual(topic.vote_score(), 0)
        self.assertIsNone(topic.user_vote(AnonymousUser()))
