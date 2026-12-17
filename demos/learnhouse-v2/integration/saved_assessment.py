"""Replay saved Luna candidates without network calls."""
import json
from pathlib import Path

from generation.assessment import project, item_plan
from generation.workflow import validate_review, fingerprint

SOURCE = Path(__file__).resolve().parents[1] / "deliverables/03-demo"


FILES = {
    "luna-20261216": "java-mixed-assessments-luna-20261216.json",
    "luna-20261217": "java-mixed-assessments-luna-20261217.json",
}


def load_group(kind, version="luna-20261216"):
    if version not in FILES:
        raise ValueError("未知题稿版本")
    data = json.loads((SOURCE / FILES[version]).read_text(encoding="utf8"))
    return next(g for g in data["groups"] if g["assessment"]["kind"] == kind)


def build_saved(plan, targets, text, source_id, source_hash, version="luna-20261216"):
    group = load_group(plan["kind"], version)
    original = (SOURCE / "java-conditionals-teaching-text.md").read_text(encoding="utf8")
    if text.replace("\r\n", "\n").strip() != original.strip():
        raise ValueError("请选择 Think Java 第 5 章中文改编教材原版")
    if group["assessment"] != plan or set(targets) != {"java.condition"}:
        raise ValueError("请使用样例原配置及条件与分支知识点")
    if version == "luna-20261217":
        items, notes = [], ["Luna 逐题生成，导入时未调用模型，须由教师复核。"]
        for number, (row, slot) in enumerate(zip(group["items"], item_plan(plan), strict=True), 1):
            if row["number"] != number or any(row[k] != v for k,v in slot.items()):
                raise ValueError("题号或组题配置不符")
            draft, review = row["question"], row["review"]
            validate_review({"target_concept_ids":list(targets)}, draft, review)
            notes.append(f"第 {number} 题")
            if "editorial" in row:
                edit = row["editorial"]
                if fingerprint(edit["question"]) != edit["question_sha256"] or not edit["reason"].strip():
                    raise ValueError("整理稿校验失败")
                draft = edit["question"]
                notes.append("离线修订，未经模型复审。请教师重点核对。" + edit["reason"])
            else:
                if any(c["status"] == "fail" for c in review["checks"]):
                    raise ValueError("题稿未通过模型审核")
                notes.extend(f"{c['dimension']} · {c['status']} · {c['reason']}" for c in review["checks"])
            item, = draft["items"]
            items.append(item)
        content, keys = project(plan, items, targets, text, source_id, source_hash)
        content["title"] = "Luna 逐题 · " + content["title"]
        keys["grading_notes"] = "\n".join(notes)
        return content, keys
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
