from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import stripe
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from web.models import Course, Enrollment, Payment, Subject


@override_settings(STRIPE_WEBHOOK_SECRET="whsec_test_secret")
class StripeWebhookTests(TestCase):
    """Tests for the Stripe webhook endpoint and payment event handlers."""

    def setUp(self):
        self.subject = Subject.objects.create(
            name="Computer Science",
            slug="computer-science",
            description="CS courses",
            icon="fas fa-laptop-code",
        )
        self.teacher = User.objects.create_user(
            username="webhook_teacher",
            email="wteacher@example.com",
            password="teacherpass123",
        )
        self.teacher.profile.is_teacher = True
        self.teacher.profile.save()

        self.student = User.objects.create_user(
            username="webhook_student",
            email="wstudent@example.com",
            password="studentpass123",
        )

        self.course = Course.objects.create(
            title="Stripe Tested Course",
            slug="stripe-tested-course",
            teacher=self.teacher,
            description="Course for webhook tests",
            learning_objectives="Learn Stripe testing",
            prerequisites="None",
            price=Decimal("49.99"),
            allow_individual_sessions=False,
            max_students=25,
            subject=self.subject,
            level="beginner",
        )
        self.url = reverse("stripe_webhook")

    def _make_payment_intent(self, intent_id="pi_test_123", amount=4999, currency="usd"):
        return SimpleNamespace(
            id=intent_id,
            amount=amount,
            currency=currency,
            metadata={"course_id": str(self.course.id), "user_id": str(self.student.id)},
        )

    @patch("web.views.stripe.Webhook.construct_event", side_effect=ValueError("Invalid payload"))
    def test_invalid_payload_returns_400(self, _mock_construct):
        response = self.client.post(
            self.url,
            data=b"not-valid-json",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="sig_header",
        )
        self.assertEqual(response.status_code, 400)

    @patch(
        "web.views.stripe.Webhook.construct_event",
        side_effect=stripe.error.SignatureVerificationError("Bad sig", "sig_header"),
    )
    def test_invalid_signature_returns_400(self, _mock_construct):
        response = self.client.post(
            self.url,
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="bad_sig",
        )
        self.assertEqual(response.status_code, 400)

    @patch("web.views.notify_teacher_new_enrollment")
    @patch("web.views.send_enrollment_confirmation")
    @patch("web.views.stripe.Webhook.construct_event")
    def test_payment_intent_succeeded_enrolls_student_and_records_payment(
        self, mock_construct, mock_confirm, mock_notify
    ):
        payment_intent = self._make_payment_intent(intent_id="pi_success_1", amount=4999, currency="usd")
        mock_construct.return_value = SimpleNamespace(
            type="payment_intent.succeeded",
            data=SimpleNamespace(object=payment_intent),
        )

        response = self.client.post(
            self.url,
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="valid_sig",
        )
        self.assertEqual(response.status_code, 200)

        enrollment = Enrollment.objects.get(student=self.student, course=self.course)
        self.assertEqual(enrollment.status, "approved")

        payment = Payment.objects.get(stripe_payment_intent_id="pi_success_1")
        self.assertEqual(payment.enrollment, enrollment)
        self.assertEqual(payment.amount, Decimal("49.99"))
        self.assertEqual(payment.currency, "USD")
        self.assertEqual(payment.status, "completed")

        mock_confirm.assert_called_once_with(enrollment)
        mock_notify.assert_called_once_with(enrollment)

    @patch("web.views.notify_teacher_new_enrollment")
    @patch("web.views.send_enrollment_confirmation")
    @patch("web.views.stripe.Webhook.construct_event")
    def test_payment_intent_succeeded_approves_existing_pending_enrollment(
        self, mock_construct, _mock_confirm, _mock_notify
    ):
        existing = Enrollment.objects.create(student=self.student, course=self.course, status="pending")
        payment_intent = self._make_payment_intent(intent_id="pi_success_2")
        mock_construct.return_value = SimpleNamespace(
            type="payment_intent.succeeded",
            data=SimpleNamespace(object=payment_intent),
        )

        response = self.client.post(
            self.url,
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="valid_sig",
        )
        self.assertEqual(response.status_code, 200)
        existing.refresh_from_db()
        self.assertEqual(existing.status, "approved")
        self.assertEqual(Enrollment.objects.filter(student=self.student, course=self.course).count(), 1)

    @patch("web.views.stripe.Webhook.construct_event")
    def test_payment_intent_failed_marks_enrollment_pending(self, mock_construct):
        enrollment = Enrollment.objects.create(student=self.student, course=self.course, status="approved")
        payment_intent = self._make_payment_intent(intent_id="pi_fail_1")
        mock_construct.return_value = SimpleNamespace(
            type="payment_intent.payment_failed",
            data=SimpleNamespace(object=payment_intent),
        )

        response = self.client.post(
            self.url,
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="valid_sig",
        )
        self.assertEqual(response.status_code, 200)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, "pending")

    @patch("web.views.stripe.Webhook.construct_event")
    def test_payment_intent_failed_missing_records_returns_200(self, mock_construct):
        payment_intent = SimpleNamespace(
            id="pi_fail_missing",
            metadata={"course_id": "999999", "user_id": "999999"},
        )
        mock_construct.return_value = SimpleNamespace(
            type="payment_intent.payment_failed",
            data=SimpleNamespace(object=payment_intent),
        )

        response = self.client.post(
            self.url,
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="valid_sig",
        )
        self.assertEqual(response.status_code, 200)

    @patch("web.views.stripe.Webhook.construct_event")
    def test_unhandled_event_type_returns_200(self, mock_construct):
        mock_construct.return_value = SimpleNamespace(
            type="customer.created",
            data=SimpleNamespace(object=SimpleNamespace()),
        )

        response = self.client.post(
            self.url,
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="valid_sig",
        )
        self.assertEqual(response.status_code, 200)
