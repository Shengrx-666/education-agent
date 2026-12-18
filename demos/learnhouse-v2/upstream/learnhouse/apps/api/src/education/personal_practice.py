"""A private, one-question assignment derived from an active published recommendation.

The source stays immutable. A new binding, recipient, rubric and attempt isolate grades
and quotas without duplicating the question, publishing content or exposing the key.
"""
from uuid import uuid4
from src.education.security import fail


def project(version, practice):
    """Use this projection everywhere from draft validation through historical profiling."""
    if not practice:
        return version
    content = version["content"]
    selected = [q for q in content["questions"] if q["item_id"] == practice["item_id"]]
    if len(selected) != 1:
        fail("EXERCISE_UNAVAILABLE", 409, "补练题目与原版本不一致")
    question = selected[0]
    result = dict(version, content=dict(
        title=practice["title"], body_text="", questions=selected,
        knowledge_point_ids=question["knowledge_point_ids"], source_refs=content.get("source_refs", [])))
    if "restricted_content" in version:
        answers = (version["restricted_content"] or {}).get("answers", [])
        result["restricted_content"] = dict(
            answers=[x for x in answers if x["item_id"] == question["item_id"]], grading_notes="")
    return result


def eligible(binding, item):
    """Never turn an exam, an exceptional submission grant or an existing class draft into a new test."""
    rules = binding.get("rules_snapshot") or {}
    plan = (binding.get("content") or {}).get("assessment") or {}
    return (item.get("practice") is not None and item["start_option"]["kind"] == "normal"
            and not (rules.get("exam") or rules.get("personal_practice") or rules.get("duration_minutes")
                     or plan.get("kind") == "exam" or plan.get("duration_minutes"))
            and binding["status"] == "assigned")


def origin_issues(profile, point, code, question, strategy):
    """Persist links, never answers or a student's private feedback, in the frozen binding."""
    fields = profile.get("research_fields") or {}
    issues = fields.get("exposed_issues") or []
    if isinstance(issues, dict):
        issues = issues.get("items", [])
    dims = fields.get("profile_dimensions") or {}
    short = dims.get("items", dims).get("short_term_state", {})
    current = set(short.get("evidence_ids") or [])
    latest = (short.get("recent_submission_ids") or [None])[-1]
    tags = set(question.get("error_tags") or [])
    if "boundary_condition" in tags:
        tags.add("boundary_omission")
    if question.get("error_subtype"):
        tags.add(question["error_subtype"])
    result = []
    for issue in issues:
        tag = issue.get("error_subtype")
        if (issue.get("concept_code") != code or str(issue.get("knowledge_point_id")) != point
                or issue.get("status") != "Bad" or not tag or tag in {"none", "insufficient_evidence"}
                or not issue.get("item_id") or not issue.get("submission_id")):
            continue
        if current and issue.get("evidence_id") not in current:
            continue
        if not current and (not latest or issue.get("submission_id") != latest):
            continue
        if strategy == "extension" or (tags and tag not in tags):
            continue
        grade = (issue.get("effective_grade") or {}).get("grade_revision_id")
        if grade:
            result.append(dict(submission_id=issue["submission_id"], item_id=issue["item_id"],
                               error_subtype=tag, knowledge_point_id=point, concept_code=code,
                               grade_revision_id=str(grade)))
    return result, sorted(tags.intersection(r["error_subtype"] for r in result))


async def assert_available(db, binding, actor, *, lock=False):
    """A personal draft is subject to the source class and its current publication."""
    from src.education import business as b
    practice = binding["rules_snapshot"]["personal_practice"]
    valid = await b.one(db, """
        SELECT src.id
        FROM ea.assignment_binding src
        JOIN ea.assignment_recipient rec ON rec.binding_id=src.id AND rec.student_id=:student
        JOIN ea.resource_version v ON v.id=src.resource_version_id
        JOIN ea.resource r ON r.id=v.resource_id
        JOIN ea.publication_event p ON p.id=src.publication_event_id
        JOIN ea.content_check c ON c.id=p.review_id AND c.resource_version_id=v.id
        WHERE src.id=:source AND src.org_id=:org AND src.course_id=:course
          AND src.usergroup_id=:grp AND src.status='assigned' AND src.resource_version_id=:version
          AND p.id=:pub AND p.action='publish' AND r.archived_at IS NULL
          AND c.verdict='approve' AND c.check_kind='human_review'
          AND NOT EXISTS (SELECT 1 FROM ea.content_check later WHERE later.resource_version_id=v.id
                          AND later.check_kind='human_review' AND later.verdict='reject'
                          AND later.created_at>=c.created_at)
          AND NOT EXISTS (SELECT 1 FROM ea.publication_event n WHERE n.previous_event_id=p.id)
        """ + (" FOR UPDATE OF src,r" if lock else ""),
        student=actor.user_id, source=practice["source_binding_id"], org=actor.org_id,
        course=binding["course_id"], grp=binding["usergroup_id"], version=binding["resource_version_id"],
        pub=binding["publication_event_id"])
    if not valid or binding["status"] != "assigned":
        fail("EXERCISE_UNAVAILABLE", 409, "原练习已暂停或撤回，请返回查看最新学习建议")


