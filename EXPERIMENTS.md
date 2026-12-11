# 实验索引

[项目首页](README.md) · [评测方法与完整结果](docs/evaluation.md) · [发展路线](ROADMAP.md)

各报告保存配置、逐次结果、token、估算费用和失败原因。2026-09-26 至 2026-10-09 的记录见[历史实验台账](docs/history/experiments-through-2026-10-09.md)。

## 阅读约定

- 历史四组实验中有 23 次求解读取了新版 xarray 源码。隔离后复验了三题，共 30 次求解，其余 27 题待复验。[访问审计](evals/reports/environment-isolation/README.md) · [复验报告](evals/reports/xarray3-isolation/README.md)
- `smoke5` 和 `verified30` 是开发集。同一题单的重复运行用来观察结果波动。
- 修复成绩按官方判卷和原始分母计算。预检、现有补丁重判和产品流程验收各有独立记录。
- 费用按实验当时的价格估算。复现时以报告中的题单、版本和配置为准。

## 基线与策略对照

| 日期 | 实验 | 范围与结论入口 |
| --- | --- | --- |
| 2026-09-26～09-29 | 初始修复、Docker、gold 预检与 smoke5 | 用于验证工具和评测流程，逐次记录见[历史台账](docs/history/experiments-through-2026-10-09.md#实验记录) |
| 2026-09-29～09-30 | 4B 固定 30 题基线 | DeepSeek 三次、GLM 一次、单次直出一次；[汇总与逐题证据](evals/reports/4b-baseline/README.md) |
| 2026-09-30 | GLM 两道 Pylint 题诊断 | 区分依赖导入与候选行为差异，人工诊断不补分；[诊断报告](evals/results/v30-glm/diagnosis.md) |
| 2026-09-30 | 剩余轮数提醒冒烟 | 检查提醒事件与完整判卷流程；[smoke5 报告](evals/results/smoke5-budget-deepseek/README.md) |
| 2026-10-01 | 4C 剩余轮数提醒对照 | 同一 30 题三次运行，记录收尾行为和解决率波动；[实验报告](evals/reports/4c-budget-reminders/README.md) |
| 2026-10-02～10-03 | 显式 `finish` 对照 | 开发集验证与三次 30 题对照；保留可选、默认关闭；[实验报告](evals/reports/4c-explicit-finish/README.md) |
| 2026-10-13～14 | xarray 三题隔离复验 | DeepSeek 基线 4/9、提醒 6/9、提醒 + finish 6/9；GLM 基线 1/3。29 份补丁实际测试，1 份空补丁保留分母；[报告与官方证据](evals/reports/xarray3-isolation/README.md) |

完整结果表及统计口径统一维护在[评测说明](docs/evaluation.md#完整结果)，逐题记录以各报告引用的原始数据为准。

## 命令策略离线检查

2026-10-19 对十遍三题轨迹中的 985 条 bash 请求离线分类，v1 得到 689 条允许、95 条拟拦截、201 条未知。复核指出 29 条有限 Git 查询可能被误拦截。[v1 离线报告](evals/reports/command-policy-offline-v1/README.md)

v2 在验证初始 Git 历史已隔离后，允许最多 10 条 HEAD 元数据查询。同批请求分类为 711 条允许、66 条拟拦截、208 条未知。[v2 对照报告](evals/reports/command-policy-offline-v2/README.md)

v3 修复 heredoc、Git 引用和目录恢复的判定，补齐轨迹缺轮次、重复和错题混入的校验。新增用例覆盖了修复项，原 985 条请求分类与 v2 一致。三轮均为离线复算。[v3 修复与复算](evals/reports/command-policy-offline-v3/README.md)

## 修复与官方判卷集成

| 日期 | 任务 | 结论与证据 |
| --- | --- | --- |
| 2026-10-05 | pytest-7205 修复 | 可见验证通过，官方判为未解决；[报告](evals/reports/repair-swebench-pytest7205-v3/README.md) |
| 2026-10-07 | pytest-7205 已有补丁重判 | 验证 `repair-judge` 的结果保存与哈希核对，未新增模型求解；[集成验收](evals/reports/repair-swebench-pytest7205-v3/README.md#官方判卷集成验收2026-10-07) |
| 2026-10-07 | pytest-7432、Flask-5014 | 两道已有开发题通过可见验证与官方判卷；[两仓库报告](evals/reports/repair-real-task-smoke2/README.md) |

可见验证、官方判卷及其失败分类分别保存。环境错误、测试未收集和补丁未解决不能仅凭日志中的一个标签互相替代。

## 产品流程验收

| 日期 | 阶段 | 验收范围 | 报告 |
| --- | --- | --- | --- |
| 2026-10-07 | API 与 worker | 接收任务、Docker 修复、独立验证、结果持久化与清理 | [worker 验收](evals/reports/task-worker-toy-smoke/README.md) |
| 2026-10-07 | M1 网页工作台 | 网页提交、结果展示、刷新与重新打开 | [网页验收](evals/reports/task-ui-toy-smoke/README.md) |
| 2026-10-08 | M2 人工审查与本地交付 | 批准准确补丁，生成独立分支并核对提交 | [本地交付验收](evals/reports/patch-review-delivery-toy-smoke/README.md) |
| 2026-10-09 | M3 公开 Issue 输入 | Flask 文档任务的来源、固定基线、修复与本地交付 | [Issue 任务验收](evals/reports/github-issue-flask6146-smoke/README.md) |
| 2026-10-09 | M4 GitHub PR 交付 | 自有示例仓库的草稿 PR、认证缺陷修复与原请求恢复 | [PR 交付验收](evals/reports/github-pr-publish-demo-smoke/README.md) |

M1 报告列出了测试覆盖缺口。M4 报告说明了运行版本的补记过程及恢复证据的范围。

## 验收配置与历史台账

| 资料 | 用途 |
| --- | --- |
| [xarray 三题隔离后复验配置](evals/profiles/xarray3-isolation/README.md) | 已完成的 10 遍配置、题单、启动校验和原计划；[归档报告](evals/reports/xarray3-isolation/README.md)另存完成状态 |
| [Flask #6146 配置](evals/profiles/github-flask-6146/README.md) | 当次固定基线、文档检查脚本及路径范围 |
| [GitHub PR 示例配置](evals/profiles/github-publish-demo/README.md) | 当次仓库、Issue、验证命令及发布操作 |
| [完整实验台账](docs/history/experiments-through-2026-10-09.md) | 原始时间顺序、长备注、环境观察和后续更正 |
| [开发历史](docs/history/development-through-2026-10-10.md) | 分阶段实现与当时的检查记录 |

配置和台账记录的是当时的分支、设备与耗时。复现前请核对当前环境和仓库状态。

## 后续记录方式

运行前固定目标、题单、实现版本、模型、预算和重试规则。每次实验使用新的运行目录，报告附上成功与失败证据并更新此索引。[后续计划](ROADMAP.md)
