# Java 演示课的画像、推荐与两轮反馈

2026 年 12 月 14 日集成。易杨稀负责 Java 作答与生效评分生成画像，盛瑞轩负责读取画像、匹配已布置的练习和检查入口。联合验收使用乐磊钧整理的 Think Java 第 5 章练习，并单独用同难度题核对前后变化。

## 演示步骤

1. 在同一门 Java 课中，教师审核并向同一班发布、布置两组练习。推荐只在该学生当下可作答的练习中选择。只导入草稿不会产生推荐。
2. 学生提交初测。教师逐题填写分数并使评分生效。保存草稿、只有作答、只创建待确认评分时都不会生成新画像。
3. 学生打开「学习状态与建议」，从建议进入同知识点的后续练习。教师可在学生详情中核对问题所在题目、推荐依据和画像版本。
4. 教师批阅第二次提交，在「最近两次作答」查看两轮反馈。先前的成绩复核只会替换对应轮次的分数。两份不同题组缺少同难度或同量规依据时，页面说明不可比较。
5. 更改初测评分，再看当前版本。当前问题仍存在时，新推荐可以继续打开。较新的作答已解决问题时，改旧分不会让它重新出现。

## 运行边界

下列示例在 WSL 的本地演示环境中使用。示例课程编号为 1，需要与本机演示班对应。私有目录须在仓库及静态资源目录之外。已有数据库不需要重置。

```bash
umask 077
export EA_PROFILING_FIXTURE_COURSE_ID=1
export EA_PROFILING_STORAGE_DIR="$HOME/.local/state/education-v2-profiling"
export EA_RECOMMENDATION_INPUT_STORE="$HOME/.local/state/education-v2-demo/inputs"
export EA_RECOMMENDATION_STORE="$HOME/.local/state/education-v2-demo/recommendations"
export EA_DEMO_PROFILE_AUTORUN=1
export EA_RECOMMENDATION_AUTO=0
python3 scripts/local_demo.py start
```

- 只有指定课程的 demo 来源作答使用离线响应。评分提交后，程序消费本次画像事件，并调用 B 推荐的校验、导入和题库匹配流程。任务预算和支出均为 0。页面标注离线演示，结果标记为 simulated。离线响应只检查有限的 Java 条件边界，不运行学生程序，不能用于正式判断学生能力。
- 未启用画像、作答类型不支持或校验失败时，保留生效评分和课程统计。统计模式可以提供按分题得分匹配的课程复习建议。画像已生成且推荐还未导入时，可按最近一次明确的观察匹配同知识点练习，页面区分课程规则与已导入的研究推荐。
- 真实画像调用须另行明确开启 EA_PROFILING_ENABLE_PAID 和独立的 EA_PROFILING_ENV_FILE，仅接受 real 来源。模型出题的凭据不会自动用于分析学生代码。正式推荐按既有的授权、预算和 scripts/run_recommendation_worker.py --follow-profiles 流程运行。请勿对同一演示课同时启用自动离线消费与付费监听。
- 只为后续生效的评分生成新版本。已有成绩、历史画像和旧任务不会批量重放。默认使用最近五次受支持的同来源作答，超出窗口或改分时按有效记录重建，教师两轮反馈独立按提交时间查询。

## 交接与权限

评分事务按机构、课程和学生串行处理。每份提交、每个关联知识点各有可追溯的生效评分证据。多知识点提交会按知识点分别绑定证据。汇总中保留正向、待核对和未知的观察。仅凭总分无法把某个错误归因到具体知识点。

画像版本保存前版编号、触发成绩、证据清单、观察和汇总。私有目录中的完整画像和知识点目录按 SHA-256 保存。recommendation.profile_ready 携带当前版本及两份摘要。登记、执行、导入与打开练习时复核相关权限和版本。旧入口不会转用另一名学生或另一版画像的依据。

教师查看依据需要同时拥有相关班级的 profile.read 和 evidence.read。学生响应不包含证据清单、内部快照、模型观察或教师推荐追踪。learning_progress 按作答时间保留每个知识点最近两轮，状态为 comparable、not_comparable 或 insufficient。recommendation_trace 只在授权教师能核对当前引用时返回。

