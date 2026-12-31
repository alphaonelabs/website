from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from web.models import (
    PeerChallenge,
    PeerChallengeInvitation,
    Quiz,
    QuizOption,
    QuizQuestion,
    Subject,
    UserQuiz,
)


class PeerChallengeTests(TestCase):
    """Unit and end-to-end tests for peer challenge workflows."""

    def setUp(self):
        self.subject = Subject.objects.create(
            name="Physics",
            slug="physics",
            description="Physics quizzes",
            icon="fas fa-atom",
        )
        self.creator = User.objects.create_user(
            username="challenger",
            email="challenger@example.com",
            password="password123",
        )
        self.opponent = User.objects.create_user(
            username="opponent",
            email="opponent@example.com",
            password="password123",
        )
        self.outsider = User.objects.create_user(
            username="outsider",
            email="outsider@example.com",
            password="password123",
        )

        self.quiz = Quiz.objects.create(
            title="Mechanics Duel",
            description="Force and motion",
            creator=self.creator,
            subject=self.subject,
            status="published",
        )
        q1 = QuizQuestion.objects.create(quiz=self.quiz, text="F = m * ?", question_type="multiple", points=1, order=1)
        QuizOption.objects.create(question=q1, text="a", is_correct=True, order=1)
        QuizOption.objects.create(question=q1, text="v", is_correct=False, order=2)

    def test_challenge_list_requires_login_and_renders_for_user(self):
        anon_resp = self.client.get(reverse("challenge_list"))
        self.assertEqual(anon_resp.status_code, 302)

        self.client.force_login(self.creator)
        auth_resp = self.client.get(reverse("challenge_list"))
        self.assertEqual(auth_resp.status_code, 200)

    def test_e2e_create_challenge_and_invite_participant(self):
        self.client.force_login(self.creator)
        expires_at = (timezone.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")

        resp = self.client.post(
            reverse("create_challenge"),
            {
                "title": "Friday Physics Duel",
                "description": "Best score wins",
                "quiz": self.quiz.id,
                "expires_at": expires_at,
                "participants": self.opponent.username,
                "message": "Good luck!",
            },
        )
        self.assertEqual(resp.status_code, 302)

        challenge = PeerChallenge.objects.get(title="Friday Physics Duel")
        self.assertEqual(challenge.creator, self.creator)
        self.assertEqual(challenge.status, "active")

        invitation = PeerChallengeInvitation.objects.get(challenge=challenge, participant=self.opponent)
        self.assertEqual(invitation.status, "pending")
        self.assertEqual(invitation.message, "Good luck!")
        self.assertIn(reverse("peer_challenge_detail", args=[challenge.id]), resp.url)

    def test_outsider_cannot_view_challenge_detail(self):
        challenge = PeerChallenge.objects.create(
            title="Private Duel",
            quiz=self.quiz,
            creator=self.creator,
            status="active",
        )
        self.client.force_login(self.outsider)
        resp = self.client.get(reverse("peer_challenge_detail", args=[challenge.id]))
        self.assertEqual(resp.status_code, 403)

    def test_e2e_accept_invitation_and_complete_challenge(self):
        challenge = PeerChallenge.objects.create(
            title="Speed Run",
            quiz=self.quiz,
            creator=self.creator,
            status="active",
        )
        invitation = PeerChallengeInvitation.objects.create(
            challenge=challenge,
            participant=self.opponent,
            status="pending",
        )

        self.client.force_login(self.opponent)
        accept_resp = self.client.get(reverse("accept_invitation", args=[invitation.id]))
        self.assertEqual(accept_resp.status_code, 302)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, "accepted")

        user_quiz = UserQuiz.objects.create(
            quiz=self.quiz,
            user=self.opponent,
            score=100,
            max_score=1,
            completed=True,
            end_time=timezone.now(),
        )
        complete_resp = self.client.get(reverse("complete_challenge", args=[user_quiz.id]))
        self.assertEqual(complete_resp.status_code, 302)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, "completed")
        self.assertEqual(invitation.user_quiz, user_quiz)

        detail_resp = self.client.get(reverse("peer_challenge_detail", args=[challenge.id]))
        self.assertEqual(detail_resp.status_code, 200)

    def test_decline_invitation_redirects(self):
        challenge = PeerChallenge.objects.create(
            title="Declinable Duel",
            quiz=self.quiz,
            creator=self.creator,
            status="active",
        )
        invitation = PeerChallengeInvitation.objects.create(
            challenge=challenge,
            participant=self.opponent,
            status="pending",
        )
        self.client.force_login(self.opponent)
        resp = self.client.get(reverse("decline_invitation", args=[invitation.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("challenge_list"), resp.url)
