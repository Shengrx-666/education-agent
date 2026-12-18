"""用独立 PostgreSQL 验证审核、权限、撤回和提交历史。"""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_recommendation_handoff as qa


class CandidateDatabase(qa.SingleUserDatabase):
    def __init__(self, root, scenario):
        self.scenario = scenario
        super().__init__(root)

    # 仅在初始化临时库时补齐旧样例的题型和作答次数。
    def run(self, sql):
        if "INSERT INTO ea.assignment_binding" in sql:
            sql = sql.replace("due_at,created_by)", "due_at,max_attempts,created_by)")
            sql = sql.replace("now()+interval '1 day',teacher", "now()+interval '1 day',2,teacher")
            if self.scenario.startswith("test_sequence"):
                sql = sql.replace("'type','boolean','item_id','q1'", "'type','code_text','item_id','q1'")
                sql = sql.replace("'item_id','q2'", "'type','boolean','item_id','q2'")
                if self.scenario.endswith("ambiguous"):
                    sql = sql.replace("'knowledge_point_ids','[]'::jsonb", "'knowledge_point_ids',jsonb_build_array(kp)")
                # 同一知识点另发一份新练习。
                start = sql.index("    INSERT INTO ea.resource(")
                end = sql.index("    INSERT INTO ea.note_permission")
                extra = sql[start:end].replace("1,10,20,1,version", "1,10,20,2,version")
                extra = extra.replace("'q1','prompt','QA'", """'new','prompt','新区间判断',
                    'difficulty','standard','error_tags',jsonb_build_array('boundary_condition')""")
                sql = sql[:end] + extra + sql[end:]
            if self.scenario == "test_assessment_exam":
                sql = sql.replace("jsonb_build_object('knowledge_point_ids'",
                                  "jsonb_build_object('assessment',jsonb_build_object('kind','exam'),'knowledge_point_ids'")
            if self.scenario == "test_manifest_exam":
                sql = sql.replace("created_by,content) VALUES(1,10,resource",
                                  "created_by,source_manifest,content) VALUES(1,10,resource")
                sql = sql.replace("'demo',teacher,", """'demo',teacher,'{"assessment":{"kind":"exam"}}',""")
            if self.scenario == "test_exam_purpose":
                sql = sql.replace("jsonb_build_object('knowledge_point_ids'", "jsonb_build_object('resource_purpose','exam','knowledge_point_ids'")
            if self.scenario == "test_exam":
                sql = sql.replace("created_by,content) VALUES(1,10,resource",
                                  "created_by,source_manifest,content) VALUES(1,10,resource")
                sql = sql.replace("'demo',teacher,", """'demo',teacher,'{"resource_kind":"exam"}',""")
            if self.scenario == "test_no_review":
                sql = sql.replace("created_by,content) VALUES(1,10,resource",
                                  "created_by,forced_review,content) VALUES(1,10,resource")
                sql = sql.replace("'demo',teacher,", "'demo',teacher,false,")
                sql = sql.replace("'ready','teacher','demo'", "'ready','rule_template','demo'")
                sql = sql.replace("checker,reviewer,policy", "checker,NULL,policy")
        super().run(sql)


