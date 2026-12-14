# 评测与验收

[项目首页](../README.md) · [实验索引](../EXPERIMENTS.md) · [使用指南](usage.md)

本文说明评测范围、运行入口、结果判读和已完成的对照结果。逐次运行与产品验收通过实验索引访问，历史报告保留原始版本和证据。

## 目录

- [范围与口径](#范围与口径)
- [运行准备](#运行准备)
- [云端题单](#云端题单)
- [批量评测](#批量评测)
- [单题修复与独立判卷](#单题修复与独立判卷)
- [预算与结束方式](#预算与结束方式)
- [结果读取与复算](#结果读取与复算)
- [完整结果](#完整结果)
- [产品流程验收](#产品流程验收)

## 范围与口径

| 类型 | 用途 | 结果边界 |
| --- | --- | --- |
| gold 预检 | 用标准答案检查题目环境和判卷流程 | 不计作 Agent 修复成绩 |
| `smoke5` | 开发与功能冒烟 | 已用于设计和调试，不作为泛化成绩 |
| `verified30` | 固定 30 题的基线和策略对照 | 同一题单重复运行；已用于失败分析，不是新留出集 |
| `xarray3-isolation` | 隔离后重跑三道已发现污染访问的题目 | 十遍共 30 次求解，只有 3 道不同题；其余 27 题未重跑 |
| 产品流程验收 | 核对网页、worker、审查和交付 | 独立于 SWE-bench 修复能力统计 |
| `dev100` | 分层 100 题上的迭代，以及命令策略 off / enforce 配对 | 含已用过的 94 题，首轮产出 56 题有效配对 |
| `test400` | 与 dev100 不相交的 400 题 | 尚未运行，留作基线与最终对照 |

`verified30` 覆盖 6 个仓库、每仓库 5 题，历史 gold 校验为 30/30。正式对照保留请求失败、空补丁和未解决题目；人工诊断不补分。新评估需在运行前固定题单、分母、模型、实现版本和重试规则，不根据模型结果事后换题。

模型只接收题面与允许访问的仓库环境，不向其提供 hints、测试补丁或标准答案；官方判卷反馈不回填本次修复循环。单次直出基线只接收题面，因此与工具 Agent 的差异包含源码访问、工具执行和多轮反馈的共同影响。

## 运行准备

新的 SWE-bench 求解会先遮蔽包缓存、收敛 Git 历史并检查源码副本与导入位置；失败时不调用模型。批量结果中预检失败保持未判卷，完整解决率留空。先使用 `agent preflight-swebench` 完成不调用模型的环境验收，操作及已验证范围见[隔离预检说明](../evals/reports/environment-isolation/README.md#不调用模型的单题预检)。

当前策略为 `swebench-isolation-v3`。探针兼容 Python 3.5 和 3.6，按仓库检查测试入口，仍检查目标模块的导入来源和源码副本。仓库内明确命名的未跟踪判卷材料即使被 Git 忽略也会被检出。`dev100` 首轮用的是 v2，2026-10-13～14 的十遍复验按 v1 归档。策略或探针变化后使用新运行编号，已归档的结果和冻结哈希继续用于复算。

以下 patchloop 命令在项目根目录执行。评测需要模型凭证、Docker、题目镜像与官方 harness。评测依赖组固定了预检支持的 harness 版本。

```bash
uv sync --locked --extra evaluation
```

harness 工作目录按显式 `--harness-dir`、`SWEBENCH_WORKDIR`、默认 `~/code/swebench-work` 选择。需要本地构建镜像时，在该目录准备 `swe-bench-tasks` 任务仓库，并在 **harness 工作目录**执行 gold 预检，例如：

```bash
uv run --project /path/to/patchloop --locked --extra evaluation swebench eval verified --gold \
  -i pytest-dev__pytest-7205 \
  --run-id gold-preflight \
  --task-repo ./swe-bench-tasks -j 1
```

架构、依赖及构建并发按实际机器核对。旧的 Apple Silicon、Rosetta、磁盘容量和构建耗时观察保存在[历史环境备忘](history/experiments-through-2026-10-09.md#环境备忘)，不是所有环境的固定要求。

题单由 `agent subset` 按随机种子、难度分层与仓库上限生成。已有题单应直接使用；下面将历史生成参数输出到新文件，避免覆盖冻结题单：

```bash
uv run agent subset -o evals/subsets/verified30-reproduced.txt \
  --size 30 --seed 20260929 --cap 7 -x evals/subsets/smoke5.txt
```

数据集 revision 变化仍可能影响重建结果，应核对 ID、数据哈希和原记录。需要泛化评估时另行选题，并排除已参与设计或分析的问题。

## 云端题单

`evals/splits/dev100.txt` 和 `evals/splits/test400.txt` 从同一份 Verified 500 题索引划出，种子 `20261212`。`pallets__flask-6146` 只做过产品冒烟，不在这两张表里。划分校验只读已提交的索引，不读取标准答案：

```bash
python3 evals/cloud/split_dev100_test400.py --check
```

预检、分波跑批、归档和配对统计的操作见[云端评测](cloud-eval.md)。本机干跑不构建镜像、不调用模型：

```bash
bash evals/cloud/pipeline.sh --list evals/splits/dev100.txt --budget-cny 30 --workers 1
```

x86_64 Linux 主机在求解实现和这套脚本处于同一检出时执行：

```bash
bash evals/cloud/pipeline.sh --list evals/splits/dev100.txt --budget-cny 30 --workers 4 --execute
```

探针文件变化后使用新的 run-id。`xarray3-isolation` 的计划绑定了当时的探针哈希，不能原样重跑，已归档的数字也不改写。

## 批量评测

Agent 修复及官方判卷：

```bash
uv run --locked --extra evaluation agent eval -r smoke-deepseek-new \
  -f evals/subsets/smoke5.txt -p deepseek
```

同题单的单次直出对照：

```bash
uv run --locked --extra evaluation agent eval -r smoke-single-shot-new \
  -f evals/subsets/smoke5.txt -p deepseek --mode single-shot
```

开启轮数提醒的对照配置：

```bash
uv run --locked --extra evaluation agent eval -r v30-budget-new \
  -f evals/subsets/verified30.txt -p deepseek \
  --workers 2 --memory 3g --budget-reminders
```

每次新实验使用新的 run-id，并保持需要比较的其他条件一致。macOS 可在命令前加 `caffeinate -i` 防止闲置睡眠。两题并发和内存参数来自历史配置，应根据机器资源调整并记录。

同一 run-id 再次运行会跳过已保存预测记录的题目，包括空补丁和请求失败。需要重新求解时使用新 run-id；不要通过删除旧结果改变正式分母。保存的 `run_config.json` 必须与继续运行的配置相符，缺少配置记录的旧运行也需使用新编号。

## 单题修复与独立判卷

`agent repair-swebench` 在题目镜像 `/testbed` 中修复，再使用新容器执行可见验证；加 `--judge` 后将已保存补丁交给官方 harness。镜像需提前准备，此入口不会通过 `--task-repo` 重建镜像。

下面是 pytest-7205 的题面复现示例，不引用官方隐藏测试名称：

```bash
PATCHLOOP_VERIFY_CMD=$(cat <<'PROFILE'
set -e
cat > /tmp/test_bw_issue.py <<'PYTEST'
import pytest

@pytest.mark.parametrize("data", [b"Hello World"])
def test_data(data):
    pass
PYTEST
python -bb -m pytest --setup-show -q /tmp/test_bw_issue.py
PROFILE
)

docker info >/dev/null && uv run --locked --extra evaluation agent repair-swebench \
  --instance pytest-dev__pytest-7205 \
  --verify "$PATCHLOOP_VERIFY_CMD" \
  --provider deepseek --budget-reminders --judge \
  --artifacts /tmp/patchloop-repair-runs/pytest-7205-new-attempt
```

每次新修复使用空的产物目录。已有目录会被拒绝；可见复现覆盖范围不等于官方测试范围，历史上该题存在可见通过但官方未解决的候选，见[单题报告](../evals/reports/repair-swebench-pytest7205-v3/README.md)。

仅对上述已保存补丁判卷，不重新调用模型或运行可见验证：

```bash
uv run --locked --extra evaluation agent repair-judge \
  --artifacts /tmp/patchloop-repair-runs/pytest-7205-new-attempt/pytest-dev__pytest-7205
```

`repair-judge` 接收具体题目目录，`repair-swebench` 接收其父目录。前者的 `--timeout`、后者的 `--judge-timeout` 设置官方单题测试超时，默认 1800 秒，不是下载和启动全过程的时限。只判卷需要 Docker 与 harness，不要求模型密钥；可使用 `.env` 中的 `HF_TOKEN`。

## 预算与结束方式

| 选项 | 行为 | 默认值与适用范围 |
| --- | --- | --- |
| `--budget-reminders` | 剩余 20、5 次模型请求时提醒，保留工具调用与结果配对 | `agent run`、`agent eval`、`agent repair` 默认关闭；`repair-swebench` 默认开启 |
| `--explicit-finish` | 要求模型单独调用 `finish(summary)` 主动结束 | 默认关闭；批量评测仅适用于 agent 模式 |
| `--command-policy off\|audit\|enforce` | 关闭、只记录判定、或拒绝明确命中的整条 bash 请求 | 默认 `off`；仅 `agent eval` 的 agent 模式支持启用 |

任务 API 的 `execution.budget_reminders` 默认开启，与上述部分 CLI 不同，见 [API 执行配置](api.md#执行配置与路径策略)。

提醒不增加预算或强制结束。40 轮预算对应第 21、36 次请求前；多个工具调用仍算一轮。阈值须在已消耗至少一轮后达到：20 轮预算仅在第 16 轮提醒，5 轮及以下不提醒。事件在请求发出前写入轨迹，包含触发轮次和剩余数。

显式结束要求非空 `summary`，且该次回复只调用 `finish`。参数错误或与其他工具同轮调用时拒绝结束，并将结果回填；纯文字回复会提示继续调用 `finish`。仍受轮数上限约束，结束声明不保证补丁正确或非空。`finish_required` 记录后续提示，`stop_reason` 区分自然结束、显式结束、预算耗尽和运行错误。

`--mode single-shot` 不接受提醒和显式结束开关。更改任一实验开关时使用新的 run-id。现有实验决定保留 `finish` 为默认关闭的可选工具，后续对照优先固定仅提醒配置。

命令策略的 `audit` 模式仍原样执行命令，并非离线分析；`enforce` 只阻断明确的 `block`，`unknown` 仍执行。拒绝计入原模型轮次，不自动重试；策略不代替 Docker 隔离。每次有效 bash 请求保存执行前事件，逐题及批次的 `command_policy_counts` 区分分类命中、would-block、实际拦截和交给执行器的请求数，后者不表示执行成功。策略、解析器和上下文版本写入配置与轨迹，不能混用旧 run-id。[命令策略说明](command-policy.md) · [首轮云端结果](#dev100-首轮云端配对)

## 结果读取与复算

| 产物 | 用途 |
| --- | --- |
| `evals/results/<run-id>/run_config.json` | 模型、预算、源码／依赖／数据哈希及 SDK 等运行信息，不保存密钥或标准答案原文 |
| `predictions.jsonl` | 官方判卷使用的逐题候选补丁 |
| `summary.json` | 逐题判卷结论、轮次、用量、费用及本次调用统计 |
| `traj/` | 轨迹与补丁，默认不纳入 Git |
| 单题目录的 `validation.json` | 干净基线和候选的可见验证 |
| 单题目录的 `official.json` | 最近一次官方判卷结果 |
| `official/<判卷ID>/` | 本次准确补丁、预测文件、harness 日志、报告及原始输出；重判保留旧尝试 |

`summary.json.invocation.wall_seconds` 是本次评测调用的墙钟耗时，包含求解与判卷，不包含此前的数据集加载；`seconds` 是各题耗时之和。Token 仅统计已返回的用量，超时请求可能存在未知账单；模型别名和镜像环境变化也会影响复现。

新批量结果区分 `grading_status=passed/failed/error`；判卷异常的 `resolved` 为 null，不再用缺报告推导 false。每次判卷使用 UUID 和独立预测快照，证据保存在 `evals/results/<run-id>/official/<判卷ID>/`。有待判卷、缺失结果或环境异常时，`resolve_rate` 保持 null，并保留 `planned_instances`、`pending_instance_ids`，不缩小分母。

`usage_status` 标明用量证据是否完整，`model_calls_attempted` 与已记录响应的 `turns` 分开计数；HTTP 重试也单独观测。不完整用量、未报告请求或异常时，`cost` 和批次 `cost_cny` 可为 null；`known_cost_cny` 仅为已记录 token 按项目价表的估算，不是账单或硬费用下界。CLI 输出未知费用而非 0，`requires_review=true` 时返回 2；人工中断保持退出 130，并尽量先保存已收到的结果及部分汇总。

新六题的[无模型准备入口](../evals/profiles/command-policy-ab6/README.md#使用准备入口)默认只读检查。只有显式 `--execute` 才在已有镜像上执行隔离健康检查和 baseline／gold 控制实验；它不调用模型、不自动构建或拉取镜像，也不能代替未完成的 A/B 冻结和预算确认。

官方结果绑定 `instance_id`、基线、补丁哈希及判卷 ID。开始前核对补丁与原任务摘要、验证报告；创建快照或判卷期间原件变化会报错。原 `validation.json`、`summary.json` 和轨迹不由重判改写，读取历史官方结果时仍需核对补丁哈希。

| `official.status` | 含义 | 单题判卷 CLI 退出码 |
| --- | --- | --- |
| `passed` | 官方判为 resolved | 0 |
| `failed` | 官方明确未解决，包含空补丁或不能应用的补丁 | 1 |
| `error` | harness 启动／执行失败、缺少完整报告或明确基础设施异常；`resolved=null` | 2 |

官方 F2P 统计原本失败用例的修复情况，P2P 统计原本通过用例的回归情况。`no_tests_collected` 等模糊标签保留原文，不直接作为根因，也不覆盖官方逐题结论。`--judge` 开启时以官方判卷退出码为准，修复执行本身失败则跳过判卷。

无需模型或 Docker，可重新核对并生成 4B 统计：

```bash
python3 evals/summarize_baseline.py
```

该脚本会写入汇总文件；复算后核对 Git 差异，避免把格式或统计变化误记为新的实验运行。

## 完整结果

### dev100 首轮云端配对

2026-12-14 完成首轮。两组均用 DeepSeek flash、40 轮上限和 `bash` 工具，开启轮数提醒，关闭显式 `finish`。每题分别在 `off` 和 `enforce` 下求解，再用 SWE-bench 官方 harness 判卷。100 题中有 56 题两侧都取得有效判卷，统计以这 56 个配对为分母。

| 策略 | 解决数 | 解决率 | Wilson 95% CI |
| --- | ---: | ---: | ---: |
| `off` | 44/56 | 78.57% | 66.18%–87.29% |
| `enforce` | 45/56 | 80.36% | 68.16%–88.66% |

两边均解决 43 题，仅 `off` 解决 1 题，仅 `enforce` 解决 2 题，两边均未解决 10 题。`enforce` 减 `off` 为 +1.79 个百分点，配对 bootstrap 95% CI 为 −3.57 至 +7.14 个百分点，McNemar 精确检验 p = 1.00。这批配对尚未给出解决率提升的统计证据。DeepSeek 两波加续跑合计实扣 ¥6.11。

首轮其余 44 题涉及预检误判，均未纳入配对。20 题因旧 Python 无法解析探针，14 题因仓库使用自带测试入口而缺少 pytest，10 题命中了第三方包里的同名路径。三类通用规则已修正，待用新版规则重新预检和复跑。首轮记录中的 Requests 顶层副本仍需核对，无法证明与基线等价时继续拦截。

### 三题隔离复验（2026-10-13～14）

在统一的 `swebench-isolation-v1` 环境中，xarray-2905、3993、4687 完成十遍、30 次求解。29 份非空补丁进入官方测试，1 份空补丁按未解决保留在分母；环境预检全部通过，模型调用与官方执行均无错误。

| 配置 | 每遍解决数 | 总解决数 | 总模型轮数 | 总估算费用 |
| --- | --- | ---: | ---: | ---: |
| DeepSeek 基线 | 1、2、1 / 3 | 4/9（44.4%） | 295 | ¥0.696 |
| DeepSeek + 轮数提醒 | 2、1、3 / 3 | 6/9（66.7%） | 274 | ¥0.655 |
| DeepSeek + 提醒 + finish | 2、3、1 / 3 | 6/9（66.7%） | 278 | ¥0.849 |
| GLM 基线 | 1/3 | 1/3（33.3%） | 91 | ¥0.802 |

提醒组比基线多通过两次，finish 没有增加总通过次数；后续对照继续使用仅提醒配置，代码默认值不变。4687 在九次 DeepSeek 求解中均达到 40 轮上限，三份补丁通过；结束方式不能代替正确性判定。

这是三道开发题的重复观察，不能作为 30 道独立题或整体 SWE-bench 成绩。其他 27 题未在新环境重跑，本报告不合成新的“30 题清洁分数”。配置及源码哈希核对、失败归因、安装元数据仍可见的边界、官方日志归档与复算方法见[完整复验报告](../evals/reports/xarray3-isolation/README.md)。

### 历史 30 题结果

历史四组 xarray 实验存在读取缓存中新版源码的情况；以下数字仍是历史环境下的原始结果。见[污染范围与敏感性分析](../evals/reports/environment-isolation/README.md)。

下表均来自固定 `verified30` 题单。每次 30 题，重复运行使用相同问题；标准差是这些运行之间的样本波动，不是总体置信区间。

| 配置 | 解决数 | 解决率 | 每次估算费用 |
| --- | --- | --- | --- |
| DeepSeek flash + Agent，3 次 | 20、19、20 / 30 | 均值 **65.6%**，样本标准差 1.9 个百分点 | 平均 ¥1.69 |
| DeepSeek flash + 轮数提醒，3 次 | 20、21、23 / 30 | 均值 **71.1%**，样本标准差 5.1 个百分点 | 平均 ¥1.64 |
| DeepSeek flash + 提醒 + finish，3 次 | 23、23、20 / 30 | 均值 **73.3%**，样本标准差 5.8 个百分点 | 平均 ¥1.87 |
| GLM flash + Agent，1 次 | 20/30 | **66.7%** | ¥4.05 |
| DeepSeek flash 单次直出，1 次 | 4/30 | **13.3%** | ¥3.70 |

这些结果不代表 Verified 全集。提醒组在现有实验中减少空补丁并改善收尾行为，解决率差异仍需新题单验证；显式 `finish` 未证明稳定的提分或效率收益。费用按历史价格表估算，不等于当前价格或账单。

完整分析及逐题证据分别见[基线报告](../evals/reports/4b-baseline/README.md)、[提醒实验](../evals/reports/4c-budget-reminders/README.md)、[finish 实验](../evals/reports/4c-explicit-finish/README.md)。报告中的原始限制和失败记录继续保留。

## 产品流程验收

网页、API、worker、审查、本地交付和 GitHub PR 的真实验收统一由[产品流程验收索引](../EXPERIMENTS.md#产品流程验收)导航。两仓库官方判卷集成、只重判旧补丁等记录见[修复与官方判卷集成](../EXPERIMENTS.md#修复与官方判卷集成)。

工作台默认检查本机 Host，产品修复容器采用非 root 用户和降权配置。GitHub Actions 跑 Python 和前端检查。工作台支持 SSE 时间线与回放，修复模式可选结构化工具和长输出回读，Compose 可在本机启动无模型凭证的只读演示。[CI 配置](../.github/workflows/ci.yml) · [时间线接口](api.md#执行时间线) · [工具说明](agent-tools.md) · [演示说明](demo.md)

这些验收针对具体任务与流程，不加入上述基线分母。模拟请求测试、固定验证脚本预检和截图检查同样不作为真实模型修复成绩。
