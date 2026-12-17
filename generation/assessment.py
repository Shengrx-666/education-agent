"""Teacher-defined course assessments. Scores and source locations are server-owned."""

import re
import unicodedata

TYPES = ("single_choice", "boolean", "short_answer", "code_text")
LEVELS = {"foundation": "基础", "standard": "标准", "challenge": "挑战"}


def slots(plan):
    if (not isinstance(plan, dict) or set(plan) - {
            "kind", "difficulty", "sections", "distribution", "total_points", "duration_minutes"}
            or not {"kind", "difficulty", "sections"} <= set(plan)
            or plan["kind"] not in ("exercise", "exam") or plan["difficulty"] not in tuple(LEVELS)
            or not isinstance(plan["sections"], list) or not 1 <= len(plan["sections"]) <= 4):
        raise ValueError("请选择资源类型、难度和题型")
    result, seen = [], set()
    for row in plan["sections"]:
        if (not isinstance(row, dict) or set(row) != {"type", "count", "points"}
                or row["type"] not in TYPES or row["type"] in seen
                or type(row["count"]) is not int or not 1 <= row["count"] <= 20
                or type(row["points"]) is not int or not 1 <= row["points"] <= 100):
            raise ValueError("题型不可重复，每类 1 至 20 题，每题 1 至 100 整分")
        seen.add(row["type"])
        result.extend([(row["type"], row["points"])] * row["count"])
    if len(result) > 20:
        raise ValueError("一份练习或试卷最多 20 题")
    if "total_points" in plan and (type(plan["total_points"]) is not int
            or plan["total_points"] != sum(points for _, points in result)):
        raise ValueError("总分须与各题分值之和一致")
    if "duration_minutes" in plan:
        duration = plan["duration_minutes"]
        minimum = 1 if plan["kind"] == "exam" else 0
        if type(duration) is not int or not minimum <= duration <= 600:
            raise ValueError(f"时长须为 {minimum} 至 600 分钟的整数")
    if "distribution" in plan:
        ratios = plan["distribution"]
        if (not isinstance(ratios, dict) or set(ratios) != set(LEVELS)
                or any(type(v) is not int or not 0 <= v <= 100 for v in ratios.values())
                or sum(ratios.values()) != 100):
            raise ValueError("基础、标准、挑战的整数百分比之和须为 100")
    return result