@unittest.skipUnless(qa.DEPS, "需要项目 PostgreSQL 测试依赖")
class CandidateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pg = self.pg = CandidateDatabase(Path(self.enterContext(TemporaryDirectory())), self._testMethodName)
        self.enterContext(patch.object(sys, "path", [str(qa.API), *sys.path]))
        self.enterContext(patch.dict(sys.modules, qa.upstream_stubs()))
        from src.education import recommendation_candidates as candidates, recommendation_mapping as mapping
        from src.education import recommendation_import
        self.sequence = candidates.resolve_practice_sequence
        self.enterContext(patch.object(recommendation_import, "require_course", AsyncMock()))
        self.enterContext(patch.object(mapping.b, "execute", pg.execute))
        self.resolve = candidates.resolve_question_candidates
        self.enterContext(patch.object(mapping, "require_course", AsyncMock()))
        self.classes = self.enterContext(patch.object(mapping, "allowed_class_ids", AsyncMock(return_value=[11])))
        for name in ("rows", "one"):
            self.enterContext(patch.object(mapping.b, name, getattr(pg, name)))
        pg.run("""
            WITH task AS (
              INSERT INTO ea.task_run(org_id,course_id,requested_by,operation,idempotency_key,input_hash)
              SELECT 1,10,id,'profile_update','profile',repeat('a',64) FROM ea.principal WHERE user_id=2
              RETURNING id
            )
            INSERT INTO ea.profile_version(org_id,course_id,student_id,version,trigger_type,trigger_event_key,
                task_id,method_kind,capability_status,method_version,provenance,input_hash)
            SELECT 1,10,2,1,'rebuild','p',id,'research_prototype','unvalidated','qa','demo',repeat('b',64)
            FROM task""")
        version = pg.query("SELECT id FROM ea.profile_version")[0]["id"]
        self.actor = SimpleNamespace(org_id=1, user_id=2, role="student")
        self.plan = dict(schema="practice-needs-v1", student_id="2", profile_version_id=version,
                         decision="recommend", needs=[dict(concept_id="java.condition", strategy="diagnostic",
                                                           preferred_types=[], preferred_difficulty=None)])

    async def items(self):
        return (await self.resolve(None, self.actor, 10, self.plan))["java.condition"]

    async def test_scope_and_withdrawal(self):
        from fastapi import HTTPException
        self.assertEqual([q["item_id"] for q in await self.items()], ["q1"])
        for change, status in [(dict(student_id="3"), 403), (dict(profile_version_id="old"), 409)]:
            with self.assertRaises(HTTPException) as exc:
                await self.resolve(None, self.actor, 10, self.plan | change)
            self.assertEqual(exc.exception.status_code, status)
        self.classes.return_value = []
        self.assertEqual(await self.items(), [])
        self.classes.return_value = [11]
        self.pg.run("""INSERT INTO ea.publication_event(org_id,course_id,resource_version_id,usergroup_id,
            event_no,previous_event_id,action,policy_version_id,actor_id,reason)
            SELECT org_id,course_id,resource_version_id,usergroup_id,2,id,'withdraw',policy_version_id,
                   actor_id,'撤回' FROM ea.publication_event""")
        self.assertEqual(await self.items(), [])

    async def test_exam(self):
        self.assertEqual(await self.items(), [])

    async def test_assessment_exam(self):
        self.assertEqual(await self.items(), [])

    async def test_manifest_exam(self):
        self.assertEqual(await self.items(), [])

    async def test_exam_purpose(self):
        self.assertEqual(await self.items(), [])

    async def test_no_review(self):
        self.assertEqual(await self.items(), [])

    async def test_rejected_after_review(self):
        self.pg.run("""INSERT INTO ea.content_check(org_id,course_id,resource_version_id,policy_version_id,
            check_kind,verdict,checker_version,actor_id,reason)
            SELECT org_id,course_id,resource_version_id,policy_version_id,'human_review','reject','qa',
                   actor_id,'复核未通过' FROM ea.content_check WHERE verdict='approve'""")
        self.assertEqual(await self.items(), [])

    async def test_draft_and_submission(self):
        self.pg.run("""INSERT INTO ea.attempt(org_id,course_id,recipient_id,binding_id,student_id,
            attempt_no,resource_version_id,rubric_version_id,start_key)
            SELECT 1,10,r.id,b.id,2,1,b.resource_version_id,b.rubric_version_id,'start'
            FROM ea.assignment_recipient r JOIN ea.assignment_binding b ON b.id=r.binding_id""")
        self.assertEqual(len(await self.items()), 1)
        self.pg.run("""INSERT INTO ea.submission(org_id,course_id,attempt_id,student_id,idempotency_key,
            request_hash,answer_snapshot,provenance)
            SELECT 1,10,id,2,'submit',repeat('a',64),'{"answers":[{"item_id":"q1","value":false}]}','demo'
            FROM ea.attempt""")
        self.assertEqual(await self.items(), [])

    async def _graded_sequence(self):
        # 原练习已提交，画像只引用这次有效评分。
        self.pg.run("""
            INSERT INTO ea.attempt(org_id,course_id,recipient_id,binding_id,student_id,
                attempt_no,resource_version_id,rubric_version_id,start_key)
            SELECT 1,10,r.id,b.id,2,1,b.resource_version_id,b.rubric_version_id,'start'
            FROM ea.assignment_recipient r JOIN ea.assignment_binding b ON b.id=r.binding_id WHERE b.version=1;
            INSERT INTO ea.submission(org_id,course_id,attempt_id,student_id,idempotency_key,
                request_hash,answer_snapshot,provenance)
            SELECT 1,10,id,2,'submit',repeat('a',64),
                '{"answers":[{"item_id":"q1","value":"x > 0"},{"item_id":"q2","value":false}]}','demo'
            FROM ea.attempt;
            INSERT INTO ea.evaluation(org_id,course_id,submission_id,student_id,rubric_version_id,
                policy_version_id,source,outcome,score,maximum_score,producer_version,actor_id)
            SELECT 1,10,s.id,2,b.rubric_version_id,b.policy_version_id,'teacher','scored',60,100,'qa',b.created_by
            FROM ea.submission s JOIN ea.attempt a ON s.attempt_id=a.id JOIN ea.assignment_binding b ON a.binding_id=b.id;
            INSERT INTO ea.grade_revision(org_id,course_id,submission_id,student_id,evaluation_id,revision,reason,actor_id)
            SELECT 1,10,submission_id,2,id,1,'已批阅',actor_id FROM ea.evaluation;
            INSERT INTO ea.evidence_event(org_id,course_id,student_id,knowledge_point_id,grade_revision_id,
                source_type,provenance,judgment_source,source_event_key,observed_at)
            SELECT 1,10,2,k.id,g.id,'effective_grade','demo','teacher','graded',now()
            FROM ea.grade_revision g CROSS JOIN ea.knowledge_point k;
            WITH task AS (
                INSERT INTO ea.task_run(org_id,course_id,requested_by,operation,idempotency_key,input_hash)
                SELECT 1,10,id,'profile_update','next',repeat('a',64) FROM ea.principal WHERE user_id=2
                RETURNING id
            )
            INSERT INTO ea.profile_version(org_id,course_id,student_id,version,previous_version_id,trigger_type,
                trigger_event_key,task_id,method_kind,capability_status,method_version,provenance,input_hash,evidence_manifest)
            SELECT 1,10,2,2,p.id,'rebuild','next',task.id,'research_prototype','unvalidated','qa','demo',
                repeat('b',64),jsonb_build_array(jsonb_build_object('record_id','e0','evidence_id',e.id))
            FROM task CROSS JOIN ea.profile_version p CROSS JOIN ea.evidence_event e
            WHERE e.source_type='effective_grade'""")
        self.plan["profile_version_id"] = self.pg.query("SELECT id FROM ea.profile_version WHERE version=2")[0]["id"]
        self.plan["needs"][0].update(strategy="targeted", preferred_types=["code_text"],
            preferred_difficulty="standard", evidence_ids=["e0"],
            recent_errors=[dict(evidence_id="e0", error_type="boundary_condition")])
        result = await self.sequence(None, self.actor, 10, self.plan)
        self.assertEqual([i["item_id"] for i in result["items"]], ["new"])
        return result["items"][0]["match_relations"]

    async def test_sequence_source(self):
        from fastapi import HTTPException
        self.assertTrue(all((await self._graded_sequence()).values()))
        self.plan["needs"][0]["evidence_ids"] = ["missing"]
        with self.assertRaises(HTTPException) as exc:
            await self.sequence(None, self.actor, 10, self.plan)
        self.assertEqual(exc.exception.status_code, 409)

    async def test_sequence_ambiguous(self):
        self.assertIsNone((await self._graded_sequence())["same_question_type"])

    async def test_sequence_v2_ambiguous(self):
        from fastapi import HTTPException
        from recommendation.profile_handoff import apply_profile
        await self._graded_sequence()
        row = self.pg.query("SELECT * FROM ea.profile_version WHERE version=2")[0]
        event = self.pg.query("SELECT * FROM ea.evidence_event WHERE source_type='effective_grade'")[0]
        issue = dict(concept_code='java.condition',knowledge_point_id=event['knowledge_point_id'],
                     status='Bad',item_id='q1',question_type='code_text',evidence_id=str(event['id']),
                     error_category='careless_mistake',error_subtype='boundary_omission')
        point = dict(mastery_tier='needs_consolidation',by_question_type={'boolean':{'Good':1}})
        row['research_fields'] = dict(exposed_issues={'items':[issue]},profile_dimensions=dict(
            knowledge_mastery={'concepts':{'java.condition':point}},
            short_term_state={'recent_error_subtypes':['boundary_omission']}))
        apply_profile(self.plan,row,['e0'])
        result = await self.sequence(None,self.actor,10,self.plan)
        self.assertTrue(all(result['items'][0]['match_relations'].values()))
        self.assertEqual(result['items'][0]['source_items'][0]['item_id'],'q1')
        self.plan['needs'][0]['recent_errors'][0]['item_id']='q2'
        with self.assertRaises(HTTPException) as error:
            await self.sequence(None,self.actor,10,self.plan)
        self.assertEqual(error.exception.status_code,409)
