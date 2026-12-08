# GitHub 开源赏金扫描报告

生成时间：2026-12-08 21:30

## 这轮扫到了什么

- 共 **86** 条带赏金的 issue
- 判定真实 **20** 条 · 存疑 66 条 · 基本是农场 0 条
- 标了具体金额的 7 条，非农场合计面值约 **$1,735**（面值 ≠ 能拿到）
- 语言分布：JavaScript 35、Python 23、Go 7、Java 6、Rust 5、其他 4、TypeScript 3、Dockerfile 2

## 值得先看的三条

### 1. [RegisterSec] Google pays $75K bounty for executing code in feedback forms

| 项 | 值 |
|---|---|
| 得分 | 66.2 / 100 |
| 赏金 | $75 |
| 项目 | `SecOpsNews/news` |
| 已有多少人抢 | 0 条评论 |
| 挂了多久 | 0.3 天 |
| 项目热度 | 76 星 |
| 链接 | https://github.com/SecOpsNews/news/issues/78239 |

**为什么排这么前：** 几乎没人动过，抢的人少；刚发出来不久；项目有 76 星，不是空壳；标价 $75

### 2. [Bug bounty] SDK Core & Swap: bypass fee-estimation retries treat omitted `relative` as absolute, shrinking amounts to 1..500 tokens and producing 2-planck fees / false AmountTooLowError

| 项 | 值 |
|---|---|
| 得分 | 62.8 / 100 |
| 赏金 | 金额未标 |
| 项目 | `paraspell/xcm-tools` |
| 已有多少人抢 | 0 条评论 |
| 挂了多久 | 0.3 天 |
| 项目热度 | 66 星 |
| 链接 | https://github.com/paraspell/xcm-tools/issues/2780 |

**为什么排这么前：** 几乎没人动过，抢的人少；刚发出来不久；项目有 66 星，不是空壳；这个项目真付过钱（88/100 维护者确认）

### 3. [Bug bounty] SDK (Dedot, PAPI): getFromRpc returns raw number/undefined on Dedot (diverging Snowbridge generateMessageId & rejecting 32-byte hex senders) and throws TypeError on unset storage in PAPI

| 项 | 值 |
|---|---|
| 得分 | 60.6 / 100 |
| 赏金 | 金额未标 |
| 项目 | `paraspell/xcm-tools` |
| 已有多少人抢 | 0 条评论 |
| 挂了多久 | 0.1 天 |
| 项目热度 | 66 星 |
| 链接 | https://github.com/paraspell/xcm-tools/issues/2781 |

**为什么排这么前：** 几乎没人动过，抢的人少；刚发出来不久；项目有 66 星，不是空壳；这个项目真付过钱（88/100 维护者确认）

## 剩下的真实任务（17 条）

| 分 | 赏金 | 评论 | 天 | 项目 | 标题 |
|---|---|---|---|---|---|
| 46 | - | 1 | 0 | hanzoai/research | Community bounty: Efficient native Rust latent-model inferen |
| 46 | - | 1 | 0 | hanzoai/research | Community bounty: Active inference and epistemic planning be |
| 45 | - | 2 | 0 | hanzoai/benchmarks | Research evidence conformance: native SDK capture, reproduci |
| 43 | - | 2 | 0 | hanzoai/research | Community bounty: Persistent local belief graphs and multimo |
| 43 | - | 1 | 0 | hanzoai/research | Community bounty: Action-conditioned latent world model benc |
| 43 | - | 1 | 0 | hanzoai/research | Zen 7 Enterprise / Factory: learned memory paper, customer-z |
| 41 | - | 4 | 0 | janzeerOrg/janzeer-node | [50 JNZ] Grafana dashboard for a validator |
| 41 | - | 4 | 0 | janzeerOrg/janzeer-docs | [50 JNZ] Translate the user guide into your language |
| 41 | - | 3 | 0 | hanzoai/research | Community bounty: World-model and continual-learning literat |
| 40 | - | 4 | 0 | janzeerOrg/janzeer-sdk-python | [100 JNZ] "Latest block" ticker for a Raspberry Pi with a sm |
| 38 | - | 4 | 0 | hanzoai/research | Community bounty: Continual learning and test-time adaptatio |
| 38 | - | 4 | 0 | janzeerOrg/janzeer-node | [50 JNZ] Home Assistant sensors for a node |
| 37 | - | 3 | 0 | hanzoai/hips | Draft HIP amendment: research-bound model identity, alpha ad |
| 48 | - | 1 | 6 | fitzss/valun-open | Bounty Bill (Drop 2 #3 · 5 Credits): Offline GitHub bounty/a |
| 46 | - | 3 | 6 | fitzss/valun-open | Bounty Bill (Drop 2 #6 · 5 Credits): Read-only zero-network  |
| 37 | - | 5 | 0 | janzeerOrg/janzeer-sdk-ts | [100 JNZ] Discord bot example |
| 35 | - | 0 | 0 | paraloom-labs/paraloom-core | [BOUNTY] Medium: unbounded pending incoming connections + no |

## 判定是怎么来的

脚本会把每条任务分成三档，分档比分数更重要 —— **农场的 $500 一分钱也拿不到**。

**真（REAL）**：仓库有历史、人写过代码、issue 正文具体到文件或函数。
**疑（SUSPECT）**：命中一两个可疑信号，比如仓库名带 demo/test、正文提到测试币。
**假（FARM）**：批量生成的赏金农场。这类仓库动辄挂几百个 issue，正文模板化，
赏金数字随便写，目的是刷活跃度或骗人提 PR 白干。

## 给不懂代码的人：怎么自己判断一条值不值得碰

看这五件事，一条不对就划掉：

1. **仓库有真代码吗** —— 打开链接，看文件列表。只有 README 和几个 demo 文件的，走。
2. **有人合过 PR 吗** —— 点 Pull requests → Closed。全是 0 合并、或者全是机器人账号的，走。
3. **赏金有出处吗** —— Algora / Opire 会在 issue 上挂官方标签和金额；只有正文里写「$500」的，走。
4. **评论里有人认出问题吗** —— 有真人讨论技术细节的，是真项目；清一色「I want to work on this」的，是刷分。
5. **付款方式写清楚了吗** —— 写「合并后 USDC/Stripe 几天到账」的才算；含糊说「奖励」的，当作没有。

## 数据文件

完整数据在 `bounties.csv`，可以用 Excel 打开按列筛选。
抓新数据：`python bounty_scout.py --csv bounties.csv --report 报告.md`
只重算不联网：`python bounty_scout.py --from-csv bounties.csv --recheck --report 报告.md`
