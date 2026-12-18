"""从模拟画像、正式 B 目标和同一题库验证练习路径。"""
from copy import deepcopy
import unittest

from recommendation.practice_sequence import build_practice_sequence, match_relations
from recommendation.practice_strategy import build_practice_needs
from recommendation.question_matching import match_questions
from test_practice_strategy import sample, boundary
from test_question_matching import question, resource


def bank():
    # 刻意打乱题序，另放入一道与目标错误无关的编程题。
    return resource(
        question("other", "格式化输出", type="code_text", difficulty="standard", error_tags=["format"]),
        question("code", "实现含端点的区间判断", type="code_text", difficulty="standard",
                 error_tags=["boundary_condition"]),
        question("choice", "选择正确的分支", type="single_choice"),
        question("advanced", "结合循环处理多段区间", type="code_text", difficulty="challenge",
                 knowledge_point_ids=["kp", "loop"]),
        question("check", "判断端点是否属于区间", error_tags=["boundary_condition"]))


def inputs(student="B", resources=None):
    states = ["Good", "Good"] if student == "C" else ["Bad"]
    plan = build_practice_needs(*sample(student, states),
                                recent_errors=[boundary()] if student == "B" else [])
    items = match_questions(plan["needs"][0], [bank()] if resources is None else resources,
                            set(), include_support=True)
    return plan, {"branch": items}


class SequenceTests(unittest.TestCase):
    def test_students_share_bank(self):
        for student, expected in [("A", ["check", "choice"]), ("B", ["check", "choice", "code"]),
                                  ("C", ["advanced"])]:
            with self.subTest(student=student):
                result = build_practice_sequence(*inputs(student))
                self.assertEqual([q["item_id"] for q in result["items"]], expected)
                self.assertEqual(result["state"], "ready")
                self.assertEqual(result["student_id"], student)
                self.assertEqual(result["profile_version_id"], "v3")

    def test_path_and_relations(self):
        result = build_practice_sequence(*inputs(), source_types={("branch", "e0"): "code_text"})
        check, choice, code = result["items"]
        self.assertEqual([q["rank"] for q in result["items"]], [1, 2, 3])
        self.assertEqual([q["primary"] for q in result["items"]], [False, False, True])
        self.assertEqual(check["match_relations"], dict(same_concept=True, same_error_type=True,
                                                        same_question_type=False))
        self.assertIsNone(choice["match_relations"]["same_error_type"])
        self.assertTrue(all(code["match_relations"].values()))
        self.assertEqual(code["matched_errors"], ["boundary_condition"])
        for item in result["items"]:
            self.assertEqual(item["evidence_ids"], ["e0"])
            self.assertNotIn("content_key", item)
            self.assertNotIn("prompt", item)

    def test_no_inferred_type(self):
        result = build_practice_sequence(*inputs())
        self.assertIsNone(result["items"][-1]["match_relations"]["same_question_type"])

    def test_no_false_error_match(self):
        plan, candidates = inputs()
        code = next(q for q in candidates["branch"] if q["item_id"] == "code")
        for tags, expected in [(["format"], False), ([], None)]:
            code["error_tags"] = tags
            relations, _, _ = match_relations(plan["needs"][0], code, {("branch", "e0"): "code_text"})
            self.assertIs(relations["same_error_type"], expected)
            self.assertTrue(relations["same_question_type"])
            result = build_practice_sequence(plan, candidates)
            self.assertEqual(result["state"], "no_content")
            self.assertEqual(result["items"], [])

    def test_missing_support_keeps_target(self):
        result = build_practice_sequence(*inputs(resources=[resource(bank()["questions"][1])]))
        self.assertEqual([q["item_id"] for q in result["items"]], ["code"])

    def test_repeated_good_without_composite_defers(self):
        r = resource(question("hard", "单一知识点难题", difficulty="challenge"))
        result = build_practice_sequence(*inputs("C", [r]))
        self.assertEqual((result["state"], result["items"]), ("deferred", []))

    def test_same_type_tiebreaker(self):
        plan, candidates = inputs("A")
        plan["needs"][0].update(strategy="diagnostic")
        result = build_practice_sequence(plan, candidates, source_types={("branch", "e0"): "boolean"})
        self.assertEqual(result["items"][0]["item_id"], "check")

    def test_unknown_and_abstention(self):
        plan, candidates = inputs()
        plan["decision"] = "insufficient_evidence"
        self.assertEqual(build_practice_sequence(plan, candidates)["items"], [])
        plan["decision"] = "recommend"
        plan["needs"][0]["evidence_ids"] = []
        self.assertEqual(build_practice_sequence(plan, candidates)["state"], "insufficient_evidence")

    def test_reject_unlinked_error(self):
        plan, candidates = inputs()
        plan["needs"][0]["recent_errors"][0]["evidence_id"] = "other"
        with self.assertRaises(ValueError):
            build_practice_sequence(plan, candidates)

    def test_out_of_scope(self):
        plan, candidates = inputs()
        for item in candidates["branch"]:
            item["concept_id"] = "loop"
        self.assertEqual(build_practice_sequence(plan, candidates)["items"], [])

    def test_cross_concept_deduplication(self):
        plan, candidates = inputs("C")
        plan["needs"].append(dict(plan["needs"][0], concept_id="loop"))
        candidates["loop"] = [dict(candidates["branch"][0], concept_id="loop", knowledge_point_id="loop")]
        result = build_practice_sequence(plan, candidates)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["outcomes"][1]["state"], "covered")

    def test_duplicate_does_not_hide_tagged_target(self):
        target = bank()["questions"][1]
        copy = dict(target, item_id="copy", error_tags=[])
        data = inputs(resources=[resource(copy, target)])
        self.assertEqual([i["item_id"] for i in build_practice_sequence(*data)["items"]], ["code"])

    def test_other_recent_error_cannot_replace_target(self):
        plan, candidates = inputs()
        plan["needs"][0]["recent_errors"].append(dict(evidence_id="e0", error_type="format"))
        for q in candidates["branch"]:
            q["error_tags"] = ["format"]
        self.assertEqual(build_practice_sequence(plan, candidates)["state"], "no_content")

    def test_partial_result(self):
        plan, candidates = inputs("A")
        plan["needs"].append(dict(plan["needs"][0], concept_id="loop", evidence_ids=["e1"]))
        result = build_practice_sequence(plan, candidates)
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["outcomes"][-1]["state"], "no_content")

    def test_no_mutation_and_repeatable(self):
        data = inputs()
        original = deepcopy(data)
        first = build_practice_sequence(*data)
        self.assertEqual(first, build_practice_sequence(*data))
        self.assertEqual(data, original)


if __name__ == "__main__":
    unittest.main()
