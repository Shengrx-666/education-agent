"""三名虚拟学生两轮验收，临时 PostgreSQL、合成身份、离线画像与推荐模型响应。

不连接演示库，不读取真实模型密钥，不执行 Java。通过实际 HTTP 路由与正式 B
工作进程运行。模型替身对所有学生只给出相同知识点，差异化选题由真实业务代码决定。
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_recommendation_closed_loop as loop
from research_adapter import ResearchAdapter
from test_recommendation_worker import CLI


COURSE = '/courses/10'
KINDS = ('single_choice', 'boolean', 'short_answer', 'code_text')
LABELS = {2: '甲', 3: '乙', 4: '丙'}


@unittest.skipUnless(loop.qa.DEPS, '需要临时 PostgreSQL 和 V2 API 测试依赖')
class ThreeStudentRounds(unittest.IsolatedAsyncioTestCase):
    request = loop.ClosedLoopTests.request

    async def asyncSetUp(self):
        await loop.ClosedLoopTests.asyncSetUp(self)
        from src.education.security import Actor, require_current_actor

        self.inputs = self.root / 'inputs'
        self.inputs.mkdir(mode=0o700)
        self.config = self.root / 'offline.env'
        self.config.write_text(
            'ZZZ_MODEL=qa\nZZZ_BASE_URL=https://offline.invalid\nZZZ_API_KEY=fixture\n', encoding='utf8')
        self.enterContext(patch.dict(
            os.environ, EA_PROFILING_FIXTURE_COURSE_ID='10', EA_PROFILING_ENABLE_PAID='0',
            EA_PROFILING_ALLOW_DEMO_MODEL='0', EA_DEMO_PROFILE_AUTORUN='0', EA_RECOMMENDATION_AUTO='1',
            EA_PROFILING_STORAGE_DIR=str(self.root / 'profiles'),
            EA_RECOMMENDATION_INPUT_STORE=str(self.inputs), EA_RECOMMENDATION_STORE=str(self.root / 'results')))
        os.environ.pop('EA_PROFILING_ENV_FILE', None)

        # 仅预置班级成员和上游作业空壳。教材、题目、作答、评分、画像和推荐走业务流程。
        self.students = {2: self.student}
        async with self.sessions() as db:
            statements = (
                "UPDATE ea.assignment_binding SET status='paused',state_reason='fixture' WHERE assignment_id=20",
                """INSERT INTO public."user"(id,username) VALUES (3,'乙'),(4,'丙')""",
                "INSERT INTO public.userorganization(user_id,org_id) VALUES (3,1),(4,1)",
                "INSERT INTO public.usergroupuser(usergroup_id,user_id,org_id) VALUES (11,3,1),(11,4,1)",
                "INSERT INTO ea.principal(org_id,kind,user_id) VALUES (1,'human',3),(1,'human',4)",
                "INSERT INTO public.assignment(id,course_id,org_id,title) VALUES (22,10,1,'条件与分支复测')",
            )
            for sql in statements:
                await self.b.execute(db, sql)
            for uid in (3, 4):
                row = await self.b.one(db, 'SELECT id FROM ea.principal WHERE user_id=:uid', uid=uid)
                actor = Actor(str(row['id']), uid, 1, 'student', '', LABELS[uid], '', ())
                self.students[uid] = await require_current_actor(db, actor)
            await db.commit()
        self.common = dict(policy_version_id=self.policy, knowledge_point_ids=[self.point])
        source = Path(__file__).resolve().parents[2] / 'deliverables/03-demo/java-conditionals-teaching-text.md'
        uploaded = await self.request(self.teacher, COURSE + '/resources', dict(
            self.common, kind='source_text', title='Think Java 第五章 · 条件与逻辑',
            text=source.read_text(encoding='utf8')), self.tag)
        self.source = uploaded['resource_version_id']

    async def prepare(self, followup):
        """首套使用 12 月 17 日题稿，复测使用同一教材生成不同题，再由教师标注边界专项。"""
        counts = [dict(type=t, count=1, points=p) for t, p in zip(KINDS, (2, 2, 6, 10))]
        plan = dict(kind='exercise', sections=counts, difficulty='standard', duration_minutes=0,
                    total_points=20, distribution=dict(foundation=40, standard=40, challenge=20))
        data = dict(self.common, source_version_id=self.source, assessment=plan, mode='rule_template',
                    requirement='配合教材检查条件分支与临界值判断', budget_limit=0, max_attempts=1)
        if followup:
            plan['distribution'] = dict(foundation=50, standard=50, challenge=0)
        else:
            data['saved_assessment'] = 'luna-20261217'
        task = await self.request(self.teacher, COURSE + '/generation-runs', data, self.tag)
        self.assertEqual(task['status'], 'succeeded')
        path = '/resources/' + task['result_refs']['resource_id']
        await self.request(self.student, path, expected=403)
        draft = await self.request(self.teacher, path)
        self.assertEqual(draft['source_materials'][0]['resource_version_id'], self.source)
        if followup:
            content, restricted = draft['content'], draft['restricted_content']
            # 在教师修订版本中指定真实边界场景，标签不从学生分数推导。
            content['questions'][3].update(
                prompt='实现 static int fee(int weight)。重量为正整数。重量不超过 3 时返回 5，'
                       '不超过 8 时返回 9，其余返回 15。注意检查重量恰好为 3 和 8 的情况。',
                error_tags=['boundary_omission'])
            restricted['answers'][3].update(
                value='static int fee(int weight) { if (weight <= 3) return 5; else if (weight <= 8) return 9; else return 15; }',
                rationale='两个分段上界都包含临界值，先判断较小的上界。')
            await self.request(self.teacher, path + '/versions', dict(
                expected_version=draft['version']['version'], policy_version_id=self.policy,
                content=content, restricted_content=restricted, reason='核对分段条件与两个临界值'),
                draft['etag'])
            draft = await self.request(self.teacher, path)
        version = draft['version']
        checks = '/resource-versions/' + version['id']
        tag = version['etag']
        check = await self.request(self.teacher, checks + '/checks',
                                   dict(check_kind='deterministic', policy_version_id=self.policy), tag)
        self.assertEqual(check['verdict'], 'pass', check)
        publish = dict(action='publish', usergroup_id=11, expected_event_no=0, previous_event_id=None,
                       validation_id=check['id'], review_id=None, policy_version_id=self.policy, reason='离线验收')
        await self.request(self.teacher, checks + '/publication-events', publish, tag, expected=409)
        review = await self.request(self.teacher, checks + '/checks', dict(
            check_kind='human_review', policy_version_id=self.policy, validation_id=check['id'],
            verdict='approve', reason='合成教师确认题面、答案及教材依据'), tag)
        publish['review_id'] = review['id']
        published = await self.request(self.teacher, checks + '/publication-events', publish, tag)
        questions = draft['content']['questions']
        self.assertEqual(tuple(q['type'] for q in questions), KINDS)
        rubric = [dict(criterion_id=q['item_id'], item_id=q['item_id'], description=q['rubric'],
                       maximum_score=q['maximum_score'], knowledge_point_ids=q['knowledge_point_ids'])
                  for q in questions]
        now = datetime.now(timezone.utc)
        binding = await self.request(self.teacher, COURSE + '/bindings', dict(
            assignment_id=22 if followup else 21, title='条件与分支复测' if followup else '条件与分支初测',
            description='合成学习活动', resource_version_id=version['id'],
            rubric_version_id=None, new_rubric=dict(criteria=rubric, maximum_score=20),
            policy_version_id=self.policy, publication_event_id=published['id'], usergroup_id=11,
            opens_at=(now - timedelta(minutes=1)).isoformat(), due_at=(now + timedelta(days=1)).isoformat(),
            max_attempts=1, answer_release='after_effective', allow_review=False), self.tag)
        answers = {a['item_id']: a['value'] for a in draft['restricted_content']['answers']}
        return binding['id'], answers

    async def submit(self, uid, sheet, suggestion=None):
        student = self.students[uid]
        binding, key = sheet
        path = '/bindings/' + binding
        if suggestion:
            primary, = [row for row in suggestion['items'] if row['practice']['primary']]
            opened = await self.request(student, primary['open_api_path'])
            self.assertEqual(opened['id'], binding)
            self.assertEqual(opened['recommended_position'], primary['practice']['position'])
            options = dict(recommendation_id=suggestion['id'], recommendation_rank=primary['practice']['rank'])
        else:
            opened = await self.request(student, path)
            options = {}
        self.assertNotIn('answer_key', opened)
        for field in ('source_locator', 'error_tags', 'error_subtype'):
            self.assertNotIn(field, json.dumps(opened))
        started = await self.request(student, path + '/attempts',
                                     dict(options, recipient_id=opened['recipient']['id']), opened['etag'])
        values = dict(key)
        if sheet == self.initial and uid == 2:
            values.update(q1='B', q2=False)
        if sheet == self.initial and uid == 3:
            values['q4'] = values['q4'].replace('temperature <= -20', 'temperature < -20')
            self.assertNotEqual(values['q4'], key['q4'])
        answers = [dict(item_id=k, value=v) for k, v in values.items()]
        path = '/attempts/' + started['id']
        saved = await self.request(student, path + '/draft', dict(
            draft=dict(answers=answers), expected_version=started['draft_revision']), started['etag'], method='PUT')
        receipt = await self.request(student, path + '/submissions', dict(
            answer_hash=saved['draft_hash'], expected_version=saved['draft_revision']), saved['etag'])
        self.assertEqual(receipt['evaluation_state'], 'needs_teacher')
        return receipt['submission_id']

    async def grade(self, uid, submission, *, initial, previous=None):
        path = '/submissions/' + submission
        graded = [dict(item_id=f'q{i}', score=score, feedback='正确')
                  for i, score in enumerate((2, 2, 6, 10), 1)]
        if initial and uid == 2:
            graded[0].update(score=0, feedback='混淆条件分支，误选未通过', misconception='条件分支选择错误')
            graded[1].update(score=0, feedback='没有理解逻辑或的含义', misconception='逻辑或理解错误')
        if initial and uid == 3:
            graded[3].update(score=7 if previous else 6, feedback='边界遗漏，温度为 -20 时应输出严寒',
                             boundary_issue='临界值 -20 缺少等号')
        revision = previous['revision'] if previous else 0
        tag = self.b.etag(revision)
        total = sum(q['score'] for q in graded)
        review = await self.request(self.teacher, path + '/evaluations', dict(
            source='teacher', maximum_score=20, score=total, feedback='逐题批阅', reason='按量规复核',
            item_scores=graded, based_on_ai_evaluation_id=None), tag)
        return await self.request(self.teacher, path + '/grade-revisions', dict(
            evaluation_id=review['id'], expected_version=revision,
            supersedes_id=previous['id'] if previous else None, reason='合成教师确认成绩'), tag)

    async def recommend(self, uid, version):
        from src.education.recommendation_grades import next_profile_job
        from src.education.recommendation_worker import run_one
        from src.education.recommendation_import import EVENT

        student = self.students[uid]
        path = f'{COURSE}/students/{uid}'
        teacher_view = await self.request(self.teacher, path + '/learning-state')
        state = await self.request(student, path + '/learning-state')
        self.assertEqual(state['profile_version_id'], teacher_view['profile_version_id'])
        self.assertFalse(state.get('evidence') or state.get('observations') or state.get('profile_dimensions'))
        self.assertTrue(teacher_view['profile_dimensions']['knowledge_mastery']['concepts']['java.condition'])
        self.assertTrue(teacher_view['evidence'])
        job = await next_profile_job(self.sessions, Decimal(1), self.inputs, allow_demo=True)
        self.assertIsNotNone(job, (uid, version))
        async with self.sessions() as db:
            profile = await self.b.one(db, 'SELECT * FROM ea.profile_version WHERE id=:id',
                                       id=teacher_view['profile_version_id'])
            self.assertEqual((profile['student_id'], profile['version']), (uid, version))
            self.assertEqual(profile['method_kind'], 'research_prototype')
        records = list(dict.fromkeys(row['record_id'] for row in profile['evidence_manifest']))
        self.assertEqual(len(records), min(2, version))
        calls = []

        def adapter(storage, current, **kwargs):
            def transport(argv, *, cwd, timeout):
                # 固定模型返回同一个目标并引用全部有效作答，真实引擎负责时序、错因和选题。
                calls.append(1)
                script = CLI.replace("['synthetic-e1']", repr(records))
                result = subprocess.run([sys.executable, '-B', '-c', script, 'recommend', *argv[2:]],
                                        cwd=cwd, timeout=timeout, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr[-400:])
                return result
            return ResearchAdapter(storage, current, fixture_transport=True, transport=transport, **kwargs)

        receipt = await run_one(self.sessions, job, Decimal(1), 1, self.inputs, self.root / 'results',
                                self.config, adapter_factory=adapter, allow_demo_grades=True)
        self.assertEqual(len(calls), 1)
        view = await self.request(student, path + '/recommendations')
        self.assertEqual(view['id'], receipt['recommendation_version_id'])
        self.assertEqual(view['profile_version_id'], state['profile_version_id'])
        self.assertEqual(view['strategy'], 'research_B')
        self.assertNotEqual(view['state'], 'stale')
        for hidden in ('evidence_id', 'evidence_refs', 'answer_snapshot', 'sources', 'source_items',
                       'evidence_count', 'observed_at', 'event_ids', 'grade_event_ids', 'bank_gap'):
            self.assertNotIn('"' + hidden + '"', json.dumps(view))
        async with self.sessions() as db:
            event = await self.b.one(db, '''SELECT payload FROM ea.outbox_event
                WHERE event_type=:event AND aggregate_id=:version''', event=EVENT, version=view['id'])
        need, = event['payload']['practice_plan']['needs']
        self.assertEqual(need['concept_id'], 'java.condition')
        self.assertEqual(need.get('mastery_tier'), teacher_view['profile_dimensions'][
            'knowledge_mastery']['concepts']['java.condition']['mastery_tier'])
        if os.getenv('EA_QA_ROUNDS_SUMMARY') == '1':
            primary = [r['practice']['position'] for r in view['items'] if r['practice']['primary']]
            dims = teacher_view['profile_dimensions']
            print(f"{LABELS[uid]} v{version} {dims['short_term_state']['latest_score']:g}/20 "
                  f"{dims['long_term_performance']['overall_trend']} {need['strategy']} "
                  f"{view['state']} primary={primary}")
        return view, teacher_view, need

    async def test_two_rounds_then_regrade_initial(self):
        self.initial = await self.prepare(False)
        followup = await self.prepare(True)
        first, grades, recommendations = {}, {}, {}
        for uid, actor in self.students.items():
            first[uid] = await self.submit(uid, self.initial)
            grades[uid] = await self.grade(uid, first[uid], initial=True)
            # 甲乙总分相同，首轮必须按不同错误分流。
            self.assertEqual(grades[uid]['score'], 20 if uid == 4 else 16)
            view, teacher, need = await self.recommend(uid, 1)
            recommendations[uid] = view
            evidence = teacher['evidence'][0]['id']
            detail = await self.request(self.teacher, '/evidence/' + evidence + '/content')
            self.assertEqual(detail['submission_id'], first[uid])
            self.assertEqual(len(detail['effective_grade']['item_scores']), 4)
            self.assertEqual(len(detail['answer_snapshot']['answers']), 4)
            await self.request(actor, '/evidence/' + evidence + '/content', expected=403)
            if uid == 4:
                self.assertEqual(need['strategy'], 'extension')
                self.assertEqual(view['state'], 'deferred')
                self.assertFalse(view['items'])
                continue
            self.assertEqual(view['state'], 'ready')
            primary, = [item['practice'] for item in view['items'] if item['practice']['primary']]
            if uid == 2:
                self.assertEqual(primary['strategy'], 'foundation')
                self.assertIn(primary['type'], ('single_choice', 'boolean'))
            else:
                self.assertEqual((primary['strategy'], primary['type']), ('targeted', 'code_text'))
                self.assertTrue(primary['match_relations']['same_error_type'])
                self.assertEqual(primary['position'], 4)
        await self.request(self.students[3], COURSE + '/students/2/recommendations', expected=403)

        for uid in self.students:
            # 丙暂无合适的跨知识点进阶练习，仍可直接参加全班复测。
            suggestion = recommendations[uid] if uid != 4 else None
            second = await self.submit(uid, followup, suggestion)
            self.assertNotEqual(second, first[uid])
            improved = await self.grade(uid, second, initial=False)
            self.assertEqual(improved['score'], 20)
            view, teacher, need = await self.recommend(uid, 2)
            dims = teacher['profile_dimensions']
            self.assertEqual(dims['learning_behavior']['submission_count'], 2)
            self.assertEqual(dims['long_term_performance']['overall_trend'],
                             'stable_good' if uid == 4 else 'improving')
            self.assertNotIn(need['strategy'], ('foundation', 'targeted'))
            self.assertFalse(need['recent_errors'])
            self.assertFalse(view['items'], '两份练习均已提交，不能重复推荐')
            if suggestion:
                self.actor = self.students[uid]
                self.assertIn((await self.client.get(suggestion['items'][0]['open_api_path'])).status_code,
                              (404, 409))
        corrected = await self.grade(3, first[3], initial=True, previous=grades[3])
        self.assertEqual(corrected['score'], 17)
        view, teacher, need = await self.recommend(3, 3)
        self.assertEqual(teacher['profile_dimensions']['learning_behavior']['submission_count'], 2)
        self.assertEqual(teacher['profile_dimensions']['short_term_state']['latest_score'], 20)
        self.assertFalse(need['recent_errors'])
        self.assertNotIn(need['strategy'], ('foundation', 'targeted'))
        self.assertFalse(view['items'])
