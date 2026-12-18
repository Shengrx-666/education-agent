"""任务三闭环验收。仅使用临时数据库、合成身份和离线模型响应。"""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import test_recommendation_handoff as qa
from research_adapter import ResearchAdapter
from test_recommendation_grade_flow import start_database
from test_recommendation_worker import CLI


class ClosedBank(qa.SingleUserDatabase):
    def run(self, sql):
        # 初始作业可自动评分，学生提交后题库没有其他练习。
        sql = sql.replace("'item_id','q2','prompt','QA'", "'item_id','q2','type','boolean','prompt','QA2'")
        sql = sql.replace('created_by,content) VALUES(1,10,resource,1,policy',
                          """created_by,restricted_content,content) VALUES(1,10,resource,1,policy""")
        sql = sql.replace("'teacher','demo',teacher,",
                          """'teacher','demo',teacher,
                          '{"answers":[{"item_id":"q1","value":true},{"item_id":"q2","value":false}]}',""")
        super().run(sql)


@unittest.skipUnless(qa.DEPS, '需要 PostgreSQL 及 API 测试依赖')
class ClosedLoopTests(unittest.IsolatedAsyncioTestCase):
    base = '/courses/10/students/2/recommendations'

    async def asyncSetUp(self):
        import httpx
        from fastapi import FastAPI
        self.root = Path(self.enterContext(TemporaryDirectory()))
        pg = ClosedBank(self.root)
        pg.run("""ALTER TABLE public."user" ADD COLUMN username text DEFAULT 'QA',
            ADD COLUMN email text DEFAULT 'qa@example.invalid', ADD COLUMN is_superadmin boolean DEFAULT false;
            ALTER TABLE public.usergroup ADD COLUMN name text DEFAULT '验收班';
            UPDATE public.course SET name='Java 验收课',published=true;
            ALTER TABLE public.userorganization ADD COLUMN role_id integer DEFAULT 3;
            INSERT INTO ea.principal(org_id,kind,service_name) VALUES(1,'service','education-demo-worker');
            INSERT INTO ea.action_grant(org_id,principal_id,course_id,action,granted_by,approved_by,reason)
              SELECT 1,p.id,10,a,s.id,s.id,'qa' FROM ea.principal p,ea.principal s,
              unnest(ARRAY['content.read','content.generate','content.edit','content.review','content.publish',
                            'task.manage','submission.grade','profile.read','intervention.write','evidence.read']) a
              WHERE p.user_id=1 AND s.kind='service';
            INSERT INTO public.assignment(id,course_id,org_id,title) VALUES(21,10,1,'补充练习');
            INSERT INTO ea.policy_version(org_id,course_id,family_id,version,parent_policy_id,policy_type,
              created_by,content_hash,rules)
              SELECT 1,10,family_id,2,parent_policy_id,'course',created_by,repeat('e',64),
              '{"allowed_generation_modes":["rule_template"],"required_checks":["schema","scope",
              "source_ready","rubric_bounds","boolean_truth_table","answer_consistency"],
              "require_human_review":true,"allow_rule_auto_publish":false,"maximum_task_budget":2,
              "maximum_task_attempts":1,"allow_review":false}'
              FROM ea.policy_version WHERE course_id=10;
            WITH r AS (INSERT INTO ea.resource(org_id,course_id,kind,title,owner_id)
              SELECT 1,10,'source_text','Java 资料',id FROM ea.principal WHERE user_id=1 RETURNING *)
            INSERT INTO ea.resource_version(org_id,course_id,resource_id,version,policy_version_id,content_hash,
              processing_state,generation_mode,provenance,created_by,content)
              SELECT 1,10,r.id,1,p.id,repeat('f',64),'ready','upload','demo',r.owner_id,
              '{"body_text":"Java 条件判断与短路求值"}' FROM r,ea.policy_version p WHERE p.version=2""")
        self.sessions = start_database(self, pg, self.root)
        self.enterContext(patch.object(sys, 'path', [str(qa.API), *sys.path]))
        self.enterContext(patch.dict(sys.modules, qa.upstream_stubs()))
        # 隔离本机已有的在线出题与画像配置。
        self.enterContext(patch.dict(os.environ, EA_RECOMMENDATION_AUTO='1',
                                     EA_GENERATION_FIXTURE_COURSE_ID='', EA_GENERATION_ENV_FILE='',
                                     EA_PROFILING_ENABLE_PAID='0'))
        from src.education import business_routes as rt
        from src.education.security import Actor, require_current_actor
        self.b = rt.b
        async with self.sessions() as db:
            for uid, role in [(1,'teacher'), (2,'student')]:
                user = await rt.b.one(db,'SELECT id FROM ea.principal WHERE user_id=:u',u=uid)
                actor = Actor(str(user['id']),uid,1,role,'','QA','',())
                setattr(self, role, await require_current_actor(db,actor))
            self.old = str((await rt.b.one(db,'SELECT id FROM ea.assignment_binding'))['id'])
            self.point = str((await rt.b.one(db,'SELECT id FROM ea.knowledge_point'))['id'])
            self.source = str((await rt.b.one(db,"SELECT id FROM ea.resource_version WHERE generation_mode='upload'"))['id'])
            self.policy = str((await rt.b.one(db,'SELECT id FROM ea.policy_version WHERE version=2'))['id'])
            self.tag = rt.b.course_etag(await rt.b.course_row(db,self.teacher,10))

        async def session():
            async with self.sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(rt.router)
        app.dependency_overrides[rt.get_db_session] = session
        app.dependency_overrides[rt.require_actor] = lambda: self.actor
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url='http://localhost'))

    async def request(self, actor, path, data=None, tag=None, expected=200, method=None):
        self.actor = actor
        headers = {'Idempotency-Key':str(uuid4())}
        if tag:
            headers['If-Match'] = tag
        response = await self.client.request(method or ('GET' if data is None else 'POST'),
                                             path, json=data, headers=headers)
        self.assertEqual(response.status_code, expected, (path,response.text[:500]))
        return response.json()

    async def submit(self, binding):
        obj = await self.request(self.student, '/bindings/'+binding)
        attempt = await self.request(self.student, '/bindings/'+binding+'/attempts',
                                     {'recipient_id':obj['recipient']['id']}, obj['etag'])
        path = '/attempts/'+attempt['id']
        answers = [{'item_id':'q1','value':False}, {'item_id':'q2','value':False}]
        saved = await self.request(self.student, path+'/draft', dict(expected_version=attempt['draft_revision'],
                                   draft={'answers':answers}), attempt['etag'], method='PUT')
        return await self.request(self.student, path+'/submissions',
                                  dict(expected_version=saved['draft_revision'],answer_hash=saved['draft_hash']),
                                  saved['etag'])

    async def recommend(self):
        from src.education.recommendation_grades import next_grade_job
        from src.education.recommendation_worker import run_one
        inputs = self.root/'inputs'
        inputs.mkdir(mode=0o700)
        config = self.root/'offline.env'
        config.write_text('ZZZ_MODEL=qa\nZZZ_BASE_URL=https://offline.invalid\nZZZ_API_KEY=fixture\n')
        job = await next_grade_job(self.sessions, Decimal(1), inputs, allow_demo=True)
        self.assertIsNotNone(job)
        async with self.sessions() as db:
            task = await self.b.one(db,'SELECT input_refs FROM ea.task_run WHERE id=:id',id=job)
        frozen = json.loads((inputs/(task['input_refs']['profile_sha256']+'.json')).read_text())
        record = frozen['evidence'][0]['record_id']
        self.calls = 0

        def adapter(storage, current, **options):
            def transport(argv, *, cwd, timeout):
                self.calls += 1
                script = CLI.replace("'synthetic-e1'", repr(record))
                return subprocess.run([sys.executable,'-c',script,'recommend',*argv[2:]],cwd=cwd,
                                      timeout=timeout,capture_output=True,text=True,check=True)
            return ResearchAdapter(storage,current,fixture_transport=True,transport=transport,**options)

        return await run_one(self.sessions,job,Decimal(1),1,inputs,self.root/'results',config,
                             adapter,allow_demo_grades=True)

    async def test_closed_loop(self):
        await self.submit(self.old)
        receipt = await self.recommend()
        decision = await self.request(self.student,self.base)
        self.assertEqual(decision['state'],'no_content')
        self.assertNotIn('bank_gap',decision)
        teacher_view = await self.request(self.teacher,self.base)
        gap = teacher_view['bank_gap']
        self.assertEqual(gap['recommendation_id'],receipt['recommendation_version_id'])
        self.assertEqual(gap['concept_ids'],['java.condition'])
        course = await self.request(self.teacher,'/courses/10')
        self.assertIs(course['allow_review'],False)
        rematch = self.base+'/'+gap['recommendation_id']+'/rematch'
        await self.request(self.student,rematch,{},expected=403)
        data = dict(mode='rule_template',source_version_id=self.source,policy_version_id=self.policy,
                    knowledge_point_ids=[self.point],requirement=gap['details'][0]['requirement'],
                    budget_limit=0,max_attempts=1)
        task = await self.request(self.teacher,'/courses/10/generation-runs',data,self.tag)
        resource = '/resources/'+task['result_refs']['resource_id']
        await self.request(self.student,resource,expected=403)
        candidate = await self.request(self.teacher,resource)
        version = candidate['version']
        path = '/resource-versions/'+version['id']
        check = await self.request(self.teacher,path+'/checks',
                                   dict(check_kind='deterministic',policy_version_id=self.policy),version['etag'])
        self.assertEqual(check['verdict'],'pass')
        publication = dict(action='publish',usergroup_id=11,expected_event_no=0,previous_event_id=None,
                           validation_id=check['id'],review_id=None,policy_version_id=self.policy,reason='合成验收')
        publish = path+'/publication-events'
        rejected = await self.request(self.teacher,publish,publication,version['etag'],409)
        self.assertIn('HUMAN_REVIEW_REQUIRED',str(rejected))
        self.assertFalse((await self.request(self.teacher,rematch,{}))['updated'])
        review = await self.request(self.teacher,path+'/checks',dict(check_kind='human_review',
                                    policy_version_id=self.policy,validation_id=check['id'],
                                    verdict='approve',reason='核对规则题与参考答案'),version['etag'])
        publication['review_id'] = review['id']
        published = await self.request(self.teacher,publish,publication,version['etag'])
        # 已发布但未布置，仍不允许学生通过推荐进入。
        self.assertFalse((await self.request(self.teacher,rematch,{}))['updated'])
        criteria = [dict(criterion_id=q['item_id'],item_id=q['item_id'],description='按题目评分',
                         maximum_score=q['maximum_score'],knowledge_point_ids=q['knowledge_point_ids'])
                    for q in candidate['content']['questions']]
        now = datetime.now(timezone.utc)
        body = dict(assignment_id=21,title='补充练习',description='独立作答',resource_version_id=version['id'],
                    rubric_version_id=None,new_rubric=dict(criteria=criteria,maximum_score=100),
                    policy_version_id=self.policy,publication_event_id=published['id'],usergroup_id=11,
                    opens_at=(now-timedelta(minutes=1)).isoformat(),due_at=(now+timedelta(days=1)).isoformat(),
                    max_attempts=1,answer_release='after_effective',allow_review=False)
        binding = await self.request(self.teacher,'/courses/10/bindings',body,self.tag)
        self.assertTrue((await self.request(self.teacher,rematch,{}))['updated'])
        await self.request(self.teacher,rematch,{},expected=409)
        self.assertNotIn('bank_gap',await self.request(self.teacher,self.base))
        view = await self.request(self.student,self.base)
        self.assertEqual(view['state'],'ready')
        self.assertEqual(view['profile_version_id'],decision['profile_version_id'])
        self.assertNotEqual(view['id'],decision['id'])
        self.assertEqual(self.calls,1)
        self.assertEqual(len(view['items']),2)
        for item in view['items']:
            opened = await self.request(self.student,item['open_api_path'])
            self.assertEqual(opened['id'],binding['id'])
            self.assertEqual(opened['resource_version_id'],version['id'])
            self.assertEqual(opened['recommended_position'],item['practice']['position'])
            self.assertNotIn('restricted_content',opened)
        self.assertNotIn('sources', json.dumps(view))
        self.assertNotIn('evidence_id', json.dumps(view))
        teacher = await self.request(self.teacher, '/courses/10/students/2/learning-state')
        path = '/evidence/'+teacher['evidence'][0]['id']+'/content'
        await self.request(self.student,path,expected=403)
        detail = await self.request(self.teacher,path)
        self.assertTrue(detail['effective_grade']['item_scores'])
        self.assertEqual(detail['answer_snapshot']['answers'][0]['item_id'],'q1')
        self.assertNotIn('restricted_content',detail)
        self.b.validate('EvidenceContent',detail)
        self.b.validate('RecommendationView',view)
        # 撤回后，原入口必须立即失效。
        await self.request(self.teacher,publish,dict(publication,action='withdraw',expected_event_no=1,
                           previous_event_id=published['id'],validation_id=None,review_id=None),version['etag'])
        for item in view['items']:
            await self.request(self.student,item['open_api_path'],expected=404)
        self.assertFalse((await self.request(self.student,self.base))['items'])
        await self.request(self.student,'/bindings/'+binding['id']+'/attempts',
                           dict(recipient_id=opened['recipient']['id'],recommendation_id=view['id'],
                                recommendation_rank=2),opened['etag'],409)
