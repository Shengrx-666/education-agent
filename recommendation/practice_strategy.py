"""从已校验的版本化画像和正式 B 决策提取逐知识点练习需求。"""

from .comparison import validate_decision


def _recent_errors(context, version, rows):
    # 近期范围由画像端确定，不按记录编号推断时间。
    negative = {
        (code, obs["evidence_id"])
        for code, group in context["concept_context"].items()
        for obs in group["observations"]
        if obs["kind"] == "model_inference" and obs["status"] == "Bad"
    }
    errors = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("近期错误格式无效")
        code, eid, tag = (row.get(k) for k in ("concept_id", "evidence_id", "error_type"))
        if (row.get("student_id") != context["student_id"]
                or row.get("profile_version_id") != version
                or not all(isinstance(v, str) and v.strip() for v in (code, eid, tag))
                or (code, eid) not in negative):
            raise ValueError("近期错误与画像证据不匹配")
        tags = errors.setdefault((code, eid), [])
        if tag not in tags:
            tags.append(tag)
    return errors


def _need(code, group, cited, errors):
    # 仅使用正式 B 引用的本知识点证据。
    observations = [o for o in group["observations"] if o["evidence_id"] in cited]
    ids = [o["evidence_id"] for o in observations]
    recent = [{"evidence_id": eid, "error_type": tag}
              for eid in ids for tag in errors.get((code, eid), ())]
    states = {o["status"] for o in observations}
    need = dict(concept_id=code, evidence_ids=ids, recent_errors=recent,
                strategy="insufficient_evidence", preferred_types=[], preferred_difficulty=None)

    if any(e["error_type"] == "boundary_condition" for e in recent):
        need.update(strategy="targeted", preferred_types=["code_text"],
                    preferred_difficulty="standard")
    elif states == {"Bad"}:
        # 基础练习用于复查，不据此判定长期薄弱。
        need.update(strategy="foundation", preferred_types=["boolean", "single_choice"],
                    preferred_difficulty="foundation")
    elif states == {"Good"} and set(group["counts"]) == {"Good"} and len(ids) > 1:
        need.update(strategy="extension", preferred_difficulty="challenge")
    elif ids:
        # 仅有成绩、单次正确或观察冲突时，不推断掌握程度。
        need.update(strategy="diagnostic")
    return need


def build_practice_needs(prepared, decision, *, recent_errors=()):
    """输入 prepare_versioned_context 的结果及 report['decision']，不改写原画像。"""
    context, ref = prepared["context"], prepared["profile_ref"]
    version = ref.get("profile_version_id")
    if (not isinstance(version, str) or not version.strip()
            or str(ref.get("student_id")) != context["student_id"]):
        raise ValueError("学生或画像版本无效")
    validate_decision(context, decision)
    errors = _recent_errors(context, version, recent_errors)
    cited = set(decision["evidence_ids"])
    needs = [_need(code, context["concept_context"][code], cited, errors)
             for code in decision["concept_ids"]]
    return {
        "schema": "practice-needs-v1",
        "student_id": context["student_id"],
        "profile_version_id": version,
        "decision": decision["decision"],
        "uncertainties": list(decision["uncertainties"]),
        "needs": needs,
    }
