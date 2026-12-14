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
