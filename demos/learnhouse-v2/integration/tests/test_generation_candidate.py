import json
import io
from contextlib import redirect_stdout
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

INTEGRATION = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(INTEGRATION), str(INTEGRATION.parents[2])]

from generation_candidate import CandidateError, _FixtureResponses, run_fixture_candidate, build_real_snapshot, run_real_candidate


class GenerationCandidateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = Path(directory.name)
        network = patch.object(socket.socket, "connect", side_effect=AssertionError("network is forbidden"))
        network.start()
        self.addCleanup(network.stop)

    def run_candidate(self, active=lambda: True, targets=None):
        return run_fixture_candidate(
            self.storage, active, actor_id="teacher", course_id="course",
            student_id="fixture-student", job_id="job-one",
            targets={"java.condition": "v2-knowledge-point"} if targets is None else targets,
            requirement="练习条件判断", source_id="source-v1", source_hash="source-sha",
        )

    def test_fixture_runs_generation_review_and_revision_without_public_answers(self):
        candidate = self.run_candidate()
        self.assertEqual(len(candidate.versions), 2)
        self.assertEqual(candidate.versions[0].review["checks"][0]["status"], "fail")
        final = candidate.versions[-1]
        self.assertEqual(final.content["questions"][0]["type"], "code_text")
        self.assertEqual(final.content["knowledge_point_ids"], ["v2-knowledge-point"])
        self.assertEqual(len(final.review["checks"]), 6)
        self.assertNotIn("public class Main", json.dumps(final.content))
        self.assertIn("public class Main", final.restricted["answers"][0]["value"])
        self.assertEqual(candidate.provenance, "simulated")
        self.assertEqual(self.run_candidate(), candidate)

    def test_replayed_candidate_requires_current_authorization(self):
        self.run_candidate()
        with self.assertRaisesRegex(CandidateError, "CONTEXT_REVOKED"):
            self.run_candidate(active=lambda: False)

    def test_artifact_modified_after_adapter_acceptance_is_rejected(self):
        self.run_candidate()
        path = self.storage / "job-one" / "output" / "generation.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(CandidateError, "ARTIFACT_MISMATCH"):
            self.run_candidate()

    def test_revocation_while_running_discards_the_candidate(self):
        states = iter((True, True, False))
        with self.assertRaisesRegex(CandidateError, "CONTEXT_REVOKED"):
            self.run_candidate(active=lambda: next(states, False))

    def test_fixture_does_not_claim_unsupported_target(self):
        with self.assertRaisesRegex(CandidateError, "FIXTURE_TARGET_UNSUPPORTED"):
            self.run_candidate(targets={"java.array": "array-id"})

    def test_course_and_student_inputs_are_distinct_contracts(self):
        from jsonschema import Draft202012Validator
        demo = Path(__file__).resolve().parents[2]
        payload = dict(mode="course_generator", run_mode="execute", resource_kind="lesson", difficulty="foundation",
                       source_version_id="source", policy_version_id="policy", knowledge_point_ids=["kp"],
                       requirement="讲解边界", budget_limit=1, max_attempts=1, max_calls=4, confirm_paid=True)
        for path in (demo/"deliverables/02-design/openapi.json",
                     demo/"upstream/learnhouse/apps/api/src/education/business_schema.json"):
            schema = json.loads(path.read_text(encoding="utf-8"))
            validator = Draft202012Validator({**schema, "$ref":"#/components/schemas/GenerationRequest"})
            validator.validate(payload)
            self.assertFalse(validator.is_valid(dict(payload, target_student_id=7)))
            self.assertFalse(validator.is_valid(dict(payload, mode="research_generator")))
            self.assertFalse(validator.is_valid(dict(payload, profile={"student_id":7})))

    def test_real_snapshot_contains_teacher_requirement_and_material(self):
        snapshot = build_real_snapshot(
            student_id="student-1", targets={"java.condition": "course-point"},
            requirement="出一道阈值判断题", source_text="输入温度后判断是否结冰",
            source_id="source-v1", source_hash="source-sha", source_kind="real_student",
        )
        self.assertEqual(snapshot.target_concept_ids, ("java.condition",))
        self.assertIn("出一道阈值判断题", snapshot.requirements)
        self.assertTrue(any("输入温度后判断是否结冰" in item for item in snapshot.requirements))
        self.assertEqual(snapshot.source_kind, "real_student")

    def test_real_snapshot_rejects_unknown_concept(self):
        with self.assertRaisesRegex(CandidateError, "UNKNOWN_RESEARCH_CONCEPT"):
            build_real_snapshot(student_id="student-1", targets={"java.unknown": "id"},
                                requirement="练习", source_text="资料",
                                source_id="source", source_hash="hash", source_kind="real_student")

    def test_real_execution_projects_cli_results_and_reuses_the_same_job(self):
        self.check_execution()

    def test_course_lecture_with_no_student_uses_the_cli_and_review(self):
        self.check_execution("lesson")

    def test_course_exercise_with_no_student_uses_the_cli_and_review(self):
        self.check_execution("exercise")

    def test_course_assessment_with_revision(self):
        self.check_execution("exercise", dict(kind="exam", difficulty="foundation", sections=[
            dict(type="boolean", count=1, points=20), dict(type="code_text", count=1, points=80)]))

    def check_execution(self, course_kind=None, assessment=None):
        import generate_question
        from generation.workflow import DIMENSIONS

        targets = {"java.condition": "course-point"}
        snapshot = build_real_snapshot(student_id=None if course_kind else "student-1", targets=targets, requirement="练习结冰阈值",
                                       source_text="课程材料包含边界判断", source_id="source-v1",
                                       source_hash="source-sha", source_kind="course_material" if course_kind else "real_student",
                                       course_id="course" if course_kind else None, resource_kind=course_kind or "exercise",
                                       difficulty_label="基础" if course_kind else None, assessment=assessment,
                                       prior_prompts=("说明短路求值的作用",) if assessment else ())
        config = self.storage / "mock.env"
        config.write_text("ZZZ_API_KEY=FAKE\nZZZ_BASE_URL=https://offline.invalid\nZZZ_MODEL=offline-model\n"
                          "ZZZ_MAX_CALLS=1\nZZZ_GENERATION_MAX_CALLS=8\n")
        responses = _FixtureResponses(DIMENSIONS)
        requests = []
        prompts = []

        def fake_chat(url, key, payload, timeout, *, on_delta=None):
            messages = payload["messages"]
            job = json.loads(messages[-1]["content"])
            requests.append(job)
            prompts.append(messages[0]["content"])
            stage = "review_question" if job["candidate"] is not None else "generate_question"
            output = responses.complete_validated(stage, messages, lambda _: None)
            if assessment:
                self.assertEqual(job["request"]["prior_prompts"], ["说明短路求值的作用"])
                self.assertIn("prior_prompts", messages[0]["content"])
            if assessment and stage == "generate_question":
                self.assertEqual(job["request"]["assessment"], assessment)
                fields = dict(concept="java.condition", quote="边界判断", rationale="阈值处成立")
                output = dict(outcome="question", items=[
                    dict(type="boolean", prompt="0 <= 0 是否成立？", answer=True, **fields),
                    dict(type="code_text", prompt=output["statement"] + output["samples"][0]["output"], answer=output["reference_code"], **fields)])
            if assessment and len(requests) == 1:
                output["items"][0]["prompt"] = "说明短路求值的作用"
            if assessment and len(requests) == 2:
                for check in output["checks"]:
                    check["status"] = "pass"
            if assessment and len(requests) == 3:
                self.assertIn("duplicate", job["revision_feedback"])
            self.assertTrue(payload["stream"])
            serialized = json.dumps(output)
            if stage == "generate_question":
                self.assertIsNotNone(on_delta)
                on_delta(serialized[:30])
                preview_file = self.storage / "real-job" / "output" / "live-draft.json"
                preview = json.loads(preview_file.read_text(encoding="utf-8"))
                self.assertEqual(preview["phase"], "draft")
                self.assertEqual(preview["text"], serialized[:30])
                on_delta(serialized[30:])
            else:
                self.assertIsNone(on_delta)
            if assessment:
                self.assertEqual(payload["stream_options"], {"include_usage": True})
            return {"choices": [{"finish_reason": "stop", "message": {"content": serialized}}],
                    "usage": {"prompt_tokens": 70, "completion_tokens": 30}}

        def run_cli(argv, **options):
            self.assertEqual(argv[argv.index("--max-calls") + 1], "4")
            self.assertIn("--execute", argv)
            self.assertIn("--stream-preview", argv)
            with patch.object(sys, "argv", argv[2:]), patch.object(generate_question, "send_chat", fake_chat):
                with redirect_stdout(io.StringIO()):
                    generate_question.main()
            return subprocess.CompletedProcess(argv, 0)

        kwargs = dict(actor_id="teacher", course_id="course", job_id="real-job", snapshot=snapshot,
                      targets=targets, source_id="source-v1", source_hash="source-sha",
                      env_file=config, max_calls=4)
        if assessment:
            from generation.budget import GenerationBudget
            ledger = GenerationBudget.create(self.storage / "budget.sqlite3", 1,
                ("https://offline.invalid/chat/completions", {"offline-model": ["1","2"]}))
            kwargs["generation_budget"] = ledger.path
        with patch("research_adapter.subprocess.run", side_effect=run_cli) as cli:
            candidate = run_real_candidate(self.storage, lambda: True, **kwargs)
            self.assertEqual(run_real_candidate(self.storage, lambda: True, **kwargs), candidate)
        if assessment:
            # Draft + review + revision + review, without double-charging replay.
            self.assertEqual(str(ledger.state()[0]), "0.00052")
        self.assertEqual(cli.call_count, 1)
        self.assertEqual(len(requests), 4)
        report_path = self.storage / "real-job" / "output" / "generation.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if course_kind:
            self.assertNotIn("student_id", report)
            self.assertEqual(report["course_id"], "course")
            for job in requests:
                request = job["request"]
                self.assertEqual(request["resource_kind"], course_kind)
                self.assertFalse({"student_id", "profile", "evidence", "question_usage"} & request.keys())
                self.assertIn("教学难度：基础", request["requirements"])
            final = candidate.versions[-1]
            if assessment:
                self.assertEqual(final.content["assessment"], assessment)
                self.assertEqual([q["maximum_score"] for q in final.content["questions"]], [20,80])
                self.assertNotIn("public class Main", json.dumps(final.content))
            elif course_kind == "lesson":
                self.assertIn("样例解析", final.content["body_text"])
                self.assertEqual((final.content["questions"], final.restricted["answers"]), ([], []))
            else:
                self.assertEqual(final.content["questions"][0]["type"], "code_text")
                self.assertNotIn("public class Main", json.dumps(final.content))
        self.assertIn("skill_selection", report)
        selection = report["skill_selection"]
        self.assertEqual(selection["profile"], "numeric-checked-v1")
        self.assertTrue(selection["text"].strip())
        for index in (0, 2):
            self.assertIn(selection["text"], prompts[index])
        for index in (1, 3):
            self.assertNotIn(selection["text"], prompts[index])
            self.assertNotIn("skill_selection", requests[index])
        self.assertIn("练习结冰阈值", json.dumps(requests[0], ensure_ascii=False))
        self.assertIn("课程材料包含边界判断", json.dumps(requests[0], ensure_ascii=False))
        self.assertEqual(candidate.provenance, "real")
        self.assertEqual(len(candidate.versions), 2)
        self.assertTrue(candidate.versions[-1].restricted["grading_notes"].startswith("模型六维审核"))