def item_plan(plan):
    ordered = slots(plan)
    levels = [plan["difficulty"]] * len(ordered)
    if "distribution" in plan:
        # Largest remainder, resolving ties in the displayed level order.
        weights = {k: len(ordered) * plan["distribution"][k] for k in LEVELS}
        counts = {k: value // 100 for k, value in weights.items()}
        ranked = sorted(weights, key=lambda k: weights[k] % 100, reverse=True)
        for key in ranked[:len(ordered) - sum(counts.values())]:
            counts[key] += 1
        levels = [key for key in LEVELS for _ in range(counts[key])]
    return [dict(type=kind, points=points, difficulty=level)
            for (kind, points), level in zip(ordered, levels)]


def single_plan(plan, index):
    items = item_plan(plan)
    if type(index) is not int or not 0 <= index < len(items):
        raise ValueError("题号超出范围")
    item = items[index]
    level = item["difficulty"]
    subplan = dict(plan, difficulty=level,
                   sections=[dict(type=item["type"], points=item["points"], count=1)])
    if "distribution" in plan:
        subplan["distribution"] = {k: 100 if k == level else 0 for k in LEVELS}
    if "total_points" in plan:
        subplan["total_points"] = item["points"]
    return subplan


def is_duplicate(prompt, prior_prompts):
    """Catch literal and number-only edits. Semantic checks belong to the reviewer."""
    def key(value):
        value = "".join(unicodedata.normalize("NFKC", value).split())
        return re.sub(r"\d+", "#", value) if len(value) >= 10 else value
    current = key(prompt)
    return any(current == key(previous) for previous in prior_prompts)


def rubric(kind, points):
    if kind in ("single_choice", "boolean"):
        return f"答对得 {points} 分，答错或未答得 0 分。"
    criteria = (("结论准确", "推理完整", "表达清晰") if kind == "short_answer"
                else ("核心功能正确", "边界处理正确", "代码清晰规范"))
    first, second, third = criteria
    if points == 1:
        return f"{first}且{second}得 1 分，否则得 0 分。"
    if points == 2:
        return f"{first} 1 分，{second} 1 分。"
    clarity = max(1, points // 5)
    detail = points // 3
    return f"{first} {points - detail - clarity} 分，{second} {detail} 分，{third} {clarity} 分。"


def source_quote(quote, text):
    """Return the exact source span without modifying the model's signed draft."""
    if not quote.strip(" \t\r\n。；") or len(quote) > 160:
        raise ValueError("教材摘录长度不合要求")
    if quote in text:
        return quote
    if quote[-1] in "。；" and quote[:-1].strip():
        alternate = quote[:-1] + ("；" if quote[-1] == "。" else "。")
        if alternate in text:
            return alternate
    raise ValueError("教材原文无法核对")


def validate_items(plan, items, targets, text):
    expected = slots(plan)
    if not isinstance(items, list) or len(items) != len(expected):
        raise ValueError("题数不符合组题要求")
    prompts = []
    for item, (kind, _) in zip(items, expected):
        fields = {"type", "prompt", "concept", "quote", "answer", "rationale"}
        if kind == "single_choice":
            fields.add("choices")
        if not isinstance(item, dict) or set(item) != fields or item["type"] != kind:
            raise ValueError("题型或字段与要求不符")
        if any(not isinstance(item[k], str) or not item[k].strip()
               for k in fields - {"answer", "choices"}):
            raise ValueError("题目、解析、知识点和出处均不能为空")
        prompt = "".join(item["prompt"].split())
        if is_duplicate(prompt, prompts):
            raise ValueError("题目重复")
        prompts.append(prompt)
        if item["concept"] not in targets:
            raise ValueError("知识点无法核对")
        source_quote(item["quote"], text)
        answer = item["answer"]
        if kind == "boolean":
            if type(answer) is not bool:
                raise ValueError("判断题须提供布尔答案")
        elif not isinstance(answer, str) or not answer.strip():
            raise ValueError("参考答案不能为空")
        if kind == "single_choice":
            options = item["choices"]
            if (not isinstance(options, list) or not 2 <= len(options) <= 8
                    or any(not isinstance(o, dict) or set(o) != {"key", "label"}
                           or any(not isinstance(v, str) or not v.strip() for v in o.values())
                           for o in options)
                    or any(len({o[k].strip() for o in options}) != len(options) for k in ("key", "label"))
                    or answer not in {o["key"] for o in options}):
                raise ValueError("单选题的选项或答案不合法")


def project(plan, items, targets, text, source_id, source_hash):
    validate_items(plan, items, targets, text)
    questions, answers = [], []
    for number, (item, spec) in enumerate(zip(items, item_plan(plan)), 1):
        kind, points = spec["type"], spec["points"]
        key = f"q{number}"
        quote = source_quote(item["quote"], text)
        start = text.index(quote)
        end = start + len(quote)
        locator = f"正文第 {start+1}–{end} 字符 · {quote}"
        questions.append(dict(item_id=key, type=kind, prompt=item["prompt"], maximum_score=points,
                              language="java" if kind == "code_text" else "plain_text",
                              knowledge_point_ids=[targets[item["concept"]]], source_locator=locator,
                              **({"choices": item["choices"]} if kind == "single_choice" else {})))
        if "distribution" in plan:
            questions[-1].update(difficulty=spec["difficulty"], rubric=rubric(kind, points))
        answers.append(dict(item_id=key, value=item["answer"], rationale=item["rationale"]))
    return package(plan, questions, answers, source_id, source_hash)


def package(plan, questions, answers, source_id, source_hash):
    total = sum(q["maximum_score"] for q in questions)
    label = "试卷" if plan["kind"] == "exam" else "练习"
    levels = {q.get("difficulty", plan["difficulty"]) for q in questions}
    level = "综合" if len(levels) > 1 else LEVELS[next(iter(levels))]
    title = f"Java {level}{label} · {len(questions)} 题 · {total} 分"
    content = dict(title=title, body_text=f"请按题目要求作答，共 {len(questions)} 题，满分 {total} 分。",
                   questions=questions, assessment=plan,
                   knowledge_point_ids=list(dict.fromkeys(q["knowledge_point_ids"][0] for q in questions)),
                   source_refs=[dict(resource_version_id=source_id, content_hash=source_hash, locator="课程教材正文")])
    return content, dict(answers=answers, grading_notes="简答题和编程题由教师批阅，不自动执行代码。")
