"""混合题型动态学生画像 V2.2 综合测试。

覆盖：
1. 单选 + 判断 + 简答 + Java 代码混合题型逐题分析与三类错误区分（知识理解 / 粗心失误 / 格式语法）；
2. 同一名学生两轮作答前后画像版本对比（version_diff_summary）及教师改分后重算；
3. 情绪与学习动机默认 unknown（不从成绩推断）-> 学生主动自报 -> observed 与证据回溯；
4. 学生 A（基础薄弱）/ B（边界待巩固）/ C（基础稳定）三类差异化画像与下游推荐快照兼容；
5. business_schema.json (OpenAPI) 严格 Schema 校验与师生权限脱敏隔离。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

TESTS_DIR = Path(__file__).resolve().parent
INTEGRATION_DIR = TESTS_DIR.parent
REPO_ROOT = INTEGRATION_DIR.parents[2]
API_DIR = REPO_ROOT / "demos" / "learnhouse-v2" / "upstream" / "learnhouse" / "apps" / "api"
API_SRC_DIR = API_DIR / "src"
for p in (str(REPO_ROOT), str(INTEGRATION_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import profiling_runner as pr
import recommendation_input as ri
from profiling.mixed_analyzer import (
    BehaviorStats,
    SelfReportRecord,
    normalize_difficulty,
    normalize_resource_purpose,
)
from test_profiling_runner import _DummyDB, _load_business_module, _run_coro


def _mixed_resource_content(kp_cond: str, kp_bool: str) -> dict:
    """构造包含单选、判断、简答、代码 4 种题型的混合练习资源（严格对齐 V2 schema）。"""
    return {
        "schema_version": "1",
        "title": "Java 条件判断综合混合练习",
        "difficulty": "standard",
        "resource_purpose": "practice",
        "questions": [
            {
                "item_id": "q1",
                "type": "single_choice",
                "prompt": "下列哪一个运算符表示 Java 中的逻辑与？",
                "choices": [
                    {"key": "A", "label": "&&"},
                    {"key": "B", "label": "||"},
                    {"key": "C", "label": "="},
                    {"key": "D", "label": "!="},
                ],
                "knowledge_point_ids": [kp_bool],
                "maximum_score": 20,
            },
            {
                "item_id": "q2",
                "type": "boolean",
                "prompt": "判断：在 Java 中，表达式 (a > 0 && b > 0) 具有短路求值特性。",
                "knowledge_point_ids": [kp_bool],
                "maximum_score": 20,
            },
            {
                "item_id": "q3",
                "type": "short_answer",
                "prompt": "简述 if-else if-else 多分支判断中，条件书写顺序为什么重要。",
                "knowledge_point_ids": [kp_cond],
                "maximum_score": 20,
            },
            {
                "item_id": "q4",
                "type": "code_text",
                "language": "java",
                "prompt": "编写函数 classify(int x)，当 x >= 60 输出 Pass，否则输出 Fail。",
                "knowledge_point_ids": [kp_cond],
                "maximum_score": 40,
            },
        ],
    }


def _mixed_restricted_content() -> dict:
    return {
        "answers": [
            {"item_id": "q1", "value": "A", "rationale": "Java 中 && 表示短路逻辑与"},
            {"item_id": "q2", "value": True, "rationale": "左侧为 false 时右侧不求值"},
            {"item_id": "q3", "value": "条件按从上到下依次匹配，应先写更严格/高阈值条件，避免宽泛条件提前拦截后续分支。"},
            {"item_id": "q4", "value": 'if (x >= 60) System.out.println("Pass"); else System.out.println("Fail");'},
        ]
    }


class MixedProfilingV2Tests(unittest.TestCase):
    """覆盖混合题型引擎、五维画像聚合、后端投影、自报采集与推荐交接。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.storage_root = Path(self.tmpdir.name) / "profiles"
        self.input_store = Path(self.tmpdir.name) / "inputs"
        self.kp_cond = str(uuid4())
        self.kp_bool = str(uuid4())
        self.binding1 = str(uuid4())
        self.binding2 = str(uuid4())
        self.rv1 = str(uuid4())
        self.rv2 = str(uuid4())

        self.db = _DummyDB(self.kp_cond, self.binding1, self.binding2)
        self.db.kps = [
            {"id": self.kp_cond, "code": "java.condition", "label": "条件判断", "version": "v3"},
            {"id": self.kp_bool, "code": "java.boolean_logic", "label": "布尔逻辑与短路", "version": "v3"},
        ]
        self.db.resource_versions[self.rv1] = {
            "id": self.rv1,
            "content": _mixed_resource_content(self.kp_cond, self.kp_bool),
            "restricted_content": _mixed_restricted_content(),
            "knowledge_point_ids": [self.kp_cond, self.kp_bool],
            "source_manifest": {"difficulty": "standard", "resource_purpose": "practice"},
        }
        self.db.resource_versions[self.rv2] = {
            "id": self.rv2,
            "content": _mixed_resource_content(self.kp_cond, self.kp_bool),
            "restricted_content": _mixed_restricted_content(),
            "knowledge_point_ids": [self.kp_cond, self.kp_bool],
            "source_manifest": {"difficulty": "challenge", "resource_purpose": "remediation"},
        }
        self.business, self.HTTPException = _load_business_module(lambda: True)
        # 为纯单元测试提供 src.education.learning_progress 轻量级 stub
        import types
        # Never overwrite real package attributes or leave fake modules in later test suites.
        src_mod = types.ModuleType("src")
        edu_mod = types.ModuleType("src.education")
        self.enterContext(patch.dict(sys.modules, {"src": src_mod, "src.education": edu_mod}))
        lp_mod = types.ModuleType("src.education.learning_progress")
        async def _lp(*args, **kwargs):
            return []
        async def _vg(db, actor, course_id, student_id, *args, **kwargs):
            return {str(g["id"]) for g in db._effective_grades(actor.org_id, course_id, student_id)}
        lp_mod.learning_progress = _lp
        lp_mod.visible_grade_ids = _vg
        ri_mod = types.ModuleType("src.education.recommendation_import")
        async def _tt(*args, **kwargs):
            return None
        ri_mod.teacher_trace = _tt
        sys.modules["src.education.learning_progress"] = lp_mod
        sys.modules["src.education.recommendation_import"] = ri_mod
        setattr(src_mod, "education", edu_mod)
        setattr(edu_mod, "learning_progress", lp_mod)
        setattr(edu_mod, "recommendation_import", ri_mod)
        self.teacher_actor = SimpleNamespace(
            org_id=1,
            user_id=9,
            role="teacher",
            principal_id=str(uuid4()),
            service_id=str(uuid4()),
        )
        self.student_actor = SimpleNamespace(
            org_id=1,
            user_id=101,
            role="student",
            principal_id=str(uuid4()),
            service_id=str(uuid4()),
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def _add_submission_and_grade(
        self,
        *,
        student_id: int,
        rv_id: str,
        binding_id: str,
        answers: dict,
        score: float,
        max_score: float,
        item_scores: list[dict],
        overall_feedback: str,
        revision: int = 1,
        supersedes_id: str | None = None,
        submission_id: str | None = None,
        draft_revision: int = 2,
    ) -> tuple[dict, dict]:
        sub_id = submission_id or str(uuid4())
        att_id = str(uuid4())
        eval_id = str(uuid4())
        grade_id = str(uuid4())
        now = self.db._next_ts()

        self.db.attempts[att_id] = {"attempt_no": 1, "draft_revision": draft_revision}
        ans_list = (
            [{"item_id": k, "value": v} for k, v in answers.items()]
            if isinstance(answers, dict)
            else list(answers)
        )
        norm_scores = [
            {
                "item_id": it.get("item_id") or it.get("question_id"),
                "score": it["score"],
                "maximum_score": it["maximum_score"],
                "feedback": it.get("feedback", ""),
            }
            for it in item_scores
        ]
        sub = {
            "id": sub_id,
            "org_id": 1,
            "course_id": 7,
            "student_id": student_id,
            "attempt_id": att_id,
            "binding_id": binding_id,
            "resource_version_id": rv_id,
            "rubric_version_id": None,
            "answer_snapshot": {"answers": ans_list},
            "provenance": "demo",
            "accepted_at": now,
        }
        self.db.submissions[sub_id] = sub
        self.db.evaluations[eval_id] = {
            "id": eval_id,
            "submission_id": sub_id,
            "source": "teacher",
            "outcome": "scored",
            "score": score,
            "maximum_score": max_score,
            "feedback": {"text": overall_feedback},
            "details": {"item_scores": norm_scores},
        }
        grade = {
            "id": grade_id,
            "org_id": 1,
            "course_id": 7,
            "submission_id": sub_id,
            "student_id": student_id,
            "evaluation_id": eval_id,
            "revision": revision,
            "supersedes_id": supersedes_id,
            "reason": "教师评阅" if revision == 1 else "教师复核改分",
            "effective_at": now,
            "created_at": now,
        }
        self.db.grade_revisions.append(grade)
        return sub, grade

    def test_self_report_keys_are_scoped_to_the_student(self):
        other = SimpleNamespace(**{**vars(self.student_actor), "user_id": 102})
        records = []
        for actor, state in [(self.student_actor, "calm"), (other, "confused"), (other, "confused")]:
            result = _run_coro(self.business.record_self_report(
                self.db, actor, 7, {"emotion_state": state, "learning_goal": "fix_errors",
                                    "knowledge_point_id": self.kp_cond}, event_key="independent-request-1"))
            records.append(result["evidence_id"])
        self.assertNotEqual(records[0], records[1])
        self.assertEqual(records[1], records[2])
        self.assertEqual(len(self.db.evidence_events), 2)
        self.assertEqual([e["student_id"] for e in self.db.evidence_events], [101, 102])

    def test_assessment_contract_and_feedback(self):
        resource = self.db.resource_versions[self.rv1]
        content = resource["content"]
        content["assessment"] = {"kind": "exam", "difficulty": "challenge"}
        content["questions"][0]["difficulty"] = "foundation"
        content["questions"][1]["difficulty"] = "standard"
        content["questions"][2]["rubric"] = "先判断高分段"
        accepted = datetime(2026, 1, 10, tzinfo=timezone.utc)
        ev = pr.build_mixed_v2_evidence(
            default_evidence_id="ev", evidence_ids_by_concept={},
            submission_row={"id": "original", "accepted_at": accepted},
            resource_version_row=resource,
            grade_revision_row={"id": "new-grade", "effective_at": datetime(2026, 2, 10, tzinfo=timezone.utc)},
            evaluation_row={"score": 75, "maximum_score": 100, "details": {"item_scores": [
                {"item_id": "q4", "score": 15, "feedback": "请修改", "boundary_issue": "没有包含 60"}]}},
            kp_uuid_to_code={self.kp_cond: "java.condition", self.kp_bool: "java.boolean_logic"})
        self.assertEqual(ev.resource_purpose, "exam")
        self.assertEqual([q.difficulty for q in ev.items], ["basic", "medium", "hard", "hard"])
        self.assertEqual(ev.items[2].rubric_description, "先判断高分段")
        self.assertIn("边界问题：没有包含 60", ev.items[3].teacher_feedback)
        self.assertEqual(ev.observed_at, accepted.isoformat())

        from profiling.mixed_analyzer import MixedSubmissionAnalyzer
        concepts = {code: code for item in ev.items for code in item.concept_codes}
        validate = MixedSubmissionAnalyzer(concepts, self.fail, model_id="offline")._make_validator(ev)
        rows = [dict(item_id=item.item_id, concept_id=code, status="Unknown",
                     error_category="insufficient_evidence", error_subtype="insufficient_evidence",
                     description="缺少逐题反馈", evidence_quote="暂不能判断")
                for item in ev.items for code in item.concept_codes]
        validate({"item_diagnostics": rows})
        with self.assertRaisesRegex(ValueError, "Every submitted item"):
            validate({"item_diagnostics": rows[:-1]})
        with self.assertRaisesRegex(ValueError, "Inconsistent status"):
            validate({"item_diagnostics": [{**rows[0], "status": "Good"}, *rows[1:]]})

    def test_explicit_authorization_required_for_model_in_demo(self):
        args = dict(student_id="101", course_id="7", submissions=[SimpleNamespace(provenance="demo")], provenance="demo",
                    code_to_uuid={"java.condition": self.kp_cond}, concept_labels={}, env_file=self.storage_root / "absent")
        for cfg in ({}, {"EA_PROFILING_ENABLE_PAID": "1"}, {"EA_PROFILING_ALLOW_DEMO_MODEL": "1"}):
            with patch.dict(os.environ, cfg, clear=True):
                with self.assertRaisesRegex(pr.ProfilingRunnerError, "PAID_PROFILING_NOT_AUTHORIZED"):
                    pr.run_mixed_online_profiling(self.storage_root, **args)

    def test_concrete_boundary_and_format_evidence(self):
        from profiling.mixed_analyzer import FixtureMixedProfilingClient, _determine_mastery_tier
        client = FixtureMixedProfilingClient()

        def classify(code, feedback=""):
            return client._classify_item(
                dict(item_id="q4", question_type="code_text", prompt="分数达到 60 时输出 OK。",
                     allowed_concept_ids=["java.condition"], student_answer=code,
                     item_score=30, item_maximum_score=40, teacher_item_feedback=feedback), "", 30, 40)

        boundary = classify("return score > 60;")
        self.assertEqual(boundary[2], "boundary_omission")
        self.assertNotIn("粗心", boundary[3])
        for code in ("return score > 70;", "return score < 60;", "return score >= 60; // score > 60",
                     "return score > 60 || score == 60;", "   "):
            self.assertEqual(classify(code)[0], "Unknown")
        no_item_grade = dict(item_id="q2", question_type="single_choice", student_answer="A")
        self.assertEqual(client._classify_item(no_item_grade, "", 80, 100)[0], "Unknown")
        formatted = classify('if (x >= 60) System.out.println("OK ");', "仅多一个空格")
        self.assertEqual(formatted[2], "output_format_error")
        self.assertNotEqual(_determine_mastery_tier(
            counts={"Bad": 1}, by_difficulty={"basic": {"Bad": 1}},
            concept_errors=[{"error_category": formatted[1]}]), "weak_foundation")

    def test_enum_normalization_compatibility(self):
        """验证三方对接协议枚举双向映射一致。"""
        self.assertEqual(normalize_difficulty("foundation"), "basic")
        self.assertEqual(normalize_difficulty("standard"), "medium")
        self.assertEqual(normalize_difficulty("challenge"), "hard")
        self.assertEqual(normalize_difficulty("basic"), "basic")
        self.assertEqual(normalize_resource_purpose("remediation"), "practice")
        self.assertEqual(normalize_resource_purpose("exam"), "exam")

    def test_mixed_four_types_two_rounds_grade_correction_and_self_report(self):
        """验证 4 题型错误分类、两轮变化、教师改分重算、情绪自报与 OpenAPI 校验。"""
        env = {
            "EA_PROFILING_FIXTURE_COURSE_ID": "7",
            "EA_PROFILING_STORAGE_DIR": str(self.storage_root),
            "EA_RECOMMENDATION_INPUT_STORE": str(self.input_store),
        }
        with patch.dict(os.environ, env, clear=False):
            # 第 1 轮：单选对、判断概念错、简答仅输出格式扣分、代码漏边界 x == 60
            sub1, g1 = self._add_submission_and_grade(
                student_id=101,
                rv_id=self.rv1,
                binding_id=self.binding1,
                answers={
                    "q1": "A",
                    "q2": False,
                    "q3": "先写高阈值再写低阈值",
                    "q4": 'if (x > 60) System.out.println("Pass"); else System.out.println("Fail");',
                },
                score=66,
                max_score=100,
                item_scores=[
                    {"question_id": "q1", "score": 20, "maximum_score": 20, "feedback": "选择正确"},
                    {"question_id": "q2", "score": 0, "maximum_score": 20, "feedback": "概念错误：&& 具有短路特性"},
                    {"question_id": "q3", "score": 16, "maximum_score": 20, "feedback": "表述格式略简略，扣分仅因输出格式不规范"},
                    {"question_id": "q4", "score": 30, "maximum_score": 40, "feedback": "边界遗漏：x == 60 时未覆盖"},
                ],
                overall_feedback="布尔短路概念需复习，代码注意边界条件 >= 60",
                draft_revision=3,
            )
            _run_coro(self.business.project_grade(self.db, self.teacher_actor, sub1, g1))

            st_v1 = _run_coro(self.business.learning_state(self.db, self.teacher_actor, 7, 101))
            self.assertEqual(st_v1["version"], 1)
            self.assertEqual(st_v1["method_kind"], "research_prototype")
            dims_v1 = st_v1["profile_dimensions"]
            # 三大错误类别均被精准识别且不混淆
            cats_v1 = dims_v1["error_patterns"]["by_category"]
            self.assertGreaterEqual(cats_v1["knowledge_misunderstanding"], 1)
            self.assertGreaterEqual(cats_v1["careless_mistake"], 1)
            self.assertGreaterEqual(cats_v1["format_or_syntax"], 1)
            # 情绪与动机默认 unknown，绝不从分数推断
            self.assertEqual(dims_v1["affect_and_motivation"]["status"], "unknown")
            # 每项 exposed_issue 都可追溯到 evidence_id 和 item_id
            self.assertTrue(len(st_v1["exposed_issues"]) >= 2)
            for iss in st_v1["exposed_issues"]:
                self.assertIn("evidence_id", iss)
                self.assertIn("error_category", iss)
                self.assertIn("item_id", iss)

            # 第 2 轮：学生修复边界与布尔短路概念，全对 100 分
            sub2, g2 = self._add_submission_and_grade(
                student_id=101,
                rv_id=self.rv2,
                binding_id=self.binding2,
                answers={
                    "q1": "A",
                    "q2": True,
                    "q3": "条件按从上到下依次匹配，先写严格高阈值避免被宽泛条件拦截。",
                    "q4": 'if (x >= 60) System.out.println("Pass"); else System.out.println("Fail");',
                },
                score=100,
                max_score=100,
                item_scores=[
                    {"question_id": "q1", "score": 20, "maximum_score": 20, "feedback": "正确"},
                    {"question_id": "q2", "score": 20, "maximum_score": 20, "feedback": "已掌握短路求值"},
                    {"question_id": "q3", "score": 20, "maximum_score": 20, "feedback": "回答完整清晰"},
                    {"question_id": "q4", "score": 40, "maximum_score": 40, "feedback": "边界与分支完全正确"},
                ],
                overall_feedback="两轮对比进步显著",
                draft_revision=2,
            )
            _run_coro(self.business.project_grade(self.db, self.teacher_actor, sub2, g2))

            st_v2 = _run_coro(self.business.learning_state(self.db, self.teacher_actor, 7, 101))
            self.assertEqual(st_v2["version"], 2)
            dims_v2 = st_v2["profile_dimensions"]
            self.assertEqual(dims_v2["long_term_performance"]["overall_trend"], "improving")
            self.assertTrue(bool(dims_v2["long_term_performance"]["version_diff_summary"]))

            # 教师改分：将第 1 轮评阅改为满分（模拟误判复核通过）
            _, g1_rev2 = self._add_submission_and_grade(
                student_id=101,
                rv_id=self.rv1,
                binding_id=self.binding1,
                answers=sub1["answer_snapshot"]["answers"],
                score=100,
                max_score=100,
                item_scores=[
                    {"question_id": "q1", "score": 20, "maximum_score": 20, "feedback": "正确"},
                    {"question_id": "q2", "score": 20, "maximum_score": 20, "feedback": "复核后确认正确"},
                    {"question_id": "q3", "score": 20, "maximum_score": 20, "feedback": "复核后确认完整"},
                    {"question_id": "q4", "score": 40, "maximum_score": 40, "feedback": "复核后确认无误"},
                ],
                overall_feedback="教师复核改分为满分",
                revision=2,
                supersedes_id=g1["id"],
                submission_id=sub1["id"],
            )
            _run_coro(self.business.project_grade(self.db, self.teacher_actor, sub1, g1_rev2))

            st_v3 = _run_coro(self.business.learning_state(self.db, self.teacher_actor, 7, 101))
            self.assertEqual(st_v3["version"], 3)
            self.assertEqual(st_v3["trigger_type"], "grade_corrected")
            self.assertEqual(st_v3["exposed_issues"], [])
            self.assertEqual(st_v3["profile_dimensions"]["knowledge_mastery"]["mastery_tier"], "stable_basic")

            # 学生主动提交情绪与学习动机反馈
            sr_payload = {
                "emotion_state": "confident",
                "learning_goal": "fix_errors",
                "self_perceived_difficulty": "moderate",
                "note_text": "修改完边界后对 if-else 更有信心了",
            }
            sr_res = _run_coro(
                self.business.record_self_report(
                    self.db,
                    self.student_actor,
                    7,
                    sr_payload,
                    event_key="sr-evt-1",
                )
            )
            self.assertTrue(sr_res["evidence_id"])

            st_v4_teacher = _run_coro(self.business.learning_state(self.db, self.teacher_actor, 7, 101))
            self.assertEqual(st_v4_teacher["version"], 4)
            self.assertEqual(st_v4_teacher["trigger_type"], "rebuild")
            row = self.db.profile_versions[-1]
            frozen = ri.load_frozen_json(self.input_store, row["research_fields"]["recommendation_input"]["profile_sha256"])
            self.assertEqual(frozen["profile_version_id"], row["id"])
            self.assertEqual(frozen["version"], row["version"])
            self.assertNotIn("affect_and_motivation", frozen["profile_dimensions"])
            self.assertNotIn(sr_payload["note_text"], json.dumps(frozen, ensure_ascii=False))
            aff = st_v4_teacher["profile_dimensions"]["affect_and_motivation"]
            self.assertEqual(aff["status"], "observed")
            self.assertEqual(aff["latest_self_report"]["emotion_state"], "confident")
            self.assertEqual(aff["latest_self_report"]["evidence_id"], sr_res["evidence_id"])
            self.assertTrue(any(e["id"] == sr_res["evidence_id"] and e["source_type"] == "observation" for e in st_v4_teacher["evidence"]))

            restricted, _ = _load_business_module(lambda: False)
            limited = _run_coro(restricted.learning_state(self.db, self.teacher_actor, 7, 101))
            self.assertEqual(limited["self_reports"], [])
            self.assertEqual(limited["profile_dimensions"], {})
            self.assertNotIn(sr_res["evidence_id"], json.dumps(limited))
            self.assertNotIn(sr_payload["note_text"], json.dumps(limited, ensure_ascii=False))

            # 学生端视角严格脱敏：有 overview，但无内部 evidence / evidence_id
            st_v4_student = _run_coro(self.business.learning_state(self.db, self.student_actor, 7, 101))
            self.assertEqual(st_v4_student["evidence"], [])
            self.assertEqual(st_v4_student["exposed_issues"], [])
            self.assertEqual(st_v4_student["profile_dimensions"], {})
            self.assertTrue(bool(st_v4_student["student_profile_overview"]))
            self.assertIn("充满信心", st_v4_student["student_profile_overview"]["affect_and_motivation"]["summary_text"])

            # OpenAPI Schema 校验
            try:
                from jsonschema import Draft202012Validator
            except ImportError:
                return
            schema_doc = json.loads(
                (API_SRC_DIR / "education" / "business_schema.json").read_text(encoding="utf-8")
            )
            schemas = schema_doc["components"]["schemas"]
            ls_schema = {"$defs": schemas, **schemas["LearningStateView"]}
            # 替换 #/components/schemas/ 为 #/$defs/
            ls_schema_resolved = json.loads(
                json.dumps(ls_schema).replace("#/components/schemas/", "#/$defs/")
            )
            validator = Draft202012Validator(ls_schema_resolved)
            self.assertEqual(list(validator.iter_errors(st_v4_teacher)), [])
            self.assertEqual(list(validator.iter_errors(st_v4_student)), [])
            sr_schema = {"$defs": schemas, **schemas["SelfReportCreate"]}
            sr_schema_resolved = json.loads(
                json.dumps(sr_schema).replace("#/components/schemas/", "#/$defs/")
            )
            self.assertEqual(list(Draft202012Validator(sr_schema_resolved).iter_errors(sr_payload)), [])

    def test_three_virtual_students_differentiation_and_recommendation_handoff(self):
        """验证学生 A/B/C 三类画像差异化及下游 recommendation_input 无缝加载。"""
        env = {
            "EA_PROFILING_FIXTURE_COURSE_ID": "7",
            "EA_PROFILING_STORAGE_DIR": str(self.storage_root),
            "EA_RECOMMENDATION_INPUT_STORE": str(self.input_store),
        }
        with patch.dict(os.environ, env, clear=False):
            # 学生 A（102）：概念理解薄弱 -> weak_foundation
            sub_a, g_a = self._add_submission_and_grade(
                student_id=102,
                rv_id=self.rv1,
                binding_id=self.binding1,
                answers={"q1": "B", "q2": False, "q3": "不知道顺序", "q4": "if (x < 60) System.out.println(\"Pass\");"},
                score=10,
                max_score=100,
                item_scores=[
                    {"question_id": "q1", "score": 0, "maximum_score": 20, "feedback": "概念混淆，把 && 与 || 搞反"},
                    {"question_id": "q2", "score": 0, "maximum_score": 20, "feedback": "短路概念理解错误"},
                    {"question_id": "q3", "score": 5, "maximum_score": 20, "feedback": "核心要点缺失"},
                    {"question_id": "q4", "score": 5, "maximum_score": 40, "feedback": "分支条件写反，核心逻辑错误"},
                ],
                overall_feedback="基础概念薄弱，需要重点补齐",
            )
            _run_coro(self.business.project_grade(self.db, self.teacher_actor, sub_a, g_a))

            # 学生 B（103）：概念已懂但代码漏边界 -> needs_consolidation
            sub_b, g_b = self._add_submission_and_grade(
                student_id=103,
                rv_id=self.rv1,
                binding_id=self.binding1,
                answers={"q1": "A", "q2": True, "q3": "先写严格高阈值", "q4": "if (x > 60) System.out.println(\"Pass\");"},
                score=85,
                max_score=100,
                item_scores=[
                    {"question_id": "q1", "score": 20, "maximum_score": 20, "feedback": "正确"},
                    {"question_id": "q2", "score": 20, "maximum_score": 20, "feedback": "正确"},
                    {"question_id": "q3", "score": 20, "maximum_score": 20, "feedback": "正确"},
                    {"question_id": "q4", "score": 25, "maximum_score": 40, "feedback": "边界遗漏 x == 60"},
                ],
                overall_feedback="基础掌握不错，注意临界边界",
            )
            _run_coro(self.business.project_grade(self.db, self.teacher_actor, sub_b, g_b))

            # 学生 C（104）：全对稳定 -> stable_basic
            sub_c, g_c = self._add_submission_and_grade(
                student_id=104,
                rv_id=self.rv1,
                binding_id=self.binding1,
                answers={"q1": "A", "q2": True, "q3": "先写严格高阈值避免拦截", "q4": "if (x >= 60) System.out.println(\"Pass\");"},
                score=100,
                max_score=100,
                item_scores=[
                    {"question_id": "q1", "score": 20, "maximum_score": 20, "feedback": "正确"},
                    {"question_id": "q2", "score": 20, "maximum_score": 20, "feedback": "正确"},
                    {"question_id": "q3", "score": 20, "maximum_score": 20, "feedback": "正确"},
                    {"question_id": "q4", "score": 40, "maximum_score": 40, "feedback": "完全正确"},
                ],
                overall_feedback="表现优秀稳定",
            )
            _run_coro(self.business.project_grade(self.db, self.teacher_actor, sub_c, g_c))

            st_a = _run_coro(self.business.learning_state(self.db, self.teacher_actor, 7, 102))
            st_b = _run_coro(self.business.learning_state(self.db, self.teacher_actor, 7, 103))
            st_c = _run_coro(self.business.learning_state(self.db, self.teacher_actor, 7, 104))

            self.assertEqual(st_a["profile_dimensions"]["knowledge_mastery"]["mastery_tier"], "weak_foundation")
            self.assertEqual(st_b["profile_dimensions"]["knowledge_mastery"]["mastery_tier"], "needs_consolidation")
            self.assertTrue(all(item["grade_revision_id"] == g_b["id"] for item in st_b["observations"]))
            self.assertEqual(st_c["profile_dimensions"]["long_term_performance"]["overall_trend"], "first_round")
            self.assertEqual(st_c["profile_dimensions"]["knowledge_mastery"]["mastery_tier"], "stable_basic")

            # 验证学生 B 的落盘交接快照可直接被 recommendation_input 读取
            pv_b = [p for p in self.db.profile_versions if p["student_id"] == 103][-1]
            rf_b = pv_b["research_fields"]
            rec_in = rf_b["recommendation_input"]
            profile_payload = ri.load_frozen_json(self.input_store, rec_in["profile_sha256"])
            catalog_payload = ri.load_frozen_json(self.input_store, rec_in["catalog_sha256"])
            frozen = ri.prepare_versioned_context(
                catalog_payload,
                profile_payload,
                pv_b,
                org_id=1,
                course_id=7,
                student_id=103,
                expected_profile_id=pv_b["id"],
                expected_version=pv_b["version"],
                allowed_concept_ids=["java.condition", "java.boolean_logic"],
            )
            self.assertEqual(frozen["profile_ref"]["profile_version_id"], pv_b["id"])
            self.assertIn("java.condition", frozen["context"]["concept_context"])


if __name__ == "__main__":
    unittest.main()
