"""Exercise mixed assessments on a disposable, seeded local V2 HTTP instance.

Uses the real cookie login. Creates synthetic resources, assignments and submissions.
Run with --base-url http://127.0.0.1:8138 --output .runtime/mixed-report.json.
"""
import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from test_v2_demo import Acceptance, ROOT


def matches_location(text, locator):
    match = re.fullmatch(r"正文第 (\d+)–(\d+) 字符 · (.+)", locator, re.DOTALL)
    return bool(match and text[int(match[1]) - 1:int(match[2])] == match[3])


def check_student_view(qa, name, value):
    hidden = ("source_locator", "source_materials", "answer_key", "restricted_content", "rationale",
              "teacher_evidence", "candidate_evaluations")
    qa.check(name, all(f'"{key}"' not in json.dumps(value) for key in hidden))


def publish(qa, version):
    path = f'/resource-versions/{version["id"]}'
    policy = qa.course["policy_id"]

    def post(name, endpoint, body, **options):
        return qa.call(name, "teacher_a", "POST", path + endpoint, body, key=qa.key(),
                       etag=version["etag"], **options)

    check = post("check generated version", "/checks",
                 {"check_kind": "deterministic", "policy_version_id": policy})
    qa.check("structural check passes", check["verdict"] == "pass")
    publication = {"action": "publish", "usergroup_id": qa.course["class_id"],
                   "expected_event_no": 0, "previous_event_id": None, "validation_id": check["id"],
                   "review_id": None, "policy_version_id": policy, "reason": "混合题型离线验收"}
    post("unreviewed version blocked", "/publication-events", publication,
         expected=409, code="HUMAN_REVIEW_REQUIRED")
    review = post("synthetic teacher approval", "/checks",
                  {"check_kind": "human_review", "policy_version_id": policy,
                   "validation_id": check["id"], "verdict": "approve", "reason": "合成验收审核记录"})
    return post("publish reviewed version", "/publication-events",
                {**publication, "review_id": review["id"]})


