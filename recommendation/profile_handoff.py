"""研究二 V2 交接。只消费有当前证据支撑的结构化字段。"""

CATEGORIES = {
    'branch_logic_error': 'knowledge_misunderstanding',
    'concept_misconception': 'knowledge_misunderstanding',
    'incomplete_key_point': 'knowledge_misunderstanding',
    'boundary_omission': 'careless_mistake',
    'misread_prompt': 'careless_mistake',
    'output_format_error': 'format_or_syntax',
    'syntax_error': 'format_or_syntax',
    'insufficient_evidence': 'insufficient_evidence',
}
LABELS = dict(branch_logic_error='分支逻辑', concept_misconception='概念辨析',
              incomplete_key_point='答题要点', boundary_omission='边界条件',
              misread_prompt='审题', output_format_error='输出格式', syntax_error='语法规范')


def difficulty(value):
    return {'基础':'basic', 'foundation':'basic', 'basic':'basic',
            '中等':'medium', 'standard':'medium', 'medium':'medium',
            '困难':'hard', 'challenge':'hard', 'hard':'hard'}.get(value, 'unspecified')


def subtype(tag):
    return 'boundary_omission' if tag == 'boundary_condition' else tag


def apply_profile(plan, profile, cited):
    fields = profile.get('research_fields') or {}
    dims = fields.get('profile_dimensions') or {}
    issues = fields.get('exposed_issues') or []
    if isinstance(issues, dict):
        issues = issues.get('items', [])
    if not dims and not any('error_subtype' in i for i in issues):
        return plan
    if str(profile['id']) != plan['profile_version_id'] or str(profile['student_id']) != plan['student_id']:
        raise ValueError('画像版本或学生不匹配')
    mapping = {str(e['evidence_id']):e.get('record_id', str(e['evidence_id']))
               for e in profile['evidence_manifest']}
    mastery = dims.get('knowledge_mastery', {}).get('concepts', {})
    short = dims.get('short_term_state', {})
    patterns = dims.get('error_patterns', {})
    long = dims.get('long_term_performance', {})
    for need in plan['needs']:
        code = need['concept_id']
        point = mastery.get(code, {})
        tier = point.get('mastery_tier')
        kp = point.get('knowledge_point_id')
        basic = point.get('by_difficulty', {}).get('basic', {})
        kinds = point.get('by_question_type', {})
        refs = [eid for eid in point.get('evidence_ids', []) if mapping.get(eid) in cited]
        rows = []
        for issue in issues:
            if issue.get('concept_code') != code or issue.get('status') not in ('Bad','bad'):
                continue
            eid = issue.get('evidence_id')
            tag = subtype(issue.get('error_subtype') or issue.get('error_type'))
            if mapping.get(eid) not in cited or (kp and issue.get('knowledge_point_id') != kp):
                continue
            if tag not in CATEGORIES or issue.get('error_category', CATEGORIES[tag]) != CATEGORIES[tag]:
                continue
            if not issue.get('item_id') or not issue.get('question_type'):
                continue
            rows.append(dict(evidence_id=mapping[eid], event_id=eid, item_id=issue['item_id'],
                             question_type=issue['question_type'], error_type=tag,
                             knowledge_point_id=issue.get('knowledge_point_id'),
                             grade_id=(issue.get('effective_grade') or {}).get('grade_revision_id'),
                             submission_id=issue.get('submission_id'), binding_id=issue.get('binding_id'),
                             level=difficulty(issue.get('source_difficulty'))))
        # 同一提交可含多个题型。先选近期问题，再按知识点校验原小题。
        recent = [r for r in rows if r['event_id'] in short.get('evidence_ids', []) or
                  r['submission_id'] in short.get('recent_submission_ids', [])]
        active = recent or rows
        weak = [r for r in active if CATEGORIES[r['error_type']] == 'knowledge_misunderstanding'
                and r['level'] == 'basic']
        boundary = [r for r in active if r['error_type'] == 'boundary_omission']
        dominant = any(d.get('error_subtype') == 'boundary_omission' and code in d.get('concept_codes', [])
                       and any(r['event_id'] in d.get('evidence_ids', []) for r in boundary)
                       for d in patterns.get('dominant_subtypes', []))
        objective = any(kinds.get(t, {}).get('Good', 0) for t in ('boolean','single_choice'))
        strategy, types, level = 'diagnostic', ['boolean','single_choice','short_answer'], 'basic'
        if (tier == 'weak_foundation' and weak and basic.get('Bad',0) > 0
                and patterns.get('by_category', {}).get('knowledge_misunderstanding',0) > 0):
            strategy, types, active = 'foundation', ['boolean','single_choice'], weak
        elif (tier == 'needs_consolidation' and objective and boundary and
              ('boundary_omission' in short.get('recent_error_subtypes', []) or dominant or recent)):
            strategy, types, level, active = 'targeted', ['code_text'], 'medium', boundary
        elif (tier == 'stable_basic' and basic.get('Good',0) >= 2 and basic.get('Bad',0) == 0
              and long.get('overall_trend') == 'stable_good' and refs
              and not any(i.get('concept_code') == code and i.get('status') in ('Bad','bad')
                          and difficulty(i.get('source_difficulty')) == 'basic' for i in issues)):
            strategy, types, level, active = 'extension', ['code_text'], None, []
        elif active and all(CATEGORIES[r['error_type']] == 'format_or_syntax' for r in active):
            types, level = ['code_text'], None
        events = list(dict.fromkeys(r['event_id'] for r in active)) or refs
        need.update(v2=True, strategy=strategy if events else 'insufficient_evidence',
                    preferred_types=types, preferred_difficulty=level,
                    evidence_ids=list(dict.fromkeys(mapping[e] for e in events)),
                    event_ids=events, recent_errors=active, knowledge_point_id=kp,
                    mastery_tier=tier, trend=long.get('concept_trends', {}).get(code, long.get('overall_trend')))
    return plan
