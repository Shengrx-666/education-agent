"""Offline checks for binding snapshots and database-clock timing."""
import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock


BUSINESS = Path(__file__).resolve().parents[2] / 'upstream/learnhouse/apps/api/src/education/business.py'


def reject(code, status, message):
    raise ValueError(code)


class AssessmentTimingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        names = {'binding_settings', 'attempt_deadline', 'check_deadline', 'visible_content',
                 'get_binding', 'attempt_row'}
        module = ast.parse(BUSINESS.read_text(encoding='utf-8'))
        module.body = [node for node in module.body if getattr(node, 'name', None) in names]
        self.scope = dict(fail=reject, timedelta=timedelta, must=lambda x: x, clean=lambda x: x,
                          binding_etag=lambda _: 'etag', one=AsyncMock(), rows=AsyncMock(),
                          binding_row=AsyncMock(), resource_version=AsyncMock())
        exec(compile(module, str(BUSINESS), 'exec'), self.scope)
        self.student = SimpleNamespace(role='student', user_id=1, org_id=2)
        self.start = datetime(2026, 12, 17, tzinfo=timezone.utc)
        self.exam = dict(assessment=dict(kind='exam'), body_text='secret',
                         questions=[dict(item_id='a', source_locator='private')])

    def test_new_exam_and_practice_rules(self):
        settings = self.scope['binding_settings']
        data = dict(max_attempts=1, answer_release='after_due')
        self.assertEqual(settings(self.exam, data)['duration_minutes'], 90)
        for changes in [dict(max_attempts=2), dict(answer_release='after_submit')]:
            with self.assertRaisesRegex(ValueError, 'INVALID_EXAM_RULES'):
                settings(self.exam, {**data, **changes})
        self.assertEqual(settings({}, data)['duration_minutes'], 0)
        self.assertEqual(settings(dict(assessment=dict(kind='exercise', duration_minutes=5)),
                                  dict(max_attempts=3, answer_release='after_submit'))['duration_minutes'], 5)

    def test_student_cannot_preview_timed_questions(self):
        view = self.scope['visible_content']
        for kind in ['exam', 'exercise']:
            timed = {**self.exam, 'assessment': dict(kind=kind, duration_minutes=10)}
            self.assertEqual(view(timed, self.student)['questions'], [])
            self.assertEqual(view(timed, self.student)['body_text'], '')
            self.assertEqual(view(timed, self.student, attempted=True)['questions'], [dict(item_id='a')])
            self.assertEqual(view(timed, SimpleNamespace(role='teacher')), timed)

    async def test_refresh_cannot_extend_deadline_and_late_writes_are_rejected(self):
        row = dict(binding_id=1, student_id=1, status='draft', created_at=self.start,
                   updated_at=self.start + timedelta(minutes=9), grant_end=None)
        binding = dict(rules_snapshot=dict(duration_minutes=10), due_at=self.start + timedelta(hours=1),
                       checked_at=row['updated_at'])
        self.scope['one'].return_value = row
        self.scope['binding_row'].return_value = binding
        attempt = self.scope['attempt_row']
        deadline = self.start + timedelta(minutes=10)
        self.assertEqual((await attempt(None, self.student, 1))['expires_at'], deadline)
        binding['checked_at'] = deadline
        for lock in (True, False):
            with self.assertRaisesRegex(ValueError, 'ATTEMPT_EXPIRED'):
                await attempt(None, self.student, 1, lock)
        binding.update(checked_at=self.start, due_at=row['updated_at'])
        self.assertEqual((await attempt(None, self.student, 1))['expires_at'], binding['due_at'])
        row['grant_end'] = deadline + timedelta(minutes=3)
        self.assertEqual((await attempt(None, self.student, 1))['expires_at'], deadline)
        binding['rules_snapshot'] = {}  # historical exam, no retroactive timer
        self.assertIsNone((await attempt(None, self.student, 1))['expires_at'])

    async def test_release_by_submission_or_shared_due_time(self):
        fields = ('id assignment_id org_id course_id version title description resource_version_id '
                  'rubric_version_id policy_version_id publication_event_id usergroup_id opens_at '
                  'max_attempts allow_review status criteria maximum_score').split()
        binding = dict.fromkeys(fields)
        binding.update(content=self.exam, checked_at=self.start, due_at=self.start + timedelta(hours=1),
                       publication_event_id=77, status='assigned',
                       answer_release='after_due', rules_snapshot={},
                       restricted_content=dict(answers=[1], grading_notes='private'))
        self.scope['binding_row'].return_value = binding
        self.scope['one'].side_effect = lambda _db, sql, **kw: (
            dict(id=77, action='publish') if 'ea.publication_event' in sql else dict(id=1))
        for release, submitted, due, visible in [('after_due', True, False, False),
                                                ('after_due', False, True, True),
                                                ('after_submit', False, False, False),
                                                ('after_submit', True, False, True)]:
            binding['rules_snapshot']['answer_release'] = release
            binding['checked_at'] = binding['due_at'] if due else self.start
            self.scope['rows'].side_effect = [[], [], [dict(id=1)] if submitted else []]
            result = await self.scope['get_binding'](None, self.student, 1)
            self.assertEqual('answer_key' in result, visible)
            if visible:
                self.assertEqual(result['answer_key'], dict(answers=[1], grading_notes=''))

        # Withdrawing an exam must not release answers when the shared deadline passes,
        # even if the student already started or submitted it.
        binding['rules_snapshot']['answer_release'] = 'after_due'
        binding['checked_at'] = binding['due_at']
        for event in (None, dict(id=78, action='withdraw'), dict(id=79, action='publish')):
            self.scope['one'].side_effect = [dict(id=1), event]
            self.scope['rows'].side_effect = [[], [dict(id=5, created_at=self.start, grant_end=None)], [dict(id=1)]]
            result = await self.scope['get_binding'](None, self.student, 1)
            self.assertEqual(result['content_access'], 'withdrawn')
            self.assertEqual(result['question_content'], {})
            self.assertNotIn('answer_key', result)