def submit(qa, binding, expected, label):
    path = "/bindings/" + binding["id"]
    qa.call("other class cannot read binding", "student_b", "GET", path, expected=403)
    own = qa.get("student_a", path)
    check_student_view(qa, "binding hides answers and source excerpts", own)
    exam = label == "exam"
    qa.check("binding records timing and attempt rules",
             own["duration_minutes"] == (90 if exam else 0) and own["max_attempts"] == (1 if exam else 2)
             and own["answer_release"] == ("after_due" if exam else "after_submit"))
    if exam:
        qa.check("no exam preview before start", not own["question_content"]["questions"])
    attempt = qa.call("start attempt", "student_a", "POST", path + "/attempts",
                      {"recipient_id": own["recipient"]["id"]}, key=qa.key(), etag=own["etag"])
    check_student_view(qa, "attempt hides answers and source excerpts", attempt)
    questions = attempt["question_content"]["questions"]
    qa.check("started questions retain order and scores",
             [(q["type"], q["maximum_score"]) for q in questions] == expected)
    if exam:
        resumed = qa.call("resume timed exam", "student_a", "POST", path + "/attempts",
                          {"recipient_id": own["recipient"]["id"]}, key=qa.key(), etag=own["etag"])
        qa.check("resuming keeps the original deadline",
                 resumed["id"] == attempt["id"] and resumed["expires_at"] == attempt["expires_at"])
    path = "/attempts/" + attempt["id"]
    values = {"single_choice": "A", "boolean": False, "short_answer": "合成简答文本",
              "code_text": "// 合成验收文本，不执行程序"}
    answers = [{"item_id": q["item_id"], "value": values[q["type"]],
                **({"language": q["language"]} if q["type"] in ("code_text", "short_answer") else {})}
               for q in questions]
    first = qa.call("save first choice", "student_a", "PUT", path + "/draft",
                    {"expected_version": attempt["draft_revision"],
                     "draft": {"answers": [{**answers[0], "value": "B"}]}}, key=qa.key(), etag=attempt["etag"])
    saved = qa.call("revise first choice and save all types", "student_a", "PUT", path + "/draft",
                    {"expected_version": first["draft_revision"], "draft": {"answers": answers}},
                    key=qa.key(), etag=first["etag"])
    receipt = qa.call("submit saved answers", "student_a", "POST", path + "/submissions",
                      {"expected_version": saved["draft_revision"], "answer_hash": saved["draft_hash"]},
                      key=qa.key(), etag=saved["etag"])
    qa.objects[label + "_submission_id"] = receipt["submission_id"]
    path = "/submissions/" + receipt["submission_id"]
    qa.call("other teacher cannot read submission", "teacher_b", "GET", path, expected=403)
    result = qa.get("student_a", path)
    check_student_view(qa, "submission hides answer key and excerpts", result)
    qa.check("mixed submission awaits teacher grading", result["effective_grade"] is None
             and result["receipt"]["evaluation_state"] == "needs_teacher"
             and result["answer_snapshot"]["answers"] == answers)
    own = qa.get("student_a", "/bindings/" + binding["id"])
    qa.check("answer release before grading follows policy", ("answer_key" in own) == (not exam))
    if exam:
        qa.call("no second exam attempt", "student_a", "POST", "/bindings/" + binding["id"] + "/attempts",
                {"recipient_id": own["recipient"]["id"]}, key=qa.key(), etag=own["etag"], expected=409)
    teacher = qa.get("teacher_a", path)
    keys = {item["item_id"]: item["value"] for item in binding["answer_key"]["answers"]}
    scores = []
    for q, answer in zip(questions, answers):
        objective = q["type"] in ("boolean", "single_choice")
        points = q["maximum_score"]
        score = points if keys[q["item_id"]] == answer["value"] else (0 if objective else points - 1)
        notes = {"boolean": {"misconception": "条件取反"},
                 "short_answer": {"missing_points": "缺少推导"},
                 "code_text": {"logic_issue": "分支顺序", "boundary_issue": "等号"}}.get(q["type"], {})
        scores.append(dict(item_id=q["item_id"], score=score, feedback="合成验收分项反馈", **notes))
    total = sum(s["score"] for s in scores)
    evaluation = qa.call("teacher evaluates every item", "teacher_a", "POST", path + "/evaluations",
                         dict(source="teacher", score=total, maximum_score=binding["maximum_score"],
                              item_scores=scores, feedback="合成评分验收", reason="依据合成量规逐项打分",
                              based_on_ai_evaluation_id=None), key=qa.key(), etag=teacher["etag"])
    qa.call("apply mixed grade", "teacher_a", "POST", path + "/grade-revisions",
            dict(evaluation_id=evaluation["id"], expected_version=0, supersedes_id=None, reason="合成验收确认成绩"),
            key=qa.key(), etag=teacher["etag"])
    graded = qa.get("student_a", path)
    check_student_view(qa, "graded student view hides teacher evidence", graded)
    qa.check("teacher grade is effective", graded["effective_grade"]["score"] == total)
    if exam:
        check_student_view(qa, "grading cannot release exam answers early",
                           qa.get("student_a", "/bindings/" + binding["id"]))
    reviewed = qa.get("teacher_a", path)
    record = next(e for e in reviewed["candidate_evaluations"] if e["id"] == evaluation["id"])
    qa.check("per-item teacher feedback and diagnoses persist",
             len(scores) == len(record["item_scores"]) and all(
                 all(stored.get(k) == v for k, v in expected_score.items())
                 for stored, expected_score in zip(record["item_scores"], scores)))
    evidence = reviewed["teacher_evidence"]
    qa.check("wrong options match the frozen answer key",
             all(item.get("wrong_option") == (answer["value"] if answer["value"] != keys[item["item_id"]] else None)
                 for item, answer in zip(evidence["items"], answers) if item["type"] == "single_choice"))
    qa.check("teacher evidence covers all questions",
             [item["item_id"] for item in evidence["items"]] == [q["item_id"] for q in questions])
    qa.check("teacher can trace both draft saves",
             len(evidence["edits"]) == 2 and all(edit["changed_items"] for edit in evidence["edits"]))


