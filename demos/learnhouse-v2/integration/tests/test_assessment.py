import unittest
import sys
from pathlib import Path
from copy import deepcopy

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root.parents[2])]
from generation.assessment import slots, project, item_plan, single_plan, is_duplicate, rubric
from generation_candidate import assemble_assessment, CandidateVersion, CandidateError
from generation.workflow import DIMENSIONS
from generation.workflow import validate_question, model_input


class AssessmentTests(unittest.TestCase):
    def test_luna_replay(self):
        from saved_assessment import load_group, build_saved
        text = (root.parent / "deliverables/03-demo/java-conditionals-teaching-text.md").read_text(encoding="utf8")
        for kind, total in (("exercise", 20), ("exam", 100)):
            plan = load_group(kind)["assessment"]
            args = (plan, {"java.condition":"id"}, text, "src", "hash")
            content, keys = build_saved(*args)
            self.assertEqual(sum(q["maximum_score"] for q in content["questions"]), total)
            self.assertEqual(len(content["questions"]), len(keys["answers"]))
            self.assertNotIn("rationale", str(content))
            with self.assertRaises(ValueError):
                build_saved(plan, args[1], text+"其他内容", "src", "hash")
            with self.assertRaises(ValueError):
                build_saved(dict(plan, sections=[]), *args[1:])

    def test_itemwise_luna_replay(self):
        from saved_assessment import load_group, build_saved
        text = (root.parent / "deliverables/03-demo/java-conditionals-teaching-text.md").read_text(encoding="utf8")
        version = "luna-20261217"
        for kind, count, total in (("exercise",4,20), ("exam",10,100)):
            group = load_group(kind, version)
            plan = group["assessment"]
            args = (plan, {"java.condition":"id"}, text, "src", "hash", version)
            content, keys = build_saved(*args)
            self.assertEqual(len(content["questions"]), count)
            self.assertEqual(len(keys["answers"]), count)
            self.assertEqual(sum(q["maximum_score"] for q in content["questions"]), total)
            self.assertEqual([q["difficulty"] for q in content["questions"]],
                             [slot["difficulty"] for slot in item_plan(plan)])
            self.assertNotIn("rationale", str(content))
            self.assertTrue(all(2 <= row["requests"] <= 4 for row in group["items"]))
            for row, question, answer in zip(group["items"],content["questions"],keys["answers"],strict=True):
                item = row.get("editorial",row)["question"]["items"][0]
                self.assertEqual(item["prompt"], question["prompt"])
                self.assertEqual(item["answer"], answer["value"])
                start,end = row["source_span"]
                self.assertEqual(question["source_locator"], f"正文第 {start}–{end} 字符 · {text[start-1:end]}")
                if "editorial" in row:
                    self.assertIn("未经模型复审", keys["grading_notes"])
            with self.assertRaises(ValueError):
                build_saved(*args[:2], text + "修改", *args[3:])

    def setUp(self):
        self.plan = dict(kind="exam", difficulty="standard", sections=[
            dict(type=t, count=1, points=p) for t,p in zip(
                ("single_choice","boolean","short_answer","code_text"), (10,10,30,50))])
        self.items = [dict(type=t, prompt="问题"+str(i), answer=v, rationale="说明",
                           quote="布尔表达式", concept="java.boolean")
                      for i,(t,v) in enumerate(zip([s["type"] for s in self.plan["sections"]],
                                                  ["B",False,"简答","Java"]))]
        self.items[0]["choices"] = [dict(key=k,label=k) for k in "AB"]
        self.req = dict(assessment=self.plan, target_concept_ids=["java.boolean"],
                        requirements=["教材版本\n布尔表达式"],course_id="1",resource_kind="exercise")
        self.q = dict(outcome="question", items=self.items)

    def test_mixed_plan_and_validation(self):
        plan = dict(self.plan, total_points=100, duration_minutes=90,
                    distribution=dict(foundation=30, standard=40, challenge=30))
        levels = [i["difficulty"] for i in item_plan(plan)]
        self.assertEqual(levels, ["foundation", "standard", "standard", "challenge"])
        for change in (dict(duration_minutes=0), dict(duration_minutes=True), dict(total_points=99),
                       dict(distribution=dict(foundation=20, standard=40, challenge=30)),
                       dict(distribution=dict(foundation=True, standard=49, challenge=50))):
            with self.assertRaises(ValueError):
                slots(dict(plan, **change))
        self.assertTrue(slots(dict(plan, kind="exercise", duration_minutes=0)))
        import re
        for points in range(1, 101):
            for kind in ("short_answer", "code_text"):
                self.assertEqual(sum(map(int, re.findall(r"(\d+) 分", rubric(kind, points)))), points)

    def test_assemble_separately_reviewed_questions(self):
        plan = dict(self.plan, total_points=100, duration_minutes=90,
                    distribution=dict(foundation=25, standard=50, challenge=25))
        targets = {"java.boolean": "id"}
        versions = []
        for index, item in enumerate(self.items):
            sub = single_plan(plan, index)
            content, restricted = project(sub, [item], targets, "布尔表达式", "src", "hash")
            review = dict(question_sha256=str(index), checks=[
                dict(dimension=d, status="pass", reason="已检查", location="题干") for d in DIMENSIONS])
            versions.append(CandidateVersion(content, restricted, str(index), review))
        final, = assemble_assessment(plan, versions, targets).versions
        self.assertEqual([q["item_id"] for q in final.content["questions"]], ["q1", "q2", "q3", "q4"])
        self.assertEqual(final.content["questions"][-1]["difficulty"], "challenge")
        self.assertEqual(final.restricted["answers"][-1]["item_id"], "q4")
        self.assertEqual(len(final.review["item_reviews"]), 4)
        self.assertNotIn("rationale", str(final.content))
        with self.assertRaises(CandidateError):
            assemble_assessment(plan, versions[:-1], targets)
        versions[-1].content["questions"][0]["prompt"] = "问 题0"
        with self.assertRaisesRegex(CandidateError, "DUPLICATE"):
            assemble_assessment(plan, versions, targets)

    def test_reject_prior_prompt(self):
        self.assertTrue(is_duplicate("判断输入值是否大于 5", ["判断输入值是否大于 8"]))
        with self.assertRaisesRegex(ValueError, "重复"):
            validate_question(dict(self.req, prior_prompts=["问  题2"]), self.q)

    def test_projection(self):
        validate_question(self.req, self.q)
        content, restricted = project(self.plan, self.items, {"java.boolean":"id"}, "布尔表达式", "src", "hash")
        self.assertEqual(sum(x["maximum_score"] for x in content["questions"]),100)
        self.assertTrue(all(x["source_locator"] and x["knowledge_point_ids"]==["id"] for x in content["questions"]))
        self.assertFalse(restricted["answers"][1]["value"])
        self.assertNotIn("rationale",str(content))
        system = model_input(self.req)[0]["content"]
        self.assertIn("第1题 single_choice", system)
        self.assertIn('"choices":', system)
        self.assertIn("第4题 code_text", system)
        self.assertNotIn("第1题 single_choice", model_input(self.req, q=self.q)[0]["content"])

    def test_quote_resolves_only_final_chinese_punctuation(self):
        material = "两个条件都为真时结果为真；下一句。"
        for item in self.items:
            item["quote"] = "两个条件都为真时结果为真。"
        content, _ = project(self.plan, self.items, {"java.boolean":"id"}, material, "src", "hash")
        self.assertTrue(content["questions"][0]["source_locator"].endswith("为真；"))
        self.assertTrue(self.items[0]["quote"].endswith("。"))
        for quote in ("两个条件都为假时结果为真。", "。", "两个条件都为真时结果。"):
            self.items[0]["quote"] = quote
            with self.assertRaises(ValueError):
                project(self.plan, self.items, {"java.boolean":"id"}, material, "src", "hash")

    def test_reject_mismatch(self):
        for change in (dict(answer="C"),dict(quote="其他章节"),dict(concept="java.condition"),
                       dict(choices=[]),dict(type="boolean"),dict(prompt="问题1")):
            q=deepcopy(self.q)
            q["items"][0].update(change)
            with self.assertRaises(ValueError):
                validate_question(self.req,q)
        for count in (True,0,21,1.5):
            self.plan["sections"][0]["count"]=count
            with self.assertRaises(ValueError):
                slots(self.plan)