## 复验

从 demos/learnhouse-v2 目录运行。使用项目测试依赖和临时 PostgreSQL，测试无须模型密钥。

```bash
python -B -m unittest discover -s integration/tests -p 'test_profiling_runner.py'
python -B -m unittest discover -s integration/tests -p 'test_online_profile_recommendation.py'
python -B -m unittest discover -s integration/tests -p 'test_learning_progress.py'
```

| 合成样例 | 应观察到的结果 |
| --- | --- |
| 及格线 60 被写成小于等于 60 时不及格，初测 150/300 | 指出需要复核 60 分的分支，选择条件与分支练习，排除更早截止的无关题 |
| 修改初测为 155/300，边界问题仍在 | 新证据替换旧证据，仍只有一轮作答，当前推荐可打开 |
| 后测 300/300，再改初测为 160/300 | 当前版本不再推荐已解决的问题，两次作答均保留 |
| 只多输出空格，299/300 | 无法定位条件错误，保留未知，不给出该薄弱点 |
| 同难度单题从 60/100 到 100/100 | 教师可见关联题得分上升，复核初测后按最新分数重新计算 |

这些记录用于核对软件行为，未测量真实教学效果。


---

## 本周升级补充协议（V2.2）：混合题型 · DeepSeek 双层错误分类 · 五维动态画像与差异化推荐契约

> **对齐基线**：`dfe4e86`（在保留上方全部运行边界、角色权限隔离与 `recommendation_input` 内容寻址快照协议的基础上，向后兼容扩展以下结构化字段，供研究二与研究三联调混合题型、同类题三轴匹配与 A/B/C 差异化推荐）。

### 1. 三方公共基础枚举（A 出题 ↔ B 画像 ↔ C 推荐）
1. **题型编码（`question_type`）**：
   * 必选支持：`single_choice`（单选题，自动批阅）、`boolean`（判断题，自动批阅）、`short_answer`（简答题，教师批阅）、`code_text`（编程题，教师批阅）；
   * 扩展兼容：`multiple_choice`（多选题，自动批阅）、`fill_in_blank`（填空题，标准答案匹配与教师复核）。
2. **题目难度归一化（`source_difficulty`）**：
   * 统一归一化为 `'basic'`（兼容 `foundation` / `基础`）、`'medium'`（兼容 `standard` / `中等`）、`'hard'`（兼容 `challenge` / `困难`）、`'unspecified'`（未标注）。
3. **练习与试卷隔离（`resource_purpose`）**：
   * `'practice'`（练习，审核后可进入推荐题库）与 `'exam'`（试卷，默认与推荐题库隔离，但批阅生效后的学生分题作答可正常作为画像证据）。

### 2. 双层错误类型分类枚举（支撑“近期错误分析”与“同错误类型匹配”）
画像分析结合**小题作答内容、错误选项、分题得分（`item_scores`）与教师评语**，禁止仅凭总分扣分判薄弱：
* **第一层错误根因大类（`error_category`）**：
  * `knowledge_misunderstanding`（**知识理解错误**）：分支控制流理解错误、概念命题偏差、简答核心评分要点缺失；
  * `careless_mistake`（**粗心失误**）：主体思路正确，但遗漏临界边界等号（`>=` 写为 `>`）或审题看错常数/方向；
  * `format_or_syntax`（**格式与语法错误**）：算法逻辑正确，仅输出大小写/空格提示格式不符或表层语法标点遗漏；
  * `insufficient_evidence`（**当前证据不足**）：仅有扣分而缺乏作答特征或评语支撑，保持 `Unknown`；
  * `none`（**无错误**）：本题表现正确（`Good`）。
* **第二层具体错误子类型（`error_subtype`）**：
  * `branch_logic_error`（条件分支理解错误）
  * `boundary_omission`（边界条件遗漏）
  * `concept_misconception`（基础概念理解偏差）
  * `incomplete_key_point`（简答评分要点缺失）
  * `output_format_error`（输出格式错误）
  * `syntax_error`（语法错误）
  * `misread_prompt`（审题错误）
  * `insufficient_evidence`（当前证据不足）

