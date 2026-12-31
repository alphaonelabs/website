from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from web.models import Quiz, QuizOption, QuizQuestion, Subject, UserQuiz


class QuizEngineTests(TestCase):
    """Unit and end-to-end flow tests for the quiz engine."""

    def setUp(self):
        self.subject = Subject.objects.create(
            name="Mathematics",
            slug="mathematics",
            description="Math quizzes",
            icon="fas fa-calculator",
        )
        self.creator = User.objects.create_user(
            username="quiz_creator",
            email="creator@example.com",
            password="creatorpass123",
        )
        self.student = User.objects.create_user(
            username="quiz_student",
            email="student@example.com",
            password="studentpass123",
        )

    def _create_published_quiz(self, *, max_attempts=3, allow_anonymous=False):
        quiz = Quiz.objects.create(
            title="Algebra Basics",
            description="Test your algebra skills",
            creator=self.creator,
            subject=self.subject,
            status="published",
            max_attempts=max_attempts,
            allow_anonymous=allow_anonymous,
            passing_score=70,
        )
        q1 = QuizQuestion.objects.create(
            quiz=quiz,
            text="What is 2 + 2?",
            question_type="multiple",
            points=2,
            order=1,
        )
        opt_correct = QuizOption.objects.create(question=q1, text="4", is_correct=True, order=1)
        QuizOption.objects.create(question=q1, text="5", is_correct=False, order=2)

        q2 = QuizQuestion.objects.create(
            quiz=quiz,
            text="Is 10 > 3?",
            question_type="true_false",
            points=1,
            order=2,
        )
        tf_correct = QuizOption.objects.create(question=q2, text="True", is_correct=True, order=1)
        QuizOption.objects.create(question=q2, text="False", is_correct=False, order=2)
        return quiz, q1, opt_correct, q2, tf_correct

    def test_quiz_list_and_create_quiz_flow(self):
        self.client.force_login(self.creator)
        list_resp = self.client.get(reverse("quiz_list"))
        self.assertEqual(list_resp.status_code, 200)

        create_resp = self.client.post(
            reverse("create_quiz"),
            {
                "title": "Geometry 101",
                "description": "Shapes and angles",
                "subject": self.subject.id,
                "status": "published",
                "passing_score": 70,
            },
        )
        self.assertEqual(create_resp.status_code, 302)
        quiz = Quiz.objects.get(title="Geometry 101")
        self.assertEqual(quiz.creator, self.creator)
        self.assertTrue(quiz.share_code)

        detail_resp = self.client.get(reverse("quiz_detail", args=[quiz.id]))
        self.assertEqual(detail_resp.status_code, 200)

    def test_non_owner_cannot_update_or_delete_quiz(self):
        quiz, _, _, _, _ = self._create_published_quiz()
        self.client.force_login(self.student)

        update_resp = self.client.get(reverse("update_quiz", args=[quiz.id]))
        self.assertEqual(update_resp.status_code, 403)

        delete_resp = self.client.post(reverse("delete_quiz", args=[quiz.id]))
        self.assertEqual(delete_resp.status_code, 403)
        self.assertTrue(Quiz.objects.filter(id=quiz.id).exists())

    def test_e2e_take_quiz_submit_and_view_results(self):
        quiz, q1, opt_correct, q2, tf_correct = self._create_published_quiz()
        self.client.force_login(self.student)

        # Step 1: Load quiz page
        get_resp = self.client.get(reverse("take_quiz", args=[quiz.id]))
        self.assertEqual(get_resp.status_code, 200)

        # Step 2: Submit answers
        submit_resp = self.client.post(
            reverse("take_quiz", args=[quiz.id]),
            {
                f"question_{q1.id}": [str(opt_correct.id)],
                f"question_{q2.id}": str(tf_correct.id),
            },
        )
        self.assertEqual(submit_resp.status_code, 302)

        attempt = UserQuiz.objects.filter(quiz=quiz, user=self.student, completed=True).first()
        self.assertIsNotNone(attempt)
        self.assertEqual(attempt.score, 100)

        # Step 3: View quiz results page
        results_resp = self.client.get(reverse("quiz_results", args=[attempt.id]))
        self.assertEqual(results_resp.status_code, 200)

    def test_max_attempts_enforced(self):
        quiz, _, _, _, _ = self._create_published_quiz(max_attempts=1)
        UserQuiz.objects.create(quiz=quiz, user=self.student, completed=True, score=2, max_score=3)

        self.client.force_login(self.student)
        resp = self.client.get(reverse("take_quiz", args=[quiz.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("quiz_detail", args=[quiz.id]), resp.url)

    def test_shared_quiz_requires_login_when_anonymous_disabled(self):
        quiz, _, _, _, _ = self._create_published_quiz(allow_anonymous=False)
        resp = self.client.get(reverse("quiz_take_shared", args=[quiz.share_code]))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp.url)
