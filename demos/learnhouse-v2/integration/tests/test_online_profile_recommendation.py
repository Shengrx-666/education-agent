"""Two real HTTP submissions, online profiling and recommendation, using only isolated fixtures."""
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import test_recommendation_handoff as qa
from research_adapter import ResearchAdapter
from test_recommendation_worker import CLI


# Keep the shared seed's Java point, rubric and course. The two published questions
# have distinct resource versions, so the second attempt cannot be a replay of the first.
JAVA_COURSE = """
ALTER TABLE public."user" ADD COLUMN username text DEFAULT 'QA',
    ADD COLUMN email text DEFAULT 'qa@example.invalid', ADD COLUMN is_superadmin boolean DEFAULT false;
ALTER TABLE public.userorganization ADD COLUMN role_id integer DEFAULT 3;
INSERT INTO ea.principal(org_id,kind,service_name) VALUES(1,'service','education-demo-worker');
INSERT INTO ea.action_grant(org_id,principal_id,course_id,action,granted_by,approved_by,reason)
    SELECT 1,t.id,10,a.action,s.id,s.id,'fixture' FROM ea.principal t CROSS JOIN ea.principal s
    CROSS JOIN unnest(ARRAY['submission.grade','profile.read','evidence.read']) a(action)
    WHERE t.user_id=1 AND s.kind='service';
UPDATE ea.assignment_binding SET status='paused',state_reason='fixture' WHERE assignment_id=20;
INSERT INTO public.assignment(id,course_id,org_id,title) VALUES(21,10,1,'及格线判断'),(22,10,1,'年龄分段');
DO $$
DECLARE
    base ea.assignment_binding%ROWTYPE;
    q record; kp uuid; resource uuid; v uuid; checker uuid; reviewer uuid; pub uuid; binding uuid;
BEGIN
    SELECT * INTO base FROM ea.assignment_binding WHERE assignment_id=20;
    SELECT id INTO kp FROM ea.knowledge_point WHERE code='java.condition';
    FOR q IN SELECT id,title FROM public.assignment WHERE id IN (21,22) LOOP
        INSERT INTO ea.resource(org_id,course_id,kind,title,owner_id)
            VALUES(1,10,'exercise',q.title,base.created_by) RETURNING id INTO resource;
        INSERT INTO ea.resource_version(org_id,course_id,resource_id,version,policy_version_id,content_hash,
            processing_state,generation_mode,provenance,created_by,source_manifest,content)
            VALUES(1,10,resource,1,base.policy_version_id,repeat(q.id::text,32),'ready','teacher','demo',
            base.created_by,'{"difficulty":"standard"}',
            jsonb_build_object('title',q.title,'knowledge_point_ids',jsonb_build_array(kp),
            'questions',jsonb_build_array(jsonb_build_object('item_id','q1','type','code_text','maximum_score',100,
            'error_tags',jsonb_build_array('boundary_condition'),
            'prompt',CASE q.id WHEN 21 THEN '判断分数是否至少为 60。' ELSE '判断年龄是否至少为 18。' END,
            'knowledge_point_ids',jsonb_build_array(kp))))) RETURNING id INTO v;
        INSERT INTO ea.content_check(org_id,course_id,resource_version_id,policy_version_id,check_kind,
            verdict,checker_version,actor_id) VALUES(1,10,v,base.policy_version_id,'deterministic','pass',
            'qa',base.created_by) RETURNING id INTO checker;
        INSERT INTO ea.content_check(org_id,course_id,resource_version_id,policy_version_id,check_kind,
            verdict,checker_version,actor_id,reason) VALUES(1,10,v,base.policy_version_id,'human_review',
            'approve','qa',base.created_by,'fixture') RETURNING id INTO reviewer;
        INSERT INTO ea.publication_event(org_id,course_id,resource_version_id,usergroup_id,event_no,action,
            validation_id,review_id,policy_version_id,actor_id,reason)
            VALUES(1,10,v,11,1,'publish',checker,reviewer,base.policy_version_id,base.created_by,'fixture')
            RETURNING id INTO pub;
        INSERT INTO ea.assignment_binding(org_id,course_id,assignment_id,version,resource_version_id,
            rubric_version_id,policy_version_id,publication_event_id,usergroup_id,opens_at,due_at,created_by)
            VALUES(1,10,q.id,1,v,base.rubric_version_id,base.policy_version_id,pub,11,base.opens_at,
            base.due_at,base.created_by) RETURNING id INTO binding;
        INSERT INTO ea.assignment_recipient(org_id,course_id,binding_id,student_id,usergroup_id)
            VALUES(1,10,binding,2,11);
    END LOOP;
END $$;
"""


