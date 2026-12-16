import unittest
import sys
from pathlib import Path
from copy import deepcopy

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root.parents[2])]
from generation.assessment import slots, project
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
