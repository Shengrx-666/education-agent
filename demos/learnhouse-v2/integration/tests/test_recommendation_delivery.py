"""在临时 PostgreSQL 上验证正式 B 导入、逐题展示和版本化打开。"""
from datetime import datetime
import json
import unittest
from unittest.mock import AsyncMock, patch

import test_recommendation_handoff as qa


class MixedBank(qa.SingleUserDatabase):
    def run(self, sql):
        # 同一作业放两道同知识点的不同题，验证不会按 binding_id 合并。
        sql = sql.replace("'item_id','q2','prompt','QA','maximum_score',40,'knowledge_point_ids','[]'::jsonb",
                          "'item_id','q2','type','short_answer','prompt','解释分支',"
                          "'maximum_score',40,'knowledge_point_ids',jsonb_build_array(kp)")
        super().run(sql)

    async def rows(self, db, sql, **params):
        rows = await super().rows(db, sql, **params)
        for row in rows:
            # pgserver's JSON bridge serializes both timestamps. Match the real driver.
            for key in ('due_at', 'checked_at'):
                if isinstance(row.get(key), str):
                    row[key] = datetime.fromisoformat(row[key])
        return rows


@unittest.skipUnless(qa.DEPS, '需要隔离 PostgreSQL 测试依赖')
class DeliveryTests(qa.DemoTestBase):
    async def asyncSetUp(self):
        with patch.object(qa, 'SingleUserDatabase', MixedBank):
            await super().asyncSetUp()
        # 保留真实选题 SQL，替换上游登录与课程成员服务。
        self.enterContext(patch.object(self.rt.b, 'require_course', AsyncMock()))
        self.enterContext(patch.object(self.rt.b, 'resource_version', AsyncMock()))
        await self.work()

    async def test_ranked_open_and_snapshot(self):
        from jsonschema import Draft202012Validator
        view = (await self.client.get(self.base)).json()
        schema = self.rt.b.SCHEMAS
        Draft202012Validator({**schema, '$ref':'#/components/schemas/RecommendationView'}).validate(view)
        self.assertEqual([x['practice']['position'] for x in view['items']], [1, 2])
        self.assertNotIn('synthetic-e1', json.dumps(view))
        self.assertNotIn('evidence_ids', json.dumps(view))
        self.assertNotIn('合成验收', json.dumps(view, ensure_ascii=False))
        path = view['items'][1]['open_api_path']
        self.assertTrue(path.endswith('?rank=2'))
        opened = await self.client.get(path)
        self.assertEqual(opened.status_code, 200, opened.text)
        body = opened.json()
        Draft202012Validator({**schema, '$ref':'#/components/schemas/RecommendedExercise'}).validate(body)
        self.assertEqual(body['recommended_position'], 2)
        self.assertEqual(body['question_content']['questions'][1]['item_id'], 'q2')
        self.assertNotIn('answer_key', body)
        for bad in (path.split('?')[0], path.replace('rank=2', 'rank=9')):
            self.assertEqual((await self.client.get(bad)).status_code, 404)
        payload = self.pg.query("SELECT payload FROM ea.outbox_event WHERE event_type='recommendation.imported.B.v1'")[0]['payload']
        self.assertEqual(payload['resources'][1]['evidence_ids'], ['synthetic-e1'])
        self.assertEqual(payload['resources'][1]['rank'], 2)
        # 同一画像出现新决策后，旧推荐不能再打开。
        with patch.object(self.rt.ri, '_decision_row', AsyncMock(
                side_effect=[await self.rt.ri._decision_row(None, self.actor, 10, 2, view['id']), {'id':'new'}])):
            self.assertEqual((await self.client.get(path)).status_code, 409)

    async def test_unavailable_after_rejection(self):
        view = (await self.client.get(self.base)).json()
        path = view['items'][0]['open_api_path']
        self.pg.run("""INSERT INTO ea.content_check(org_id,course_id,resource_version_id,policy_version_id,
            check_kind,verdict,checker_version,actor_id,reason)
            SELECT org_id,course_id,resource_version_id,policy_version_id,'human_review','reject','qa',
                   actor_id,'复核未通过' FROM ea.content_check WHERE verdict='approve'""")
        after = (await self.client.get(self.base)).json()
        self.assertEqual((after['state'], after['items']), ('stale', []))
        self.assertEqual((await self.client.get(path)).status_code, 404)
