"""Teacher-defined course assessments. Scores and source locations are server-owned."""

TYPES = ("single_choice", "boolean", "short_answer", "code_text")
LEVELS = {"foundation": "基础", "standard": "标准", "challenge": "挑战"}


def slots(plan):
    if (not isinstance(plan, dict) or set(plan) != {"kind", "difficulty", "sections"}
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
    return result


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
    prompts = set()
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
        if prompt in prompts:
            raise ValueError("题目重复")
        prompts.add(prompt)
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
    for number, (item, (kind, points)) in enumerate(zip(items, slots(plan)), 1):
        key = f"q{number}"
        quote = source_quote(item["quote"], text)
        start = text.index(quote)
        end = start + len(quote)
        locator = f"正文第 {start+1}–{end} 字符 · {quote}"
        questions.append(dict(item_id=key, type=kind, prompt=item["prompt"], maximum_score=points,
                              language="java" if kind == "code_text" else "plain_text",
                              knowledge_point_ids=[targets[item["concept"]]], source_locator=locator,
                              **({"choices": item["choices"]} if kind == "single_choice" else {})))
        answers.append(dict(item_id=key, value=item["answer"], rationale=item["rationale"]))
    total = sum(q["maximum_score"] for q in questions)
    label = "试卷" if plan["kind"] == "exam" else "练习"
    title = f"Java {LEVELS[plan['difficulty']]}{label} · {len(items)} 题 · {total} 分"
    content = dict(title=title, body_text=f"请按题目要求作答，共 {len(items)} 题，满分 {total} 分。",
                   questions=questions, assessment=plan,
                   knowledge_point_ids=list(dict.fromkeys(q["knowledge_point_ids"][0] for q in questions)),
                   source_refs=[dict(resource_version_id=source_id, content_hash=source_hash, locator="课程教材正文")])
    return content, dict(answers=answers, grading_notes="简答题和编程题由教师批阅，不自动执行代码。")
