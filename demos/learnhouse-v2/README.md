# 教育智能体 V2.1：阶段集成 Demo

2026-11-26：本分支已集成资源生成、动态画像和推荐三份提交，并修复阶段接入的阻断问题。**本轮范围、页面/API、权限和下周计划见 [V2.1 交付说明](deliverables/06-integration-v21/README.md)**；产品需求差异见 [V2.1 产品补充说明](deliverables/06-integration-v21/product-delta.md)。下文 2026-11-20 的验收描述属于 V2 历史基线，不能视为本次新版本已重新完成数据库/浏览器全链验收。

教师和管理员新增“本版功能”入口，可以查看三组合成事件的规则预览。研究库与页面已合入同一源码版本；真实学习事件驱动画像、画像入库、自动推荐任务和教学质量评估仍待下一轮接通。模型生成按课程配置开放，合成与真实来源严格区分。

**必须保留整个仓库目录**：页面与 API 在本目录，研究模块 `profiling/`、`recommendation/`、`generation/` 和 `config/` 在仓库根目录。V2.1 不可仅复制本目录或使用旧 V2 单目录源码包；请下载完整功能分支，或使用 `scripts/package_v21.py` 打包已提交的完整仓库。

新工作树没有初始化数据库或复制私有账号。首次运行按 [RUN_LOCAL.md](RUN_LOCAL.md) 准备独立环境；不要对已有 Demo 数据库重复初始化。

## 教师按教材组题

在教师端进入课程的练习准备页，选择「自定义练习」或「自定义试卷」。选好教材版本和知识点后，设置整份难度及各题型的题数、每题分值。数量填 0 可排除该题型。最多 20 题，每题 1 至 100 整分，题数不得少于所选知识点数。默认试卷由 4 道单选、4 道判断、2 道简答和 1 道编程组成，共 100 分，调整后按实际分值合计。

- 离线组题使用[第 5 章改编教材](deliverables/03-demo/java-conditionals-teaching-text.md)中的原文和 Java 条件分支、布尔表达式模板。教材缺少所需原文时会提示重新选择。相同设置可重复得到相同题组。
- 已启用模型的课程可选配套练习后自定义组题。调用前须确认预算。整份题组共用一次首稿、独立六维审核及最多一次修订。题量较大时可能超过模型输出上限，未通过校验的结果不会作为完整题组导入。
- 教师在资源详情逐题查看知识点、教材摘录及正文位置，在「教材依据」核对完整版本。依次完成内容检查、教师审核、班级发布和作业布置。试卷沿用作业流程，不提供独立考试计时。学生在「我的作业」保存和提交答案，含主观题的题组由教师批阅，Java 只接收文本。
- 接口沿用 `generation-runs`，选填 `assessment`，字段见 `business_schema.json` 中的 `AssessmentPlan`。旧请求保持原行为。仅在独立测试库运行 `scripts/test_mixed_assessments.py`，该脚本会新增演示作业和模拟提交。

### Luna 混合题组实测

[2026 年 12 月 16 日的教师复核样例](deliverables/03-demo/java-mixed-assessments-luna-20261216.json)包含 4 题 20 分练习和 11 题 100 分试卷。每组的 `candidate` 保存题稿、参考答案和解析，`source_map` 按题号列出分值、章节与教材原文，`review` 保存六维审核结果。文件含答案，只供教师和开发者复核。

两份原始生成任务均在校验阶段停止。练习经教材标点核对后另行送审，六项通过。试卷由助手补齐选项、整理并根据初审修订，复审五项通过，特定学生适配性不确定。合计 7 次请求，模型返回用量共 32,771 tokens。题稿未发布，未运行参考程序。后续完善了单选题提示和教材标点定位，尚未用新提示重新付费验证。

在已配置的本地 V2 中，使用原版第 5 章中文教材的资源版本 ID 导入两份草稿。命令在本目录运行，密码由终端交互读取。省略 `--execute` 可预览。

```bash
python scripts/import_luna_assessments.py --course-id <课程ID> --source-version <教材版本UUID> --email <教师邮箱> --execute
```