def run(qa, itemwise_luna=False):
    for actor in ("teacher_a", "teacher_b", "student_a", "student_b"):
        qa.login(actor)
    path = f'/courses/{qa.course["id"]}'
    course = qa.get("teacher_a", path)
    qa.course["policy_id"] = course["policy_version_id"]
    targets = [p["id"] for p in course["knowledge_points"] if p["code"] in ("java.boolean", "java.condition")]
    if itemwise_luna:
        targets = [p["id"] for p in course["knowledge_points"] if p["code"] == "java.condition"]
        qa.check("course has Java condition", len(targets) == 1)
    else:
        qa.check("course has both Java concepts", len(targets) == 2)
    text = (ROOT / "deliverables/03-demo/java-conditionals-teaching-text.md").read_text(encoding="utf-8")
    common = {"policy_version_id": course["policy_version_id"], "knowledge_point_ids": targets}
    source = qa.call("upload course material", "teacher_a", "POST", path + "/resources",
                     {**common, "kind": "source_text", "title": "Java 条件与逻辑 · 离线验收", "text": text},
                     key=qa.key(), etag=course["etag"])
    source_id = source["resource_version_id"]
    for kind, level, parts in (
        ("exercise", "foundation", [("single_choice", 1, 2), ("boolean", 1, 2),
                                    ("short_answer", 1, 6), ("code_text", 1, 10)]),
        ("exam", "standard", [("single_choice", 4, 5), ("boolean", 2, 5),
                              ("short_answer", 2, 10), ("code_text", 2, 25)]),
    ):
        plan = {"kind": kind, "difficulty": level,
                "duration_minutes": 90 if kind == "exam" else 0, "total_points": 100 if kind == "exam" else 20,
                "distribution": {"foundation": 40, "standard": 40, "challenge": 20},
                "sections": [dict(type=t, count=n, points=p) for t, n, p in parts]}
        request = {**common, "source_version_id": source_id, "assessment": plan,
                   "mode": "rule_template", "requirement": "按教材生成混合题型，供离线验收。",
                   "budget_limit": 0, "max_attempts": 1}
        if itemwise_luna:
            request["saved_assessment"] = "luna-20261217"
            plan["difficulty"] = "standard"
        etag = qa.get("teacher_a", path)["etag"]
        generation = path + "/generation-runs"
        for actor in ("student_a", "teacher_b"):
            qa.call(actor + " cannot generate", actor, "POST", generation, request,
                    key=qa.key(), etag=etag, expected=403)
        task = qa.call("generate " + kind, "teacher_a", "POST", generation, request,
                       key=qa.key(), etag=etag)
        qa.check("generation succeeded", task["status"] == "succeeded")
        resource = "/resources/" + task["result_refs"]["resource_id"]
        qa.call("draft hidden from students", "student_a", "GET", resource, expected=403)
        candidate = qa.get("teacher_a", resource)
        version, content = candidate["version"], candidate["content"]
        questions = content["questions"]
        expected = [(t, p) for t, n, p in parts for _ in range(n)]
        total = sum(p for _, p in expected)
        qa.check(kind + " matches requested types and scores", content["assessment"] == plan
                 and total == (100 if kind == "exam" else 20)
                 and [(q["type"], q["maximum_score"]) for q in questions] == expected
                 and len(candidate["restricted_content"]["answers"]) == len(expected))
        qa.check("source and question concepts trace to chosen material",
                 candidate["source_materials"][0]["resource_version_id"] == source_id
                 and content["source_refs"][0]["resource_version_id"] == source_id
                 and {k for q in questions for k in q["knowledge_point_ids"]} == set(targets)
                 and all(q["knowledge_point_ids"] and matches_location(text, q["source_locator"])
                         for q in questions))
        if itemwise_luna:
            qa.check("import preserves reviewed items and criteria", content["title"].startswith("Luna 逐题")
                     and all(q["rubric"] for q in questions))
        else:
            qa.check("instructions and per-item criteria persist",
                     request["requirement"] in content["body_text"] and all(q["rubric"] for q in questions))
        publication = publish(qa, version)
        public = qa.get("student_a", resource)
        check_student_view(qa, "published resource hides answers and excerpts", public)
        if kind == "exam":
            qa.check("exam resource hides questions",
                     not public["content"]["questions"] and not public["content"]["body_text"])
            qa.check("exam difficulty allocation",
                     [sum(q["difficulty"] == level for q in questions) for level in plan["distribution"]] == [4, 4, 2])
        else:
            qa.check("unlimited practice retains preview",
                     [(q["type"], q["maximum_score"]) for q in public["content"]["questions"]] == expected)
        criteria = [{"criterion_id": f"c{i}", "item_id": q["item_id"], "description": q["rubric"],
                     "maximum_score": q["maximum_score"], "knowledge_point_ids": q["knowledge_point_ids"]}
                    for i, q in enumerate(questions, 1)]
        binding = qa.make_binding(version["id"], publication["id"],
                                  new_rubric={"criteria": criteria, "maximum_score": total}, label=kind)
        submit(qa, binding, expected, kind)
    qa.completed = True
    qa.save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--itemwise-luna", action="store_true", help="Replay the saved 20261217 drafts without model calls")
    args = parser.parse_args()
    url = urlparse(args.base_url)
    if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost"):
        parser.error("Use the isolated local V2 demo")
    output = args.output.resolve()
    if output.exists() or not output.is_relative_to(ROOT / ".runtime"):
        parser.error("Specify a new report under .runtime")
    run(Acceptance(args.base_url, output), args.itemwise_luna)
