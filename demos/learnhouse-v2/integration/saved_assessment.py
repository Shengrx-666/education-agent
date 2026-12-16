"""Replay the two curated Luna candidates without network calls."""
import json
from pathlib import Path

from generation.assessment import project
from generation.workflow import validate_review

SOURCE = Path(__file__).resolve().parents[1] / "deliverables/03-demo"


def load_group(kind):
    data = json.loads((SOURCE / "java-mixed-assessments-luna-20261216.json").read_text(encoding="utf8"))
    return next(g for g in data["groups"] if g["assessment"]["kind"] == kind)


def build_saved(plan, targets, text, source_id, source_hash):
    group = load_group(plan["kind"])
    original = (SOURCE / "java-conditionals-teaching-text.md").read_text(encoding="utf8")
    if text.replace("\r\n", "\n").strip() != original.strip():
        raise ValueError("请选择 Think Java 第 5 章中文改编教材原版")
    if group["assessment"] != plan or set(targets) != {"java.condition"}:
        raise ValueError("请使用样例原配置及条件与分支知识点")
    draft, review = group["candidate"], group["review"]
    validate_review({"target_concept_ids":list(targets)}, draft, review)
    if any(c["status"] == "fail" for c in review["checks"]):
        raise ValueError("题稿未通过模型审核")
    content, keys = project(plan, draft["items"], targets, text, source_id, source_hash)
    content["title"] = "Luna · " + content["title"]
    keys["grading_notes"] = "\n".join([
        "Luna 题稿整理版，导入时未调用模型，须由教师复核。", group["notes"],
        *(f"{c['dimension']} · {c['status']} · {c['reason']}" for c in review["checks"]),
    ])
    return content, keys