@unittest.skipUnless(qa.DEPS, 'requires the isolated PostgreSQL test dependencies')
class OnlineProfileRecommendationTests(unittest.IsolatedAsyncioTestCase):
    base = '/courses/10/students/2'
    budget = Decimal('1')

    async def asyncSetUp(self):
        import httpx
        from fastapi import FastAPI
        from test_recommendation_grade_flow import start_database

        root = self.root = Path(self.enterContext(TemporaryDirectory(prefix='profile-recommend-')))
        self.inputs = root/'inputs'
        self.inputs.mkdir(mode=0o700)
        self.config = root/'offline.env'
        self.config.write_text('ZZZ_MODEL=qa\nZZZ_BASE_URL=https://offline.invalid\nZZZ_API_KEY=fixture\n')
        self.enterContext(patch.dict(os.environ, EA_RECOMMENDATION_AUTO='1', EA_DEMO_PROFILE_AUTORUN='0',
            EA_PROFILING_FIXTURE_COURSE_ID='10', EA_PROFILING_STORAGE_DIR=str(root/'profiles'),
            EA_RECOMMENDATION_INPUT_STORE=str(self.inputs), EA_RECOMMENDATION_STORE=str(root/'results')))
        os.environ.pop('EA_PROFILING_ENV_FILE', None)
        pg = qa.SingleUserDatabase(root)
        pg.run(JAVA_COURSE)
        self.sessions = start_database(self, pg, root)
        self.enterContext(patch.object(sys,'path',[str(qa.API),*sys.path]))
        self.enterContext(patch.dict(sys.modules,qa.upstream_stubs()))
        from src.education import business_routes as rt
        from src.education.security import Actor, require_current_actor

        self.b = rt.b
        self.enterContext(patch.object(rt.b,'current_policy',AsyncMock(return_value={'maximum_task_budget':2})))
        async with self.sessions() as db:
            async def actor(user):
                row = await self.b.one(db, 'SELECT id FROM ea.principal WHERE user_id=:user', user=user)
                return await require_current_actor(db, Actor(str(row['id']),user,1,'','','','',()))
            self.teacher, self.student = await actor(1), await actor(2)
            binding = await self.b.one(db, 'SELECT id FROM ea.assignment_binding WHERE assignment_id=21')
            self.first_id = str(binding['id'])

        async def session():
            async with self.sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(rt.router)
        app.dependency_overrides[rt.get_db_session] = session
        app.dependency_overrides[rt.require_actor] = lambda: self.actor
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url='http://test'))

    async def request(self, actor, path, data=None, *, etag=None, key=None, method='POST'):
        self.actor = actor
        if data is None:
            response = await self.client.get(path)
        else:
            headers = {'If-Match':etag, 'Idempotency-Key':key or str(uuid4())}
            response = await self.client.request(method, path, json=data, headers=headers)
        self.assertEqual(response.status_code, 200, (path, response.text))
        return response.json()

    async def submit(self, binding, program):
        self.assertEqual(binding['question_content']['questions'][0]['type'], 'code_text')
        draft = await self.request(self.student, f"/bindings/{binding['id']}/attempts",
            {'recipient_id':binding['recipient']['id']}, etag=binding['etag'])
        path = f"/attempts/{draft['id']}"
        saved = await self.request(self.student, path+'/draft', {
            'expected_version':draft['draft_revision'], 'draft':{'answers':[{'item_id':'q1','value':program}]}
        }, etag=draft['etag'], method='PUT')
        receipt = await self.request(self.student, path+'/submissions',
            {'expected_version':saved['draft_revision'], 'answer_hash':saved['draft_hash']}, etag=saved['etag'])
        self.assertEqual(receipt['evaluation_state'], 'needs_teacher')
        return receipt['submission_id']

    async def grade(self, submission_id, score, previous=None):
        path = '/submissions/'+submission_id
        revision = previous['revision'] if previous else 0
        etag = self.b.etag(revision)
        evaluation = await self.request(self.teacher, path+'/evaluations', {
            'source':'teacher', 'maximum_score':100, 'score':score, 'feedback':'QA', 'reason':'QA',
            'based_on_ai_evaluation_id':None, 'item_scores':[{'item_id':'q1','score':score,'feedback':'QA'}]
        }, etag=etag)
        command = {'evaluation_id':evaluation['id'], 'reason':'QA', 'expected_version':revision,
                   'supersedes_id':previous['id'] if previous else None}
        key = str(uuid4())
        async def apply():
            return await self.request(self.teacher, path+'/grade-revisions', command, etag=etag, key=key)
        grade = await apply()
        self.assertEqual(await apply(), grade)
        return grade

    async def check_profile(self, version, previous_id, grades, counts):
        async with self.sessions() as db:
            profile = await self.b.one(db, 'SELECT * FROM ea.profile_version ORDER BY version DESC LIMIT 1')
            self.assertEqual(profile['version'], version)
            self.assertEqual(profile['previous_version_id'], previous_id)
            self.assertEqual(profile['method_kind'], 'research_prototype')
            manifest = profile['evidence_manifest']
            active = await self.b.rows(db, 'SELECT id,grade_revision_id FROM ea.evidence_event WHERE id=ANY(CAST(:ids AS uuid[]))',
                ids=[row['evidence_id'] for row in manifest])
            self.assertCountEqual([str(row['grade_revision_id']) for row in active], [grade['id'] for grade in grades])
            events = await self.b.rows(db, """SELECT * FROM ea.outbox_event
                WHERE event_type='recommendation.profile_ready' AND aggregate_id=:id""", id=profile['id'])
            event, = events
            self.assertIsNone(event['dead_letter_at'])
            frozen = profile['research_fields']['recommendation_input']
            for key in ('profile_sha256','catalog_sha256'):
                self.assertEqual(event['payload'][key], frozen[key])
            snapshot = json.loads((self.inputs/(frozen['profile_sha256']+'.json')).read_text())
            self.assertCountEqual([e['record_id'] for e in snapshot['evidence']], [e['record_id'] for e in manifest])
            self.assertTrue(snapshot['observations'])
        teacher = await self.request(self.teacher, self.base+'/learning-state')
        self.assertEqual(teacher['concept_summaries']['java.condition']['counts'], counts)
        self.assertCountEqual([row['grade_revision_id'] for row in teacher['observations']],
                              [grade['id'] for grade in grades])
        self.assertCountEqual([row['id'] for row in teacher['evidence']], [row['evidence_id'] for row in manifest])
        progress, = teacher['learning_progress']
        self.assertEqual(progress['status'], 'comparable' if len(grades) == 2 else 'insufficient')
        self.assertEqual([row['submission_id'] for row in progress['rounds']], [grade['submission_id'] for grade in grades])
        self.assertEqual([row['score'] for row in progress['rounds']], [grade['score'] for grade in grades])

        student = await self.request(self.student, self.base+'/learning-state')
        self.assertEqual(student['profile_version_id'], str(profile['id']))
        for name in ('evidence', 'observations', 'exposed_issues', 'concept_summaries', 'learning_progress'):
            self.assertFalse(student[name])
        for row in manifest:
            self.assertNotIn(row['evidence_id'], json.dumps(student))
        self.assertNotIn('profile_snapshot_meta', json.dumps(student))
        self.assertNotIn('recommendation_input', json.dumps(student))
        return profile

    async def recommend(self, profile, *, practice):
        from src.education.recommendation_grades import next_grade_job, next_profile_job
        from src.education.recommendation_worker import run_one

        args = (self.sessions, self.budget, self.inputs)
        self.assertIsNone(await next_grade_job(*args, allow_demo=True))
        self.assertIsNone(await next_profile_job(*args))
        job = await next_profile_job(*args, allow_demo=True)
        self.assertIsNotNone(job)
        self.assertEqual(str(await next_profile_job(*args, allow_demo=True)), str(job))
        record_id = profile['evidence_manifest'][0]['record_id']
        calls = []

        def adapter_factory(storage, current, **kwargs):
            def transport(argv, *, cwd, timeout):
                calls.append(1)
                script = CLI.replace("'synthetic-e1'", repr(record_id))
                mode = 'recommend' if practice else 'insufficient_evidence'
                result = subprocess.run([sys.executable,'-B','-c',script,mode,*argv[2:]], cwd=cwd,
                                        timeout=timeout, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result
            return ResearchAdapter(storage, current, fixture_transport=True, transport=transport, **kwargs)

        receipt = await run_one(self.sessions,job,self.budget,1,self.inputs,self.root/'results',
                                self.config,adapter_factory,allow_demo_grades=True)
        self.assertEqual(calls, [1])
        self.assertIsNone(await next_profile_job(*args, allow_demo=True))
        suggestion = await self.request(self.student, self.base+'/recommendations')
        self.assertEqual(suggestion['id'], receipt['recommendation_version_id'])
        self.assertEqual(suggestion['profile_version_id'], str(profile['id']))
        self.assertEqual(suggestion['strategy'], 'research_B')
        self.assertEqual(suggestion['provenance'], 'simulated')
        self.assertNotIn('evidence_refs', suggestion)
        self.assertNotIn('evidence_citations', suggestion)
        self.assertNotIn(record_id, json.dumps(suggestion))
        return suggestion

    async def test_offline_profile_automatically_consumed_once(self):
        with patch.dict(os.environ, EA_DEMO_PROFILE_AUTORUN='1', EA_RECOMMENDATION_AUTO='0'):
            first = await self.request(self.student, '/bindings/'+self.first_id)
            submission = await self.submit(first, 'class A { boolean pass(int x) { return x > 60; } }')
            grade = await self.grade(submission, 60)
            suggestion = await self.request(self.student, self.base+'/recommendations')
            self.assertEqual(suggestion['strategy'], 'research_B')
            self.assertEqual(suggestion['provenance'], 'simulated')
            self.assertNotIn('evidence_refs', suggestion)
            self.assertTrue(suggestion['items'])
            teacher = await self.request(self.teacher, self.base+'/learning-state')
            self.assertEqual(teacher['recommendation_trace']['mode'], 'fixture')
            await self.grade(submission, 100, grade)
            updated = await self.request(self.student, self.base+'/recommendations')
            self.assertEqual(updated['strategy'], 'research_B')
            self.assertEqual(updated['state'], 'insufficient_evidence')
            self.assertEqual(updated['items'], [])
            async with self.sessions() as db:
                jobs = await self.b.rows(db, "SELECT status,budget_limit,budget_spent FROM ea.task_run WHERE operation='recommend'")
                self.assertEqual(len(jobs), 2)
                self.assertTrue(all(x['status']=='succeeded' and x['budget_limit']==x['budget_spent']==0 for x in jobs))

    async def test_v2_boundary_handoff(self):
        first = await self.request(self.student, '/bindings/'+self.first_id)
        submission = await self.submit(first, 'class A { boolean pass(int x) { return x > 60; } }')
        grade = await self.grade(submission,60)
        profile = await self.check_profile(1,None,[grade],{'Bad':1})
        view = await self.recommend(profile,practice=True)
        item, = view['items']
        practice = item['practice']
        self.assertEqual((practice['strategy'],practice['difficulty']),('targeted','medium'))
        self.assertTrue(all(practice['match_relations'].values()))
        self.assertNotIn('sources', practice)
        self.assertNotIn('evidence_id', json.dumps(view))
        source = profile['evidence_manifest'][0]
        path = '/evidence/'+source['evidence_id']+'/content'
        self.assertEqual((await self.request(self.teacher,path))['submission_id'],submission)
        self.actor = self.student
        self.assertEqual((await self.client.get(path)).status_code,403)
        async with self.sessions() as db:
            row = await self.b.one(db, """SELECT r.provenance,i.evidence_id FROM ea.recommendation_version r
                JOIN ea.recommendation_item i ON i.recommendation_version_id=r.id WHERE r.id=:id""",id=view['id'])
            self.assertEqual(row['provenance'],profile['provenance'])
            self.assertEqual(str(row['evidence_id']),source['evidence_id'])
        await self.grade(submission,100,grade)
        self.actor = self.teacher
        self.assertEqual((await self.client.get(path)).status_code,409)
        self.actor = self.student
        self.assertEqual((await self.client.get(path)).status_code,403)
        self.assertEqual((await self.client.get(item['open_api_path'])).status_code,409)

    async def test_self_report_receipt_is_private_and_does_not_erase_practice(self):
        from jsonschema import Draft202012Validator
        first = await self.request(self.student, '/bindings/'+self.first_id)
        sub = await self.submit(first, 'class A { boolean pass(int x) { return x > 60; } }')
        grade = await self.grade(sub, 60)
        profile = await self.check_profile(1, None, [grade], {'Bad':1})
        original = await self.recommend(profile, practice=True)
        path = '/courses/10/self-reports'
        data = dict(emotion_state='confused', learning_goal='fix_errors',
                    self_perceived_difficulty='hard', submission_id=sub, note_text='再练习临界值')
        key = str(uuid4())
        receipt = await self.request(self.student, path, data, etag='*', key=key)
        self.assertNotIn('evidence_id', receipt)
        self.assertEqual(receipt, await self.request(self.student, path, data, etag='*', key=key))
        self.assertEqual(receipt['emotion_state'], 'confused')
        schema = self.b.SCHEMAS
        Draft202012Validator({**schema, '$ref':'#/components/schemas/SelfReportView'}).validate(receipt)
        view = await self.request(self.student, self.base+'/recommendations')
        self.assertEqual(view['id'], original['id'])
        self.assertEqual(view['profile_version_id'], receipt['profile_version_id'])
        await self.request(self.student, original['items'][0]['open_api_path'])
        self.actor = self.teacher
        response = await self.client.post(path, json=data, headers={'Idempotency-Key': str(uuid4())})
        self.assertEqual(response.status_code, 403)

    async def test_regrade_preserves_or_reselects_without_another_model_request(self):
        first = await self.request(self.student, '/bindings/'+self.first_id)
        sub = await self.submit(first, 'class A { boolean pass(int x) { return x > 60; } }')
        grade = await self.grade(sub, 60)
        profile = await self.check_profile(1, None, [grade], {'Bad':1})
        original = await self.recommend(profile, practice=True)
        path = original['items'][0]['open_api_path']
        same = await self.grade(sub, 60, grade)
        view = await self.request(self.student, self.base+'/recommendations')
        self.assertEqual(view['id'], original['id'])
        self.assertNotEqual(view['profile_version_id'], original['profile_version_id'])
        self.assertEqual(view['items'][0]['open_api_path'], path)
        await self.request(self.student, path)

        corrected = await self.grade(sub, 65, same)
        newer = await self.request(self.student, self.base+'/recommendations')
        self.assertNotEqual(newer['id'], original['id'])
        self.assertEqual(newer['strategy'], 'course_rule')
        self.assertNotIn('evidence_id', json.dumps(newer))
        self.assertEqual((await self.client.get(path)).status_code, 409)
        replacement = newer['items'][0]['open_api_path']
        await self.request(self.student, replacement)
        await self.grade(sub, 100, corrected)
        resolved = await self.request(self.student, self.base+'/recommendations')
        self.assertFalse(any(p.get('practice', {}).get('strategy') == 'targeted' for p in resolved['items']))
        self.assertEqual((await self.client.get(replacement)).status_code, 409)

    async def test_two_java_submissions_and_correction(self):
        from src.education.recommendation_grades import next_profile_job
        from src.education.recommendation_worker import run_one
        from research_adapter import AdapterError

        first = await self.request(self.student, '/bindings/'+self.first_id)
        submission = await self.submit(first, 'class A { boolean pass(int x) { return x > 60; } }')
        grade = await self.grade(submission, 60)
        initial = await self.check_profile(1, None, [grade], {'Bad':1})
        practice = await self.request(self.student, self.base+'/recommendations')
        self.assertEqual(practice['method_version'], 'profile-observation-practice-v1')
        self.assertTrue(practice['items'])
        self.assertNotIn('evidence_refs', practice)
        suggestion = await self.recommend(initial, practice=True)
        teacher = await self.request(self.teacher, self.base+'/learning-state')
        trace = teacher['recommendation_trace']
        self.assertEqual(trace['profile_version'], 1)
        self.assertEqual(trace['evidence_ids'], [initial['evidence_manifest'][0]['evidence_id']])
        self.assertEqual(trace['mode'], 'fixture')
        self.assertNotIn('recommendation_trace', await self.request(self.student, self.base+'/learning-state'))
        self.assertEqual(suggestion['state'], 'ready')
        self.assertEqual(suggestion['concept_ids'], ['java.condition'])
        practice, = suggestion['items']
        followup = await self.request(self.student, practice['open_api_path'])
        self.assertEqual(followup['assignment_id'], 22)
        self.assertNotEqual(first['resource_version_id'], followup['resource_version_id'])
        self.assertNotIn('answer_key', followup)

        second = await self.submit(followup, 'class B { boolean adult(int x) { return x >= 18; } }')
        second_grade = await self.grade(second, 100)
        updated = await self.check_profile(2, initial['id'], [grade, second_grade], {'Bad':1,'Good':1})
        self.assertEqual((await self.client.get(practice['open_api_path'])).status_code, 409)
        stale_job = await next_profile_job(self.sessions, self.budget, self.inputs, allow_demo=True)
        self.assertIsNotNone(stale_job)

        # Correct the first submission after a second one has already been graded.
        corrected = await self.grade(submission, 100, grade)
        latest = await self.check_profile(3, updated['id'], [corrected, second_grade], {'Good':2})
        self.assertEqual(latest['trigger_type'], 'grade_corrected')
        blocked = Mock()
        with self.assertRaisesRegex(AdapterError, 'STALE_PROFILE'):
            await run_one(self.sessions,stale_job,self.budget,1,self.inputs,self.root/'results',
                          self.config,adapter_factory=blocked,allow_demo_grades=True)
        blocked.return_value.run.assert_not_called()
        final = await self.recommend(latest, practice=False)
        self.assertEqual(final['state'], 'insufficient_evidence')
        self.assertEqual(final['items'], [])
        async with self.sessions() as db:
            results = await self.b.rows(db, """SELECT payload->>'version' AS version, delivery_attempts
                FROM ea.outbox_event WHERE event_type='recommendation.profile_ready'
                AND published_at IS NOT NULL AND dead_letter_at IS NULL ORDER BY created_at""")
            self.assertEqual([(e['version'],e['delivery_attempts']) for e in results], [('1',1),('2',1),('3',1)])
