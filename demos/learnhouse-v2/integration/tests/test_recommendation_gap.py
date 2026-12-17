"""验证教师补题与正式 B 重新匹配。"""
from dataclasses import replace
import unittest
from unittest.mock import AsyncMock, patch

import test_recommendation_handoff as qa


@unittest.skipUnless(qa.DEPS, '需要隔离 PostgreSQL 测试依赖')
class GapTests(qa.DemoTestBase):
    async def test_teacher_rematch(self):
        from src.education import recommendation_grades as grades
        ri = self.rt.ri
        teacher = replace(self.actor, role='teacher', user_id=1,
                          principal_id=self.pg.query('SELECT id FROM ea.principal WHERE user_id=1')[0]['id'])
        self.enterContext(patch.object(self.rt, 'require_course', AsyncMock()))
        self.enterContext(patch.object(self.rt.b, 'require_course', AsyncMock()))
        self.enterContext(patch.object(grades, '_student_actor', AsyncMock(return_value=self.actor)))
        profile = self.sample.row['id']

        async def post(key):
            return await self.client.post(path, headers={'Idempotency-Key':key})

        # 初次选题和第一次重试均无可用作业。
        with patch.object(ri, 'live_matches', AsyncMock(return_value=[])):
            await self.work()
            self.assertIsNone(await ri.teacher_bank_gap(None, self.actor, 10, 2, profile))
            gap = await ri.teacher_bank_gap(None, teacher, 10, 2, profile)
            self.assertEqual(gap['details'][0]['strategy'], 'diagnostic')
            self.assertNotIn('bank_gap', (await self.client.get(self.base)).json())
            path = self.base + '/' + gap['recommendation_id'] + '/rematch'
            self.assertEqual((await post('student')).status_code, 403)
            self.logged_in = teacher
            self.assertEqual((await post('empty')).json(), {'updated':False})

        # 恢复真实题库，沿用同一份模型决策。
        result = await post('ready')
        self.assertEqual(result.json(), {'updated':True}, result.text)
        self.assertEqual((await post('ready')).json(), result.json())
        self.assertEqual((await post('stale')).status_code, 409)
        self.assertIsNone(await ri.teacher_bank_gap(None, teacher, 10, 2, profile))
        self.logged_in = self.actor
        view = (await self.client.get(self.base)).json()
        self.assertNotEqual(view['id'], gap['recommendation_id'])
        status = (await self.client.get(self.base + '/research-status')).json()
        self.assertEqual(status['recommendation_version_id'], view['id'])
        self.assertTrue(view['items'])
        self.assertNotIn('practice_plan', view)
        self.assertEqual(self.sample.calls, 1)

    async def test_gap_targets(self):
        detail = self.rt.ri._gap_detail
        base = detail(dict(concept_id='java.condition', strategy='foundation'))
        self.assertEqual(base['question_types'], ['boolean','single_choice'])
        self.assertIsNone(base['error_type'])
        focus = detail(dict(concept_id='java.condition', strategy='targeted'))
        self.assertEqual(focus['question_types'], ['code_text'])
        self.assertEqual(focus['error_type'], 'boundary_condition')

    async def test_prefilled_candidates_require_review(self):
        import os
        from contextlib import asynccontextmanager
        import generation_candidate

        rt = self.rt
        teacher = replace(self.actor, role='teacher', user_id=1,
                          principal_id=self.pg.query('SELECT id FROM ea.principal WHERE user_id=1')[0]['id'])
        self.logged_in = teacher
        source = self.pg.query('SELECT id,course_id,processing_state,content_hash,policy_version_id FROM ea.resource_version')[0]
        source.update(kind='lesson', archived_at=None)
        point = self.pg.query('SELECT id FROM ea.knowledge_point')[0]['id']
        rules = dict(allowed_generation_modes=['rule_template','research_generator'],
                     maximum_task_budget=1, require_human_review=False, allow_rule_auto_publish=True)

        @asynccontextmanager
        async def session():
            async with qa.SingleUserDatabase.session(self.pg) as db:
                db.rollback = AsyncMock(side_effect=db.pending.clear)
                yield db

        # 仅替换课程上下文和联调存储，保留真实生成、校验及候选入库。
        self.enterContext(patch.object(self.pg, 'session', session))
        self.enterContext(patch.dict(os.environ, EA_GENERATION_FIXTURE_COURSE_ID='10'))
        self.enterContext(patch.object(rt.b, 'policy_rules', return_value=rules))
        for module, name, value in [
            (rt, 'require_current_actor', teacher), (rt, 'policy', {}), (rt, 'current_policy', {}),
            (rt, 'require_course', None), (rt, 'read_task', {'ok':True}),
            (rt.b, 'course_row', {'id':10,'update_date':'now'}), (rt.b, 'resource_version', source),
        ]:
            self.enterContext(patch.object(module, name, AsyncMock(return_value=value)))
        fixture = generation_candidate.run_fixture_candidate
        self.enterContext(patch.object(generation_candidate, 'run_fixture_candidate',
                                       lambda _, *args, **kwargs: fixture(self.root/'fixture', *args, **kwargs)))
        async def submit(mode, **extra):
            data = dict(source_version_id=source['id'], policy_version_id=source['policy_version_id'],
                        knowledge_point_ids=[point], requirement='检查 Java 条件判断', budget_limit=0,
                        mode=mode, max_attempts=1, **extra)
            headers = {'Idempotency-Key':mode, 'If-Match':rt.b.course_etag({'id':10,'update_date':'now'})}
            return await self.client.post('/courses/10/generation-runs', json=data, headers=headers)

        result = await submit('rule_template', foundation_practice=True)
        self.assertEqual(result.status_code, 200, result.text)
        options = dict(run_mode='fixture', max_calls=4, difficulty='standard', practice_focus='boundary_condition')
        self.assertEqual((await submit('course_generator', resource_kind='lesson', **options)).status_code, 422)
        result = await submit('course_generator', resource_kind='exercise', **options)
        self.assertEqual(result.status_code, 200, result.text)
        rows = self.pg.query("""SELECT generation_mode,content,forced_review FROM ea.resource_version
                                WHERE generation_task_id IS NOT NULL""")
        self.assertTrue(all(row['forced_review'] for row in rows))
        questions = {row['generation_mode']:row['content']['questions'] for row in rows}
        self.assertTrue(all(q['difficulty']=='foundation' for q in questions['rule_template']))
        self.assertEqual(questions['research_generator'][0]['error_tags'], ['boundary_condition'])
