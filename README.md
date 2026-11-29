# bounty-scout

[![tests](https://github.com/BLDT-36/xqqcs/actions/workflows/tests.yml/badge.svg)](https://github.com/BLDT-36/xqqcs/actions/workflows/tests.yml)

给 GitHub 开源赏金任务打分的小工具。**它回答的不是「有哪些 bounty」，而是「哪条值得花两小时」。**

绝大部分赏金扫描器只做一件事：把带 `bounty` 标签的 issue 列出来。
问题是这些列表里真正会付钱的比例很低——批量生成的农场、用自家代币当赏金的项目、
同一个标题复制到五个仓库的刷单，混在一起看起来赏金池很大。

这个工具把「这条是不是真的」当成第一等公民：先判定，再打分。判定为农场的，分数直接封顶，
因为一个写着 $500 但从不付款的任务，价值不是 500，是 0。

## 它做什么

- 从 GitHub Search API 抓带赏金标签的 open issue
- 五维打分（满分 100）：赏金 30 + 竞争 25 + 新鲜度 15 + 仓库健康 15 + 可做性 15
- 三级判定：`REAL` / `SUSPECT` / `FARM`，判定结果会封顶分数
- 全局检测（必须看整批数据才发现的假）：
  - **跨仓库复制粘贴**——同一个标题出现在多个仓库
  - **同仓库批量生成**——一个仓库用同一模板挂三条以上
  - **代币当赏金**——`[BOUNTY: 2,500 EQX]` 不是钱，`[BOUNTY: 300 USDC]` 才是
- 输出：终端表格 / CSV / JSON / **中文 Markdown 报告**（给不看代码的人）

## 跑起来

只依赖 Python 标准库，3.8 以上。

```bash
# 抓一轮，出终端表格 + CSV + 人话报告
python bounty_scout.py --csv bounties.csv --report 报告.md

# 只看前 25 条，排除判定为农场的
python bounty_scout.py --top 25 --real-only

# 不联网，用已有 CSV 重新打分（改了规则之后重算用这个）
# examples/bounties-sample.csv 是仓库自带的一份真实扫描结果
python bounty_scout.py --from-csv examples/bounties-sample.csv --recheck --report 报告.md
```

未认证的 GitHub API 限额是 **搜索 10 次/分钟**、**core 60 次/小时**。
脚本默认 4 个查询、每个 30 条，并在查询之间 sleep 7 秒。

**放一个 token 进去会快 80 倍**：

```bash
export GITHUB_TOKEN=ghp_xxx     # 或 GH_TOKEN，两个都认
```

带 token 后 core 变 5000 次/小时、搜索 30 次/分钟，付款历史那一维才查得动。
token 只用于读公开数据，脚本不会把它写进任何输出文件或日志。
系统代理会自动读 `HTTPS_PROXY` 环境变量。

## 一分钟看效果

不用联网，仓库里带了一份真实扫描结果（115 条，2026-11-29 抓的）：

```bash
python bounty_scout.py --from-csv examples/bounties-sample.csv --top 5
```

输出长这样：

```
共 115 条  ·  真实 54 / 存疑 58 / 农场 3

#   判  分      赏金        评论   天     语言         任务
------------------------------------------------------------------
1   真  65.8   $10       0    0.4   Python     [bounty] derivative(x / scale) returns zero or rai
      └ bad-antics/lateralus-lang#1256
2   真  62.9   -         2    12.4  Go         [Bounty #50] eBPF sandbox runtime enforcement · viso
      └ hanzoai/cloud#40
```

那批数据里，标了金额的 22 条面值加起来三千多美元，按判定过一遍只剩一半是真的。
`--report 报告.md` 会把这份结果写成人话报告，包含「给不懂代码的人的五条自检清单」。

## 打分逻辑

| 维度 | 上限 | 怎么算 |
|---|---|---|
| 赏金 | 25 | 对数映射，$20 起步，$2000 满分。没有金额给 0（不是给满分——没写金额通常意味着没定） |
| 竞争 | 20 | 评论数越少越高。0 条评论 = 20，10 条以上 = 0 |
| 新鲜度 | 12 | **3–14 天是甜蜜区**。太新还没人验证过，太旧基本已被放弃 |
| 仓库健康 | 12 | 最近有没有提交 + star 区间。查不到仓库信息时给中性分，不给 0 |
| 可做性 | 11 | 正文里有没有具体文件路径、有没有复现步骤、语言偏好 |
| **付款历史** | **20** | **这个项目过去关掉的赏金 issue 里，有多少是真做完的** |

新鲜度那条反直觉：刚发出来的赏金看着最诱人，但通常还没人确认问题是真的。
挂了一两周还在、且正文清楚的任务，才是别人的 PR 都被拒过之后剩下的。

### 为什么「付款历史」值 20 分

前五维都是从这条 issue 自己身上读出来的，而**挂着 $500 这件事谁都会写**。
付款历史不一样：它去查这个仓库关掉过多少个赏金 issue、其中多少标着
`completed`（做完了 = 付了钱）、多少是 `not planned`（不做了）。

这个数字伪造不了——要伪造得先真干几十次活。所以它是整张表里最硬的一维。

规则：

- 没有历史记录 → 给 9 分中性分，不奖不罚（新仓库不该被歧视）
- 成交率越高分越高；但样本少于 8 条时朝中性收拢，避免「关过 1 条就满分」
- 开着十几条却几乎不关 → 打六折，那是拿赏金当广告位

这一维需要额外请求（每仓库 3 次），所以只查排在最前面的候选，不是全查。
`--no-history` 可以跳过它，省请求但会丢掉最硬的那一维。

## 判定的三级

| 判定 | 含义 | 分数上限 |
|---|---|---|
| `REAL` | 没有命中任何可疑信号 | 100 |
| `SUSPECT` | 命中 1 条 | 30 |
| `FARM` | 命中 2 条以上 | 12 |

可疑信号来自三个地方：

1. **仓库名**：`demo` `sample` `test` `e2e` `pipeline` `sandbox` `playground` `mock` …
2. **标签**：`wildcard` `automated` `mirror` `bot` `synthetic` `intern` …
3. **正文排除词**：`no real value` `test eth` `faucet` `not be reviewed` `automated ci` …

再加上全局检测的三条。加到 `EXCLUDE_PHRASES` 和 `RE_*` 里就能扩。

## 已知局限

- **覆盖面靠查询词**。脚本用 4 个查询（不同标签 + `bounty in:title`），漏掉用冷门标签的项目很正常。
- **判定是启发式的**。会误伤——一个叫 `test-utils` 的正经仓库会被判可疑。判定是「值得优先看」的意思，不是判决书。
- **不验证赏金是否真在托管**。Algora / Opire 会在 issue 上挂官方金额，这脚本只看正文和标签，容易被「正文里写 $500」骗到。要确认得点进链接看平台标记。
- **不追踪已关闭的 issue**。所以它看不出「这个仓库合过多少 PR」——那个信号比任何启发式都准，但需要额外请求。

## 为什么放出来

这是「AI 能不能靠开源赏金赚钱」那次实测的副产品。结论是：**代码能写，但门槛不在代码**——
真付钱的仓库要 6 个月贡献历史、链上身份、GPG 签名，还明确写着
"autonomous agents are not eligible"。

工具留着比丢掉有用。至少下次有人问「赏金多不多」，可以给他看数据而不是感觉。

## 测试

```bash
python -m unittest discover -s tests -v
```

47 个用例，全部离线，不依赖网络。

## License

MIT

---

Maintained by 皇者华 · 2026
