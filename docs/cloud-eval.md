# 云端评测

[评测与验收](evaluation.md)

本文说明怎么在一台 x86_64 Ubuntu 云主机上跑 `dev100` 的命令策略对照，以及怎么在开发机上把同一条链路干跑一遍。干跑不构建 SWE-bench 镜像，也不调用模型。

## 题单

| 文件 | 用途 |
| --- | --- |
| `evals/splits/dev100.txt` | 100 题。迭代，以及 `off` / `enforce` 配对，都用这张表 |
| `evals/splits/test400.txt` | 400 题留出集。只在基线和最终对照各用一次 |
| `evals/splits/used94.txt` | 已经用过的 94 题，全部在 `dev100` 里 |
| `evals/splits/verified500-index.jsonl` | 划分用的 500 题索引，不含标准答案 |
| `evals/splits/distribution.md` | 仓库和难度的计数 |

种子是 `20261212`。`pallets__flask-6146` 做过产品冒烟，不在 `dev100` 或 `test400` 里。六题草稿仍放在 `evals/profiles/command-policy-ab6`，只作方法记录，不代替这两张表。

校验只读已提交的索引和草稿里的排除名单，不需要 arrow 文件：

```bash
python3 evals/cloud/split_dev100_test400.py --check
```

## 主机

系统是 Ubuntu 22.04 或 24.04，架构 x86_64。计划配置是 32 核、64G 内存、数据盘约 500G。低于这个配置时 `00-check-host.sh` 退出码为 2，脚本本身不安装软件。

在云主机的检出根目录：

```bash
sudo bash evals/cloud/01-init-ubuntu.sh
bash evals/cloud/00-check-host.sh
```

数据盘不在系统盘上时，先设 `DOCKER_DATA_ROOT` 再跑初始化，或单独跑：

```bash
sudo DOCKER_DATA_ROOT=/data/docker bash evals/cloud/02-docker-config.sh
```

`02-docker-config.sh` 只在 `DOCKER_DATA_ROOT` 非空时写 `/etc/docker/daemon.json`。这个文件已经存在、且不是本脚本写过的，会直接拒绝覆盖。初始化不克隆仓库，也不启动评测。

## 本机干跑

在检出根目录：

```bash
bash evals/cloud/pipeline.sh --list evals/splits/dev100.txt --budget-cny 30 --workers 1
```

干跑依次做这些事：题单防泄漏校验、预检计划、`off` 和 `enforce` 的跑批命令、归档计划、费用闸门自检、配对统计自检、外部基线的默认配置拒绝和隔离装配。打印的 `agent eval` 命令不会执行。`--execute` 在非 x86_64 Linux 上直接退出。

worker 数默认不超过 8，并且不超过 `floor(CPU/2)`。每题容器按 2 个 CPU、3G 内存估算。

## 云主机开跑

检出里要同时有这套脚本和要评测的求解实现。镜像事先放在本机，跑批使用 `--pull never` 一类的本地镜像，不在这里构建 SWE-bench 镜像。

```bash
bash evals/cloud/pipeline.sh --list evals/splits/dev100.txt --budget-cny 30 --workers 4 --execute
```

这条命令会先做主机检查，再对 `dev100` 做预检，然后按每波 10 题跑 `dev100-off` 和 `dev100-enforce`。两边的模型、40 轮上限、worker 数和 3g 内存相同，只有 `--command-policy` 不同。某一波没有写出 `summary.json`，或者费用闸门退出码是 3 或 4，就不再开下一波。

费用来自结果里的价格表字段。字段是 null 时不算作 0，闸门停住。判卷的 `resolve_rate` 为空、有环境失败或有待复查时也停住。官方 `resolved` 为 null 的题留在计划题数里，不记成失败，也不把它从分母里拿掉之后当成解决率。

预检使用镜像 `PATH` 上的 Python。Django 用 `tests/runtests.py --help`，SymPy 用 `bin/test --help`，其余支持的仓库用 `python -m pytest --version` 做批量可见检查。

- `swebench-isolation-v3` 的共享探针可在 Python 3.5 和 3.6 运行。探针本身无法解析时记为 `probe_python_syntax`。目标导入、测试入口或可见检查失败时留待复查。
- 安装目录中第三方包下面的同名子模块和主题目录不计为目标源码。顶层目录只有在版本字符串和文件哈希均与基线一致时才能通过。版本不同、内容不同或无法证明等价的副本继续拦截，包缓存也继续扫描。
- 环境不适用的题不进入解决率分母，并按规则计数。缺镜像留在计划里。

首轮结果以 [56 题有效配对](evaluation.md#dev100-首轮云端配对) 为分母。更换预检规则后使用新的运行编号。

## 归档和配对统计

```bash
PATCHLOOP_ROOT="$PWD" bash evals/cloud/06-pack-results.sh --prefix dev100-off --dest /tmp/pack
PATCHLOOP_ROOT="$PWD" bash evals/cloud/06-pack-results.sh --prefix dev100-enforce --dest /tmp/pack
```

打包只复制 `summary.json`、`predictions.jsonl` 和 `official/`。遇到 `.env`、`id_rsa` 或 `.pem` 会拒绝打包。`--plan` 只打印文件布局。

配对统计读两边的官方 `resolved`。重复运行按题号加重复次数配对，不把重复当成独立样本。区间是 Wilson 95%，差异检验是精确 McNemar / 符号检验，再加 bootstrap 百分位区间。

```bash
python3 evals/cloud/08-paired-stats.py --self-test
python3 evals/cloud/08-paired-stats.py --pairs pairs.json
```

`pairs.json` 的形状是 `{"label_a": "command-policy-off", "label_b": "command-policy-enforce", "pairs": [{"id": "...", "a": true, "b": false}]}`。一边缺失时该侧是 null。

## 同环境外部基线

mini-swe-agent 的 SWE-bench 入口会自己起容器，并把它配置里的镜像换成实例上的 `image_name`。默认参数只有 `--rm`，没有缓存遮蔽，也没有单提交历史，隔离守卫会拒绝它。

公平对照要把镜像钉成 `sha256:` 加上 64 位十六进制，带上求解容器的网络、内存、CPU、权限和缓存遮蔽参数，并在第一次模型调用前跑当前这份隔离探针。模型、轮数上限和 worker 数与配对的 patchloop 跑批相同。

```bash
python3 evals/cloud/09-miniswe-guard.py --check-default
python3 evals/cloud/09-miniswe-guard.py --dry-run \
  --image-id sha256:abababababababababababababababababababababababababababababababab \
  --base-commit aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --modules pkg \
  --model deepseek-flash \
  --step-limit 40 \
  --workers 4
```

`--check-default` 的退出码是 2。`--dry-run` 只检查装配，不导入运行器，不起容器，不调用模型。探针报告不是 `passed` 时，启动命令以非零退出，后面的模型步骤不会开始。

## 探针哈希

`environment_probe.py` 变化之后，新运行使用新的 run-id。`xarray3-isolation` 的计划对照了当时的探针哈希，不能原样重跑。不要改写已经归档的结果和冻结哈希。

## 释放主机

校验和核对通过之前不要释放机器。这个脚本不删除虚拟机，也不调用云厂商接口。

```bash
bash evals/cloud/07-destroy-checklist.sh --pack-sha /tmp/pack/dev100-off-results.tar.gz.sha256
```