async def start(db, actor, request, binding, item, decision):
    from src.education import business as b
    from src.education import recommendation_import as ri
    if not eligible(binding, item):
        fail("EXERCISE_UNAVAILABLE", 409, "该任务请从课程作业入口继续")
    detail = item["practice"]
    question, = [q for q in binding["content"]["questions"] if q["item_id"] == detail["item_id"]]
    student, course, org = actor.user_id, binding["course_id"], actor.org_id
    code = detail["concept_id"]
    point = str(item["knowledge_point_ids"][code])
    profile = await ri.current_profile(db, actor, course, student)
    if not profile or str(profile["id"]) != str(decision["profile_version_id"]):
        fail("STALE_RECOMMENDATION", 409)
    # Serialise private versions with all writers using this original assignment.
    await b.one(db, "SELECT id FROM public.assignment WHERE id=:id FOR UPDATE", id=binding["assignment_id"])
    existing = await b.one(db, """
        SELECT a.id,a.status,ab.status AS binding_status FROM ea.assignment_binding ab
        JOIN ea.attempt a ON a.binding_id=ab.id
        WHERE ab.org_id=:org AND ab.course_id=:course AND a.student_id=:student
          AND ab.rules_snapshot->'personal_practice'->>'source_binding_id'=:source
          AND ab.rules_snapshot->'personal_practice'->>'item_id'=:item
        ORDER BY ab.created_at DESC LIMIT 1""", org=org, course=course, student=student,
        source=str(binding["id"]), item=question["item_id"])
    if existing:
        if existing["status"] == "draft" and existing["binding_status"] == "assigned":
            return {"attempt_id": str(existing["id"])}
        fail("STALE_RECOMMENDATION", 409, "该补练已结束，请刷新学习建议")
    origins, matched = origin_issues(profile, point, code, question, detail["strategy"])
    title = f"个人补练 · {binding['title']} · 第 {detail['position']} 题"
    practice = dict(recommendation_id=str(decision["id"]), profile_version_id=str(profile["id"]),
                    source_binding_id=str(binding["id"]), item_id=question["item_id"], rank=detail["rank"],
                    knowledge_point_id=point, concept_id=code, strategy=detail["strategy"],
                    matched_errors=matched, origin_issues=origins, title=title)
    settings = dict(binding["rules_snapshot"], personal_practice=practice, title=title,
                    description="只需完成本题，成绩单独记录。原班级作业仍需按要求提交。",
                    answer_release="never", duration_minutes=0, exam=False)
    maximum = question["maximum_score"]
    criteria = [c for c in binding["criteria"] if c.get("item_id") == question["item_id"]]
    if not criteria:
        criteria = [dict(criterion_id=question["item_id"], item_id=question["item_id"],
                         description=question.get("rubric") or "按原题评分", maximum_score=maximum,
                         knowledge_point_ids=question["knowledge_point_ids"])]
    rubric = dict(criteria=criteria, maximum_score=maximum)
    rid, bid, recipient, aid = (str(uuid4()) for _ in range(4))
    await b.execute(db, """
        INSERT INTO ea.rubric_version(id,org_id,course_id,family_id,version,criteria,maximum_score,content_hash,created_by)
        VALUES(:id,:org,:course,:family,1,CAST(:criteria AS jsonb),:maximum,:hash,:actor)""",
        id=rid, org=org, course=course, family=str(uuid4()), criteria=b.canonical(criteria),
        maximum=maximum, hash=b.digest(rubric), actor=actor.service_id)
    await b.execute(db, """
        INSERT INTO ea.assignment_binding(id,org_id,course_id,assignment_id,version,resource_version_id,
            rubric_version_id,policy_version_id,publication_event_id,usergroup_id,opens_at,due_at,
            max_attempts,answer_release,allow_review,rules_snapshot,created_by)
        SELECT :id,org_id,course_id,assignment_id,
            (SELECT max(other.version)+1 FROM ea.assignment_binding other WHERE other.assignment_id=src.assignment_id),
            resource_version_id,:rid,policy_version_id,publication_event_id,usergroup_id,opens_at,due_at,
            1,'never',allow_review,CAST(:settings AS jsonb),:actor
        FROM ea.assignment_binding src WHERE id=:source""", id=bid, source=binding["id"],
        rid=rid, settings=b.canonical(settings), actor=actor.service_id)
    await b.execute(db, """
        INSERT INTO ea.assignment_recipient(id,org_id,course_id,binding_id,student_id,usergroup_id,membership_snapshot)
        SELECT :id,org_id,course_id,:binding,student_id,usergroup_id,membership_snapshot
        FROM ea.assignment_recipient WHERE id=:source AND student_id=:student""",
        id=recipient, binding=bid, source=item["recipient_id"], student=student)
    await b.execute(db, """
        INSERT INTO ea.attempt(id,org_id,course_id,recipient_id,binding_id,student_id,attempt_no,
            resource_version_id,rubric_version_id,draft,start_key,created_at)
        VALUES(:id,:org,:course,:rec,:binding,:student,1,:resource,:rubric,'{"answers":[]}',:key,clock_timestamp())""",
        id=aid, org=org, course=course, rec=recipient, binding=bid, student=student,
        resource=binding["resource_version_id"], rubric=rid, key=request.headers["idempotency-key"])
    return {"attempt_id":aid}