导入复用离线组题入口，固定读取仓库内的 Luna 整理稿，校验教材、组题配置和审核对应的题稿哈希。课程须有 `java.condition`。两份资源标题均以「Luna ·」开头，教师可在评分说明中查看整理经过及六维审核意见。同名资源存在时停止，已创建的草稿会保留。各环境仍须独立审核、发布和布置。

## V2 历史基线说明

2026-11-20。承接阶段一底座验证与阶段二数据/接口设计，本轮已在真实 LearnHouse 固定源码上实现学生、教师和管理后台。使用真实 Cookie 登录和 PostgreSQL 读写，完成发布、布置、作答、评分、更正与复核链路。

**首先阅读 [本地运行说明](RUN_LOCAL.md)**。当前工作区运行 `python scripts/local_demo.py start`，访问 `http://localhost:3300/education/login`。五个角色账号的随机密码仅保存在本机 `.runtime/demo-accounts.local.json`，不会随源码包分发。

## 阶段交付

| 阶段 | 本次状态 | 交付物 |
|---|---|---|
| 1. 底座验证 | 上轮已完成，保留历史报告 | `deliverables/01-foundation` |
| 2. 数据与接口设计 | 上轮已完成，设计基线保持；本轮差异单独登记 | `deliverables/02-design` |
| 3. 本地 Demo 实现 | 本轮交付教学闭环源码和使用说明 | `upstream/learnhouse`、`scripts`、`deliverables/03-demo` |
| 4. 当前实现集成验收 | 本轮交付真实接口和浏览器记录；范围详见报告 | `deliverables/05-demo-acceptance` |
| 5. 研究模型接入及效果验证 | 尚未实施 | 下一阶段独立交付，不把规则模板包装为研究成果 |

## 工程导航

- `upstream/learnhouse/apps/web/components/education`：三端界面与同源 API 客户端。
- `upstream/learnhouse/apps/web/app/education`：Demo 页面入口。
- `upstream/learnhouse/apps/api/src/education`：身份授权、业务、策略、笔记和管理 API。
- `scripts/seed_v2_demo.py`：合成演示数据与随机账号初始化。
- `scripts/local_demo.py`：本地启动、检查、停止与账号定位。
- `integration`：上轮研究适配器，仍独立于本版 Web；尚未调用真实模型。
- `deliverables/03-demo/actual-contract-delta.md`：设计 API 与当前实现的响应扩展及范围差异。
- `THIRD_PARTY_NOTICES.md` 和上游 LICENSE：来源、许可和改动范围。

上轮阶段1–2报告是当时的历史状态，出现“尚未实现”的描述按归档理解；本次实现状态以阶段3/4最新报告与源码为准。上轮原始zip保留不覆盖。

## 边界

本版是本地业务 Demo，预置两门课程，新增课程、文件解析、正式知识图谱、RAG问答、模型生成/批阅、动态研究画像与正式推荐尚未实现或未接通。确定性成绩统计不是知识掌握概率，截止时间规则排序不是研究推荐效果。所有数据明确为演示来源。

本目录包含修改后的 LearnHouse 社区源码，未包含企业组件、node_modules、数据库、密钥和运行环境；另一台机器需按运行说明准备环境。当前Linux环境已实际验收，Windows/WSL2、macOS和Docker新机部署未验证。源码上传不等于在线网站发布。

2026-11-22 仓库整理：本目录由已验收的本地源码包整理为可跟踪的 Git 源码，保留来源与许可；原有研究实现位于仓库根目录。`integration` 仍按独立研究仓库路径设计，接入根目录研究代码属于下一阶段，不因目录合并自动启用模型。

原始交付包为 `教育智能体V2_本地Demo源码与交付包_2026-11-20.zip`，SHA256 为 `200db8634b3877f7e4a2c007d35520bfdfab562e7b45c1c8c17fa59cdbf1139c`。Git 副本省略原包中的 20 份 `.log` 安装、启动和验证日志；结构化验收结果及报告仍保留。`FILE_MANIFEST.json` 已按本目录实际跟踪的文件重新生成，包含此次 README 与忽略规则调整；`SOURCE_CHANGES.json` 继续记录固定版 LearnHouse 的源码变更。
