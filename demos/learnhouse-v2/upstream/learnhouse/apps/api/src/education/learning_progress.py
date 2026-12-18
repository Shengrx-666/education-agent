"""Teacher-only comparison of the last two graded submissions per knowledge point."""

from decimal import Decimal

from fastapi import HTTPException

from src.education.security import fail, require_course


async def _authorized_classes(db, actor, course_id, student_id):
    from src.education.business import rows

    # A course-level check can succeed via another class of this same student.
    classes = await rows(db, """
        SELECT DISTINCT usergroup_id FROM ea.assignment_recipient
        WHERE org_id=:org AND course_id=:course AND student_id=:student
    """, org=actor.org_id, course=course_id, student=student_id)
    allowed = []
    for group in classes:
        class_id = group['usergroup_id']
        try:
            for action in ('profile.read', 'evidence.read'):
                await require_course(db, actor, course_id, action=action,
                                     student_id=student_id, class_id=class_id)
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
        else:
            allowed.append(class_id)
    return allowed


def _point_score(row):
    from src.education.business import item_scores_by_point

    # Reconstruct from the immutable evaluation, including older evidence without
    # item scores. Never assign an overall or a shared question's score to one skill.
    key = str(row['knowledge_point_id'])
    questions = [q for q in row['questions'] if key in q.get('knowledge_point_ids', [])]
    items = item_scores_by_point(questions, {'item_scores': row['item_scores']}).get(key, [])
    if not items or len(questions) != len(items) or any(i['knowledge_point_count'] != 1 for i in items):
        return None
    layout = sorted((q.get('type', ''), q['maximum_score']) for q in questions)
    return (sum(Decimal(str(i['score'])) for i in items),
            sum(Decimal(str(i['maximum_score'])) for i in items), layout)


def _assessment(rounds):
    if len(rounds) < 2:
        return ('insufficient', '目前只有一次已评分的作答。改分仍计为同一次作答。',
                '请再安排一次同知识点、同难度的练习，并按同一量规逐题评分。')

    first, last = rounds
    same_exercise = first['resource_version_id'] == last['resource_version_id']
    earlier, later = _point_score(first), _point_score(last)
    if first['submitted_at'] == last['submitted_at']:
        reason = '两次提交时间相同，无法确定先后顺序'
    elif first['provenance'] != last['provenance'] or last['provenance'] not in ('real', 'demo'):
        reason = '记录来源不一致或包含模拟样例'
    elif first['rubric_hash'] != last['rubric_hash'] or first['source'] != last['source']:
        reason = '评分量规或评分方式不同'
    elif not earlier or not later:
        return ('not_comparable', '缺少可单独归到该知识点的完整逐题得分，不能用作业总分判断变化。',
                '请检查知识点标签和逐题评分，必要时用单独考查该知识点的题目复测。')
    elif earlier[1:] != later[1:] or (not same_exercise and any(not kind for kind, _ in later[2])):
        reason = '关联题的题型、数量或分值不一致，或题型未标注'
    elif not same_exercise and (first['difficulty'] != last['difficulty'] or
                                last['difficulty'] not in ('foundation', 'standard', 'challenge')):
        reason = '题目难度不同或未标注'
    else:
        before, after, total = earlier[0], later[0], earlier[1]
        change = '上升' if after > before else '下降' if after < before else '持平'
        kind = '同一练习重复作答' if same_exercise else '同难度练习'
        summary = f'{kind}，关联题得分{change}（{before:f}/{total:f} → {after:f}/{total:f}）。'
        if after == total or after > before:
            suggestion = '请换一道同难度的题，确认学生能否独立运用这个知识点。'
        else:
            suggestion = '请对照两轮扣分处，针对仍有困难的步骤补充讲解，再安排练习。'
        return 'comparable', summary + '仅反映这两次作答。', suggestion

    return ('not_comparable', reason + '，暂不判断变化。',
            '请用同题型、同难度和同一量规安排复测，再比较关联题得分。')


