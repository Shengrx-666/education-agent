"""Two-round feedback against synthetic assignments in a temporary database."""

from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import test_recommendation_handoff as qa


@unittest.skipUnless(qa.DEPS, 'requires the isolated PostgreSQL test dependencies')
class LearningProgressTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, 'path', [str(qa.API), *sys.path]))
        self.enterContext(patch.dict(sys.modules, qa.upstream_stubs()))

    def test_compare_only_compatible_single_point_scores(self):
        from src.education.learning_progress import _assessment

        question = dict(item_id='q', type='code', maximum_score=60, knowledge_point_ids=['kp'])
        first = dict(submitted_at=1, knowledge_point_id='kp', provenance='demo', source='teacher',
                     rubric_hash='same', resource_version_id='a', difficulty='standard',
                     questions=[question], item_scores=[dict(item_id='q', score=50)])
        last = dict(first, submitted_at=2, resource_version_id='b')
        self.assertIn('持平', _assessment([first, last])[1])
        self.assertIn('下降', _assessment([first, dict(last, item_scores=[dict(item_id='q', score=30)])])[1])
        for change in [
            dict(difficulty='challenge'), dict(difficulty=None), dict(rubric_hash='changed'),
            dict(source='rule'), dict(provenance='real'), dict(submitted_at=1), dict(item_scores=[]),
            dict(questions=[dict(question, type='boolean')]),
            dict(questions=[dict(question, knowledge_point_ids=['kp', 'other'])]),
            dict(questions=[dict(question, maximum_score=100)]),
        ]:
            with self.subTest(change=change):
                self.assertEqual(_assessment([first, dict(last, **change)])[0], 'not_comparable')

    async def test_corrections_order_and_class_permissions(self):
        from fastapi import HTTPException
        from sqlalchemy.engine import URL
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        from src.education import business as b
        from src.education.learning_progress import learning_progress
        from src.education.security import Actor

        root = Path(self.enterContext(TemporaryDirectory(prefix='learning-progress-')))
        pg = qa.SingleUserDatabase(root)
        pg.run("""
            INSERT INTO ea.principal(org_id,kind,service_name) VALUES(1,'service','education-demo-worker');
            INSERT INTO public.usergroup VALUES(12,1);
            INSERT INTO public.usergroupuser(usergroup_id,user_id,org_id) VALUES(12,2,1);
            INSERT INTO public.usergroupresource(usergroup_id,org_id,resource_uuid) VALUES(12,1,'qa-java');
            INSERT INTO public.assignment(id,course_id,org_id,title) VALUES(21,10,1,'Follow-up');
            WITH followup AS (
                INSERT INTO ea.assignment_binding(org_id,course_id,assignment_id,version,resource_version_id,
                    rubric_version_id,policy_version_id,publication_event_id,usergroup_id,opens_at,due_at,created_by)
                SELECT org_id,course_id,21,1,resource_version_id,rubric_version_id,policy_version_id,
                    publication_event_id,usergroup_id,opens_at,due_at,created_by
                FROM ea.assignment_binding WHERE assignment_id=20 RETURNING id,org_id,course_id,usergroup_id
            ) INSERT INTO ea.assignment_recipient(org_id,course_id,binding_id,student_id,usergroup_id)
              SELECT org_id,course_id,id,2,usergroup_id FROM followup;
            INSERT INTO ea.attempt(org_id,course_id,recipient_id,binding_id,student_id,attempt_no,
                resource_version_id,rubric_version_id,start_key)
            SELECT r.org_id,r.course_id,r.id,r.binding_id,r.student_id,1,b.resource_version_id,
                b.rubric_version_id,'qa-'||b.assignment_id
            FROM ea.assignment_recipient r JOIN ea.assignment_binding b ON b.id=r.binding_id;
            INSERT INTO ea.submission(org_id,course_id,attempt_id,student_id,idempotency_key,request_hash,
                answer_snapshot,provenance)
            SELECT org_id,course_id,id,student_id,start_key,repeat('3',64),'{"text":"PRIVATE_ANSWER"}','demo'
            FROM ea.attempt ORDER BY start_key;
        """)
        ctl = [str(pg.bins/'pg_ctl'), '-D', str(pg.cluster)]
        subprocess.run([*ctl, '-o', f"-k {root} -c listen_addresses=''", '-l', str(root/'pg.log'), '-w', 'start'],
                       check=True, capture_output=True, timeout=30)
        self.addCleanup(subprocess.run, [*ctl, '-m', 'fast', '-w', 'stop'], check=True, capture_output=True, timeout=30)
        engine = create_async_engine(URL.create('postgresql+psycopg', database='postgres', query={'host': str(root)}))
        self.addAsyncCleanup(engine.dispose)
        async with async_sessionmaker(engine)() as db:
            teacher = await b.one(db, 'SELECT id FROM ea.principal WHERE user_id=1')
            service = await b.one(db, "SELECT id FROM ea.principal WHERE kind='service'")
            actor = Actor(str(teacher['id']), 1, 1, 'teacher', str(service['id']), 'QA', '', ())
            first, second = await b.rows(db, """
                SELECT s.*,t.binding_id,t.resource_version_id,t.rubric_version_id,ab.policy_version_id
                FROM ea.submission s JOIN ea.attempt t ON t.id=s.attempt_id
                JOIN ea.assignment_binding ab ON ab.id=t.binding_id ORDER BY s.accepted_at
            """)

            async def grant(action, group):
                await b.execute(db, """
                    INSERT INTO ea.action_grant(org_id,principal_id,course_id,usergroup_id,student_id,
                                                action,granted_by,approved_by,reason)
                    VALUES(1,:teacher,10,:group_id,2,:action,:teacher,:service,'QA')
                """, teacher=teacher['id'], service=service['id'], group_id=group, action=action)

            async def grade(submission, q1, q2, feedback, previous=None):
                evaluation = await b.one(db, """
                    INSERT INTO ea.evaluation(org_id,course_id,submission_id,student_id,rubric_version_id,
                        policy_version_id,source,outcome,score,maximum_score,details,feedback,producer_version,actor_id)
                    VALUES(1,10,:submission,2,:rubric,:policy,'teacher','scored',:score,100,
                        CAST(:details AS jsonb),CAST(:feedback AS jsonb),'qa',:teacher) RETURNING id
                """, submission=submission['id'], rubric=submission['rubric_version_id'],
                    policy=submission['policy_version_id'], score=q1 + q2, teacher=teacher['id'],
                    feedback=b.canonical({'text': feedback}),
                    details=b.canonical({'item_scores': [dict(item_id='q1', score=q1), dict(item_id='q2', score=q2)]}))
                return await b.add_grade(db, actor, submission, evaluation['id'], 'QA',
                                         previous['revision'] if previous else 0, previous['id'] if previous else None)

            await grant('profile.read', 11)
            await grant('evidence.read', 12)
            initial = await grade(first, 15, 40, '初评')
            corrected = await grade(first, 25, 40, '改评', initial)
            # Membership in both classes does not authorize class 11 via class 12.
            self.assertEqual(await learning_progress(db, actor, 10, 2), [])
            state = await b.learning_state(db, actor, 10, 2)
            self.assertEqual(state['evidence'], [])
            self.assertEqual(state['statistics']['effective_results'], 0)
            await grant('evidence.read', 11)
            point, = await learning_progress(db, actor, 10, 2)
            self.assertEqual(point['status'], 'insufficient')
            self.assertEqual([r['feedback'] for r in point['rounds']], ['改评'])

            await grade(second, 50, 0, '复测')
            await grade(first, 30, 40, '复核', corrected)
            point, = await learning_progress(db, actor, 10, 2)
            self.assertEqual(point['status'], 'comparable')
            # Total fell but the only question tagged to this knowledge point improved.
            self.assertIn('30/60 → 50/60', point['summary'])
            self.assertEqual([(r['title'], r['score'], r['feedback']) for r in point['rounds']],
                             [('QA Java', 70, '复核'), ('Follow-up', 50, '复测')])
            self.assertEqual(point['rounds'][0]['submission_id'], str(first['id']))
            self.assertNotEqual(point['rounds'][0]['evidence_id'], point['rounds'][1]['evidence_id'])
            self.assertNotIn('PRIVATE_ANSWER', str(point))
            self.assertEqual(await learning_progress(db, actor, 10, 1), [])
            with self.assertRaises(HTTPException) as denied:
                await learning_progress(db, replace(actor, role='student', user_id=2), 10, 2)
            self.assertEqual(denied.exception.status_code, 403)
