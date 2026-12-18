"""离线模拟三名学生，不写入正式画像。"""
from copy import deepcopy
import unittest

from recommendation.context import GRADE_PROFILE_KIND, prepare_context
from recommendation.practice_strategy import build_practice_needs


def sample(student, statuses):
    concepts = {"branch": "条件分支", "loop": "循环"}
    profile = dict(student_id=student, status="completed", concepts=concepts,
                   evidence=[], observations=[], summaries={})
    ids = []
    for index, status in enumerate(statuses):
        eid = f"e{index}"
        ids.append(eid)
        profile["evidence"].append(dict(
            student_id=student, record_id=eid, problem_id=f"q{index}", split="train",
            question="条件判断", program="SAMPLE", source=dict(file="example", index=index)))
        profile["observations"].append(dict(
            student_id=student, concept_id="branch", evidence_id=eid,
            kind="model_inference", status=status, description="模拟观察"))
    context = prepare_context(dict(version="v1", concepts=concepts), student_id=student,
                              allowed_concept_ids=list(concepts), profile=profile)
    ref = dict(student_id=student, profile_version_id="v3")
    decision = dict(decision="recommend", selected_candidate_id=None, concept_ids=["branch"],
                    evidence_ids=ids, reason="练习条件分支", relation_ids=[], uncertainties=[])
    return dict(profile_ref=ref, context=context), decision


def boundary(**changes):
    return dict(student_id="B", profile_version_id="v3", concept_id="branch",
                evidence_id="e0", error_type="boundary_condition") | changes


class PracticeStrategyTests(unittest.TestCase):
    def test_a_foundation(self):
        need = build_practice_needs(*sample("A", ["Bad"]))["needs"][0]
        self.assertEqual(need["preferred_types"], ["boolean", "single_choice"])
        self.assertEqual(need["preferred_difficulty"], "foundation")
        self.assertEqual(need["recent_errors"], [])

    def test_b_targeted_and_immutable(self):
        prepared, decision = sample("B", ["Bad", "Bad"])
        rows = [boundary(), boundary()]
        before = deepcopy((prepared, decision, rows))
        result = build_practice_needs(prepared, decision, recent_errors=rows)
        self.assertEqual(result["profile_version_id"], "v3")
        need = result["needs"][0]
        self.assertEqual(need["preferred_types"], ["code_text"])
        self.assertEqual(need["preferred_difficulty"], "standard")
        self.assertEqual(need["recent_errors"], [
            {"evidence_id": "e0", "error_type": "boundary_condition"}])
        self.assertEqual((prepared, decision, rows), before)

    def test_c_extension(self):
        need = build_practice_needs(*sample("C", ["Good", "Good"]))["needs"][0]
        self.assertEqual(need["preferred_difficulty"], "challenge")
        self.assertEqual(need["evidence_ids"], ["e0", "e1"])

    def test_ambiguous_or_single_success(self):
        for statuses in (["Unknown"], ["Good"], ["Bad", "Good"]):
            need = build_practice_needs(*sample("A", statuses))["needs"][0]
            self.assertEqual(need["strategy"], "diagnostic")
            self.assertIsNone(need["preferred_difficulty"])

    def test_grade_only(self):
        prepared, decision = sample("A", ["Bad"])
        concepts = {"branch": "条件分支"}
        grade = dict(student_id="A", record_id="e0", concept_id="branch", score=0,
                     maximum_score=10, grade_revision_id="g1", problem_id="q", judgment_source="teacher")
        prepared["context"] = prepare_context(
            dict(version="v1", concepts=concepts), student_id="A", allowed_concept_ids=["branch"],
            profile=dict(student_id="A", concepts=concepts, profile_kind=GRADE_PROFILE_KIND,
                         evidence=[grade]))
        need = build_practice_needs(prepared, decision)["needs"][0]
        self.assertEqual(need["strategy"], "diagnostic")
        self.assertEqual(need["recent_errors"], [])

    def test_reject_unbound_error(self):
        for row in (boundary(student_id="A"), boundary(profile_version_id="v2"),
                    boundary(concept_id="loop"), boundary(evidence_id="missing"),
                    boundary(evidence_id="e1"), boundary(error_type="")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                build_practice_needs(*sample("B", ["Bad", "Good"]), recent_errors=[row])

    def test_only_cited_evidence(self):
        prepared, decision = sample("B", ["Bad", "Bad"])
        decision["evidence_ids"] = ["e1"]
        need = build_practice_needs(prepared, decision, recent_errors=[boundary()])["needs"][0]
        self.assertEqual(need["evidence_ids"], ["e1"])
        self.assertEqual(need["recent_errors"], [])

    def test_missing_observation_isolated_by_concept(self):
        prepared, decision = sample("A", ["Bad"])
        decision.update(concept_ids=["branch", "loop"], uncertainties=["循环缺少观察"])
        needs = build_practice_needs(prepared, decision)["needs"]
        self.assertEqual(needs[1]["strategy"], "insufficient_evidence")
        self.assertEqual(needs[1]["evidence_ids"], [])

    def test_abstention(self):
        prepared, decision = sample("A", ["Bad"])
        decision.update(decision="insufficient_evidence", concept_ids=[], evidence_ids=[])
        self.assertEqual(build_practice_needs(prepared, decision)["needs"], [])

    def test_invalid_reference_or_decision(self):
        for changes in (dict(student_id="B"), dict(profile_version_id="")):
            prepared, decision = sample("A", ["Bad"])
            prepared["profile_ref"].update(changes)
            with self.assertRaises(ValueError):
                build_practice_needs(prepared, decision)
        prepared, decision = sample("A", ["Bad"])
        decision["evidence_ids"] = ["missing"]
        with self.assertRaises(ValueError):
            build_practice_needs(prepared, decision)


if __name__ == "__main__":
    unittest.main()