async def learning_progress(db, actor, course_id, student_id):
    """Read authorized grades only. A correction replaces a score, never a round."""
    from src.education import business as b

    if actor.role != 'teacher':
        fail('SCOPE_DENIED', 403)
    classes = await _authorized_classes(db, actor, course_id, student_id)
    if not classes:
        return []
    records = await b.rows(db, f"""
        WITH current_grades AS (
            SELECT DISTINCT ON (e.knowledge_point_id, s.id)
                e.knowledge_point_id, e.id AS evidence_id, s.id AS submission_id,
                s.accepted_at AS submitted_at, s.provenance, g.evaluation_id,
                t.binding_id, t.resource_version_id
            FROM ea.evidence_event e
            JOIN ea.grade_revision g ON g.id=e.grade_revision_id
            JOIN ea.submission s ON s.id=g.submission_id
            JOIN ea.attempt t ON t.id=s.attempt_id
            JOIN ea.assignment_binding binding ON binding.id=t.binding_id
            WHERE e.org_id=:org AND e.course_id=:course AND e.student_id=:student
              AND e.source_type='effective_grade'
              AND binding.usergroup_id=ANY(CAST(:classes AS integer[]))
              AND binding.rules_snapshot->'personal_practice' IS NULL
              AND NOT EXISTS (SELECT 1 FROM ea.grade_revision newer WHERE newer.supersedes_id=g.id)
            ORDER BY e.knowledge_point_id, s.id, g.revision DESC, e.created_at DESC, e.id DESC
        ), ranked AS (
            SELECT *, row_number() OVER (
                PARTITION BY knowledge_point_id ORDER BY submitted_at DESC, submission_id DESC
            ) AS position FROM current_grades
        )
        SELECT x.*, k.label, {b.BINDING_TITLE_SQL} AS title,
               ev.score, ev.maximum_score, ev.source, ev.details->'item_scores' AS item_scores,
               CASE WHEN ev.source='teacher' THEN COALESCE(ev.feedback->>'text', '') ELSE '' END AS feedback,
               r.content_hash AS rubric_hash, v.source_manifest->>'difficulty' AS difficulty,
               COALESCE(v.content->'questions', '[]'::jsonb) AS questions
        FROM ranked x
        JOIN ea.knowledge_point k ON k.id=x.knowledge_point_id
        JOIN ea.evaluation ev ON ev.id=x.evaluation_id
        JOIN ea.rubric_version r ON r.id=ev.rubric_version_id
        JOIN ea.resource_version v ON v.id=x.resource_version_id
        JOIN ea.assignment_binding ab ON ab.id=x.binding_id
        JOIN public.assignment a ON a.id=ab.assignment_id
        WHERE x.position<=2 AND ev.outcome='scored'
        ORDER BY k.label, k.id, x.position DESC
    """, org=actor.org_id, course=course_id, student=student_id, classes=classes)

    grouped = {}
    for record in records:
        grouped.setdefault(record['knowledge_point_id'], []).append(record)

    result = []
    visible = ('title', 'score', 'maximum_score', 'submitted_at', 'feedback', 'evidence_id', 'submission_id')
    for key, rounds in grouped.items():
        status, summary, suggestion = _assessment(rounds)
        result.append({
            'knowledge_point_id': key, 'label': rounds[0]['label'], 'status': status,
            'rounds': [{field: row[field] for field in visible} for row in rounds],
            'summary': summary, 'suggestion': suggestion,
        })
    return b.clean(result)

async def visible_grade_ids(db, actor, course_id, student_id):
    """Course-level access alone does not grant access to all of a student's classes."""
    from src.education.business import rows

    classes = await _authorized_classes(db, actor, course_id, student_id)
    if not classes:
        return set()
    grades = await rows(db, """
        SELECT g.id FROM ea.grade_revision g JOIN ea.submission s ON s.id=g.submission_id
        JOIN ea.attempt t ON t.id=s.attempt_id JOIN ea.assignment_binding ab ON ab.id=t.binding_id
        WHERE g.org_id=:org AND g.course_id=:course AND g.student_id=:student
          AND ab.usergroup_id=ANY(CAST(:groups AS integer[]))
          AND NOT EXISTS (SELECT 1 FROM ea.grade_revision n WHERE n.supersedes_id=g.id)
    """, org=actor.org_id, course=course_id, student=student_id, groups=classes)
    return {str(row['id']) for row in grades}
