import sys
import unittest
from pathlib import Path

DEMO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(DEMO / "integration"), str(DEMO.parents[1])]
from generation.assessment import validate_items
from assessment_templates import build_templates

TEXT = (DEMO / "deliverables/03-demo/java-conditionals-teaching-text.md").read_text(encoding="utf-8")
TARGETS = {"java.condition": "condition-id", "java.boolean": "boolean-id"}
TYPES = ("single_choice", "boolean", "short_answer", "code_text")


def plan(types=TYPES, count=1, difficulty="foundation"):
    return {"kind": "exercise", "difficulty": difficulty, "sections": [
        {"type": kind, "count": count, "points": 5} for kind in types
    ]}


class AssessmentTemplatesTests(unittest.TestCase):
    def test_sections_sources_and_reproducibility(self):
        config = plan(count=5)
        config["kind"] = "exam"
        items = build_templates(config, TARGETS, TEXT)
        self.assertEqual(items, build_templates(config, dict(reversed(list(TARGETS.items()))), TEXT))
        self.assertEqual([q["type"] for q in items], [t for t in TYPES for _ in range(5)])
        self.assertEqual([q["concept"] for q in items], sorted(TARGETS) * 10)
        for item in items:
            self.assertIn(item["quote"], TEXT)
            self.assertTrue(0 < len(item["quote"]) <= 160)
            self.assertEqual("分支" in item["quote"], item["concept"] == "java.condition")

    def test_maximum_size_each_type_and_level(self):
        for level in ("foundation", "standard", "challenge"):
            for kind in TYPES:
                for targets in (TARGETS, {"java.boolean": "b"}, {"java.condition": "c"}):
                    with self.subTest(level=level, kind=kind, targets=targets):
                        items = build_templates(plan([kind], 20, level), targets, TEXT)
                        validate_items(plan([kind], 20, level), items, targets, TEXT)
                        self.assertEqual(len({q["prompt"] for q in items}), 20)
                        if kind == "boolean":
                            self.assertEqual({q["answer"] for q in items}, {True, False})
                        for q in items:
                            self.assertTrue(q["rationale"])
                            self.assertEqual("choices" in q, kind == "single_choice")
                            if kind == "single_choice":
                                choices = {c["key"]: c["label"] for c in q["choices"]}
                                self.assertEqual(set(choices), set("ABCD"))
                                self.assertEqual(len(set(choices.values())), 4)
                                self.assertTrue(q["rationale"].endswith(choices[q["answer"]] + "。"))
                            elif kind == "boolean":
                                self.assertIs(type(q["answer"]), bool)
                            elif kind == "code_text":
                                self.assertIn("return ", q["answer"])
                            else:
                                self.assertTrue(q["answer"].strip())

    def test_boundaries_and_branch_order(self):
        config = plan(["single_choice", "boolean", "short_answer", "code_text"])
        items = build_templates(config, TARGETS, TEXT)
        self.assertIn("true、false", items[0]["rationale"])
        self.assertIs(items[1]["answer"], False)
        self.assertIn("0、1", items[1]["rationale"])
        self.assertIn("false、true", items[2]["answer"])
        self.assertIn("if (x == -y)", items[3]["answer"])
        for level, pair in (("foundation", "0、1"), ("standard", "2、1"), ("challenge", "0、-1")):
            questions = build_templates(plan(["short_answer"], 2, level), TARGETS, TEXT)
            self.assertIn(pair, questions[1]["answer"])

    def test_reject_unsupported_or_unsubstantiated_requests(self):
        for config, targets, text in (
            (plan(), {}, TEXT), (plan(), {"java.loop": "id"}, TEXT),
            (plan(), TARGETS, "Java 条件与逻辑"), (plan(), TARGETS, ""),
            (plan(["essay"]), TARGETS, TEXT), (plan(count=6), TARGETS, TEXT),
            (plan(difficulty="other"), TARGETS, TEXT), (plan([]), TARGETS, TEXT),
        ):
            with self.assertRaisesRegex(ValueError, "[一-龥]"):
                build_templates(config, targets, text)


if __name__ == "__main__":
    unittest.main()
