"""Offline drafts for the Java conditionals teaching text. No Java execution."""

from generation.assessment import item_plan

_RELATION = "关系表达式比较两个兼容的值，结果是 boolean 类型的 true 或 false。Java 使用 ==、!=、>、<、>= 和 <=。"
_LOGIC = "&& 表示两个条件都为真时结果为真；|| 表示至少一个条件为真时结果为真；! 取反。"
_BRANCH = "条件为 true 时执行对应代码块；有 else 时，条件为 false 执行 else 代码块，两个分支只执行其中一个。"
_CHAIN = "if / else if / else 可以依次检查多个条件，选取第一个成立的分支；前面的条件已成立时，后续分支不再判断。"

# Java predicate, specification, two boundary probes, expected values.
_RULES = (
    ("x >= y", "x 不小于 y", ((3, 3), (2, 3)), (True, False)),
    ("x != y", "x 与 y 不相等", ((0, 0), (0, -1)), (False, True)),
    ("x < 0", "x 为负数", ((0, 1), (-1, 1)), (False, True)),
    ("x == -y", "x 与 y 互为相反数（含两个零）", ((0, 0), (-3, 3)), (True, True)),
    ("x <= 0 && y <= 0", "x 和 y 均不为正", ((0, -1), (0, 1)), (True, False)),
    ("x == 0 || y == 0", "至少一个数为零", ((-1, 2), (1, 0)), (False, True)),
    ("x > 0 && x < y", "x 严格介于 0 和 y 之间且 y 为正", ((1, 1), (0, 2)), (False, False)),
    ("x < 0 || x > y", "x 为负数或大于 y", ((0, 0), (1, 0)), (False, True)),
    ("x % 2 == 0", "x 为偶数", ((-2, 3), (-1, 3)), (True, False)),
    ("x + y > 0", "两数之和为正", ((-1, 1), (-2, 1)), (False, False)),
    ("x * y < 0", "两数一正一负", ((0, -1), (1, -1)), (False, True)),
    ("x * x <= y", "x 的平方不超过 y", ((-2, 4), (2, 5)), (True, True)),
    ("y != 0 && x % y == 0", "y 非零且 x 能被 y 整除", ((1, 0), (0, 2)), (False, True)),
    ("(x == 0) != (y == 0)", "恰有一个数为零", ((0, 1), (0, 0)), (True, False)),
    ("x >= -y && x <= y", "x 同时不小于 -y 且不大于 y", ((0, -1), (-2, 2)), (False, True)),
    ("x > y && y > 0", "x 大于 y 且 y 为正", ((2, 0), (2, 2)), (False, False)),
    ("(x - y) % 2 == 0", "两数奇偶性相同", ((-1, 1), (0, 1)), (True, False)),
    ("x * x > y * y", "x 的绝对值大于 y 的绝对值", ((-2, 1), (-1, 1)), (True, False)),
    ("x == y || x + y == 1", "两数相等或和为 1", ((0, 1), (1, 1)), (True, True)),
    ("!(x < y && y < 0)", "不满足 x 小于 y 且 y 为负这一组合条件", ((-2, -1), (-1, 0)), (False, True)),
)


def _draft(concept, level, index, item_type):
    expression, meaning, probes, results = _RULES[index]
    branch = concept == "java.condition"
    params = "int x, int y"
    inputs = [f"{x}, {y}" for x, y in probes]
    quote = _LOGIC if "&&" in expression or "||" in expression else _RELATION
    if level != "foundation":
        params += ", boolean active"
        flags = (True, False) if index % 4 < 2 else (False, True)
        inputs = [f"{args}, {str(flag).lower()}" for args, flag in zip(inputs, flags)]
        if not branch:
            quote = _LOGIC
            if level == "standard":
                expression = f"active && ({expression})"
                meaning = f"active 为真且满足“{meaning}”"
                results = [a and b for a, b in zip(flags, results)]
            else:
                expression = f"!(active && ({expression}))"
                meaning = f"“active 为真且满足‘{meaning}’”这一整体条件不成立"
                results = [not (a and b) for a, b in zip(flags, results)]

    if branch:
        quote = _BRANCH if level == "foundation" else _CHAIN
        signature = f"static int classify({params})"
        body = f"if ({expression}) {{ return 1; }}"
        rule = f"若{meaning}则返回 1"
        values = [1 if flag else 0 for flag in results]
        if level == "standard":
            body += " else if (active) { return 2; }"
            rule += "，否则若 active 为真则返回 2"
            values = [1 if value else (2 if flag else 0) for value, flag in zip(results, flags)]
        elif level == "challenge":
            body = "if (!active && x != y) { return -1; } else " + body
            rule = f"优先在 active 为假且两数不等时返回 -1，否则{rule}"
            for i, ((x, y), active) in enumerate(zip(probes, flags)):
                if not active and x != y:
                    values[i] = -1
        body += " else { return 0; }"
        rule += "，其余情况返回 0。"
        alternatives = [0 if v == 1 else 1 for v in values]
    else:
        signature = f"static boolean check({params})"
        body = f"return {expression};"
        rule = f"当且仅当{meaning}时返回 true。"
        values = [str(v).lower() for v in results]
        alternatives = [str(not v).lower() for v in results]

    code = f"{signature} {{ {body} }}"
    context = "Java 方法的整数参数均在 [-100, 100] 内。"
    examples = f"({inputs[0]}) 和 ({inputs[1]})"
    pair = f"{values[0]}、{values[1]}"
    rationale = f"{rule}两组参数 {examples} 对应的返回值依次为 {pair}。"
    item = {"type": item_type, "concept": concept, "quote": quote, "rationale": rationale}
    if item_type == "code_text":
        prompt = f"{context}请实现方法 {signature}。{rule}只需提交方法代码。"
        answer = code
    else:
        prompt = f"{context}\n{code}\n依次传入 {examples}。"
        if item_type == "single_choice":
            prompt += "哪一项按顺序列出了两次返回值？"
            labels = [pair, f"{values[0]}、{alternatives[1]}",
                      f"{alternatives[0]}、{values[1]}", f"{alternatives[0]}、{alternatives[1]}"]
            position = (index * 3 + index // 4 + 1) % 4
            item["choices"] = [{"key": key, "label": labels[i - position]}
                               for i, key in enumerate("ABCD")]
            answer = "ABCD"[position]
        elif item_type == "boolean":
            answer = index % 4 in (0, 3)
            claim = pair if answer else f"{alternatives[0]}、{values[1]}"
            prompt += f"判断下列说法是否正确：两次返回值依次为 {claim}。"
        else:
            prompt += "写出两次返回值，并解释判断过程。"
            answer = rationale
    return {**item, "prompt": prompt, "answer": answer}


def build_templates(plan, targets, text):
    """Build ordered drafts from an already validated assessment plan."""
    if not targets or set(targets) - {"java.boolean", "java.condition"}:
        raise ValueError("离线模板仅支持 Java 布尔表达式与条件分支。")
    concepts = sorted(targets)
    items = []
    for index, spec in enumerate(item_plan(plan)):
        concept = concepts[index % len(concepts)]
        item = _draft(concept, spec["difficulty"], index, spec["type"])
        if not isinstance(text, str) or item["quote"] not in text:
            raise ValueError("资料中缺少对应的教材原文，请选择 Java 条件与逻辑课程资料。")
        items.append(item)
    return items
