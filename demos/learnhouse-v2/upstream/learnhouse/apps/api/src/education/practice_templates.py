"""Offline Java practice drafts. Their source link records the teacher's selection."""

# title, task, expected Java, marking guidance, rationale
_TEMPLATES = {
    'extension': (
        '进阶练习 · 机器人充电调度',
        '实现 static int action(int power, boolean dockFree, boolean urgent)。'
        '电量不在 0 到 100 之间时返回 -1。电量低于 15，或电量不足 40 且没有紧急任务时，'
        '若充电桩空闲返回 1（充电），否则返回 2（排队）。其他情况返回 0（继续工作）。'
        '例如 action(15, true, true) 返回 0，action(14, false, true) 返回 2。'
        '另给出能检验 40 这个边界的调用及期望值，可写在注释中。',
        'static int action(int power, boolean dockFree, boolean urgent) {\n'
        '    if (power < 0 || power > 100) return -1;\n'
        '    if (power < 15 || (power < 40 && !urgent)) return dockFree ? 1 : 2;\n'
        '    return 0;\n} // action(40, true, false) 应返回 0',
        '无效电量 2 分，组合条件及边界 4 分，充电和排队分支 2 分，40 的测试用例 2 分。',
        '先排除非法输入。低电量时紧急任务不能取消充电，电量恰好为 40 时无需充电。'),
    'boundary_omission': (
        '专项练习 · 音量调节',
        '实现 static int step(int volume)。若音量不在 0 到 100 内，返回 -1。'
        '低于 30 返回 3，30 到 80（含两端）返回 2，超过 80 返回 1。'
        '例如 step(30) 和 step(80) 均返回 2，step(81) 返回 1。',
        'static int step(int volume) {\n    if (volume < 0 || volume > 100) return -1;\n'
        '    if (volume < 30) return 3;\n    if (volume <= 80) return 2;\n    return 1;\n}',
        '有效范围 2 分，30 与 80 两个临界值各 3 分，其余分段 2 分。',
        '先排除非法音量，再用小于 30 和小于等于 80 依次判断。'),
    'syntax_error': (
        '专项练习 · 修正条件判断',
        '修正以下 Java 方法中的语法与运算符错误，使其在且仅在 x 为 0 时返回 true。'
        '请提交完整方法。原方法为 static boolean zero(int x) { if (x = 0) return true else return false; }',
        'static boolean zero(int x) { return x == 0; }',
        '正确使用比较运算符 5 分，语法完整且返回布尔值 5 分。',
        '比较两个整数需要使用 ==。直接返回比较结果可以省去两个返回分支。'),
    'output_format_error': (
        '专项练习 · 统一状态标签',
        '实现 static String label(int n)。返回字符串，格式为大写状态词、英文冒号和原整数，'
        '不含空格或换行。非负数使用 PLUS，负数使用 MINUS。例如 label(0) 返回 "PLUS:0"，'
        'label(-3) 返回 "MINUS:-3"。',
        'static String label(int n) { return (n >= 0 ? "PLUS:" : "MINUS:") + n; }',
        '分支正确 4 分，大小写、冒号和数字格式各 2 分。',
        '按符号选取固定前缀，保留原数字的负号，不添加空格。'),
}


def template_code(point):
    # 只信任课程目录的显式模板映射，旧课程保留原代码。
    code = point['definition'].get('practice_template_code', point['code'])
    return code if code in ('java.condition', 'java.boolean') else None


async def template_codes(db, actor, course, ids):
    from src.education import business as b
    from src.education.security import fail

    points = await b.rows(db, """SELECT code,definition FROM ea.knowledge_point
        WHERE org_id=:org AND course_id=:course AND id=ANY(CAST(:ids AS uuid[]))""",
        org=actor.org_id, course=course, ids=ids)
    codes = {template_code(p) for p in points}
    if None in codes or len(codes) != len(ids) or len({p['code'] for p in points}) != len(ids):
        fail('INVALID_KNOWLEDGE_POINTS', 422, '请核对本课程的模板对应关系和知识点版本')
    return codes


async def make_practice(db, actor, course, source, ids, focus):
    from src.education.security import fail

    codes = await template_codes(db, actor, course, ids)
    extension = focus == 'extension'
    if source['kind'] not in ('source_text', 'lesson') or source['course_id'] != course:
        fail('INVALID_SOURCE_TEXT', 422)
    if (focus not in _TEMPLATES
            or (extension and codes != {'java.condition', 'java.boolean'})
            or (not extension and codes != {'java.condition'})):
        fail('INVALID_KNOWLEDGE_POINTS', 422, '请选择与本题匹配的条件分支或布尔表达式知识点')
    title, prompt, solution, rubric, rationale = _TEMPLATES[focus]
    question = dict(item_id='q1', type='code_text', language='java', maximum_score=10,
                    prompt=prompt, rubric=rubric, knowledge_point_ids=ids,
                    difficulty='challenge' if extension else 'standard')
    if not extension:
        question['error_tags'] = [focus]
    material = dict(resource_version_id=str(source['id']), content_hash=source['content_hash'],
                    locator='教师关联的课程资料，题目来自固定练习模板')
    content = dict(title=title, body_text='请提交 Java 方法，由教师按评分标准批阅。',
                   questions=[question], knowledge_point_ids=ids, source_refs=[material])
    restricted = dict(answers=[dict(item_id='q1', value=solution, rationale=rationale)],
                      grading_notes='按题目量规人工批阅。参考代码未经自动执行。')
    return content, restricted
