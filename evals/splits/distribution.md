# 仓库分布

来源：SWE-bench Verified test 快照 `78f471bf655a3137b2e8a75af1501690ec009ec3`，arrow sha256 `dac1b34d5d92454c90d41ac9876448ffd2585463a70b98b204da83034c3ccab6`。
已用 94 题是 `draft-r2.json` 的 `excluded_snapshot_ids`，94/94 都在这 500 题里。
django 在已用集里已有 21 题。当时零覆盖的是 matplotlib、scikit-learn、astropy、seaborn。
dev100 先收下全部 94 题，再按脚本规则补 6 题。test400 是其余 400 题，不含已用题。
pylint 的 10 题和 flask 的 1 题都已经用过，留出集里这两仓是 0。

| 仓库 | Verified | 已用 94 | dev100 | test400 |
| --- | ---: | ---: | ---: | ---: |
| django/django | 231 | 21 | 23 | 208 |
| sympy/sympy | 75 | 10 | 10 | 65 |
| sphinx-doc/sphinx | 44 | 24 | 24 | 20 |
| matplotlib/matplotlib | 34 | 0 | 1 | 33 |
| scikit-learn/scikit-learn | 32 | 0 | 1 | 31 |
| astropy/astropy | 22 | 0 | 1 | 21 |
| pydata/xarray | 22 | 18 | 18 | 4 |
| pytest-dev/pytest | 19 | 9 | 9 | 10 |
| pylint-dev/pylint | 10 | 10 | 10 | 0 |
| psf/requests | 8 | 1 | 1 | 7 |
| mwaskom/seaborn | 2 | 0 | 1 | 1 |
| pallets/flask | 1 | 1 | 1 | 0 |
| 合计 | 500 | 94 | 100 | 400 |

| 难度 | Verified | dev100 | test400 |
| --- | ---: | ---: | ---: |
| 15 min - 1 hour | 261 | 51 | 210 |
| <15 min fix | 194 | 40 | 154 |
| 1-4 hours | 42 | 7 | 35 |
| >4 hours | 3 | 2 | 1 |

补入 dev100 的 6 题：

- `astropy__astropy-12907` · astropy/astropy · 15 min - 1 hour
- `django__django-11095` · django/django · 15 min - 1 hour
- `django__django-12965` · django/django · 15 min - 1 hour
- `matplotlib__matplotlib-24627` · matplotlib/matplotlib · 15 min - 1 hour
- `mwaskom__seaborn-3187` · mwaskom/seaborn · 15 min - 1 hour
- `scikit-learn__scikit-learn-14053` · scikit-learn/scikit-learn · 15 min - 1 hour