### 3. 小题级暴露问题扩展字段（`exposed_issues[]`）
在授权教师端 `learning-state.exposed_issues` 以及冻结给推荐 Worker 的 `recommendation_input` 画像快照 `profile.exposed_issues` 中，每条问题在保留 `evidence_id`、`submission_id`、`knowledge_point_id`、`concept_code`、`issue_description`、`effective_grade` 的基础上，新增：
* `item_id`：具体出错小题编号（如 `"q1"`、`"q4"`）；
* `question_type`：源题型编码（如 `"code_text"`、`"single_choice"`、`"boolean"`、`"short_answer"`）；
* `source_difficulty`：源题难度（`"basic" | "medium" | "hard" | "unspecified"`）；
* `error_category` & `error_subtype`：双层错误枚举码（支撑研究三区分**同知识点、同错误类型、同题型/跨题型阶梯**三种匹配关系）；
* `item_grade`：`{"score": 15.0, "max_score": 25.0, "teacher_feedback": "..."}`；
* `evidence_quote`：具体错选项、代码片段或评语依据摘录。

### 4. 五维动态画像 + 情绪动机主动反馈结构（`profile_dimensions`）
在授权教师端 `learning-state.profile_dimensions` 与推荐冻结快照 `profile.profile_dimensions` 中提供以下结构（学生端仅返回不含 `evidence_id` 与内部观察的定性学习小结 `student_profile_overview`）：
1. **`knowledge_mastery`（知识掌握）**：按知识点输出 `state`、`mastery_tier`（`weak_foundation` / `needs_consolidation` / `stable_basic` / `insufficient_data`）、`by_question_type`、`by_difficulty`、`evaluation` 与 `evidence_ids`。
2. **`error_patterns`（错误特征）**：输出 `by_category` 三分类统计与 `dominant_subtypes` 高频错误子类型排行（附 `evidence_ids`）。
3. **`learning_behavior`（学习行为）**：聚合客观作答轮次 `submission_count`、重交/巩固次数、草稿修改保存次数 `total_draft_saves` / `recent_draft_saves`、复核次数与总结。
4. **`short_term_state`（短期状态）**：最近一次/两次提交的即时得分、暴露的 `recent_error_subtypes` 与焦点知识点。
5. **`long_term_performance`（长期表现）**：跨轮趋势 `overall_trend`（`improving` / `persistent_error` / `stable_good` / `regressing` / `first_round`）与**两轮前后变化对比 `version_diff_summary`**。
6. **`affect_and_motivation`（情绪与学习动机）**：通过新增接口 `POST /api/v1/education/courses/{course_id}/self-reports` 采集学生本人主动打卡（落库 `ea.evidence_event`，`source_type='observation'`, `judgment_source='self_report'`，支持 `/evidence/{id}/content` 回查）；**无学生主动打卡时固定保持 `status: "unknown"`，绝不根据成绩推断情绪**。

### 5. 学生 A / B / C 差异化推荐分流对照表
| 虚拟学生 | 画像特征信号（`profile_dimensions` + `exposed_issues`） | 推荐系统预期匹配策略 |
| :--- | :--- | :--- |
| **学生 A（基础概念薄弱）** | `mastery_tier == "weak_foundation"`，`by_category.knowledge_misunderstanding >= 1`（如 `concept_misconception` / `branch_logic_error`） | 优先推荐 `basic` 难度的基础判断题（`boolean`）、单选题（`single_choice`） |
| **学生 B（边界条件易错）** | `mastery_tier == "needs_consolidation"`，客观基础题正确，近期错误命中 `boundary_omission`（`careless_mistake`） | 推荐针对性边界辨析与编程练习（或按判断→选择→新场景编程阶梯排序） |
| **学生 C（多次正确完成基础题）** | `mastery_tier == "stable_basic"`，`overall_trend == "stable_good"`，`exposed_issues == []` | 推荐进阶综合练习（`medium`/`hard`）或明确提示基础稳定暂不需补救推荐 |
