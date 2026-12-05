# Google AI Offer Subscription Skill

一个跨 Agent 通用的技能包：在已 root 的安卓模拟器上，通过 Google Play 结算库（BillingClient）查询 Google AI 的隐藏优惠 offer，拉起收银台并在确认金额为 0 或经你同意的价格后才订阅；支持两条实测路径——免费试用查询/叠加，以及「30GB+Gmail → AI Ultra」的三步升级。

> 这是非官方工具。优惠是否可领由服务方按账号投放，不保证成功。仅用于你自己的账号、设备和付款方式；使用前请自行评估是否符合相关服务条款。

## 背景

Google One 的部分促销 offer（如 AI Pro 的 12 个月免费、AI Ultra 的限时折扣）不会显示在普通页面上，只存在于 Play 结算库对特定账号的返回值里。本 skill 通过 Frida 注入 Google One 进程调用 BillingClient 查询这些 offer，挑出免费期最长的档位拉起收银台，并在确认金额为 0 时才点击订阅。

在 Android 15 模拟器上，上游脚本使用的 `Java.choose` 因 libart 符号缺失无法拿到前台 Activity，导致「查得到 offer、拉不起收银台」。本包附带实测修复版 `ultra0_patched.py`（改用 `ActivityThread.mActivities` 获取 Activity），并提供重新打补丁的脚本。

## 功能

- 环境探测：adb 连接、root、屏幕密度、frida-server、Google 组件状态（只读）
- offer 查询：`--list` 模式零风险，不消耗试用资格
- **流程 A（免费试用）**：Pro 免费档查询、12+6+6 个月叠加（升级模式自动读 purchaseToken）
- **流程 B（三步升级到 Ultra，实测可用）**：30GB+Gmail → 保留 30GB、Gmail 换成 Ultra 30TB → 移除 30GB 只留 Ultra。用 Billing 9.1.0 的 Item 级替换（WITHOUT_PRORATION），今天不扣 Ultra 的钱、权益立即生效、下期才扣；每步拉起收银台，付款由你亲自点，下一步开头自动验收上一步是否真的成功（不成功即停，保证三步都走完）
- 验收：读 Play 订阅页的下次付款日期/商品，确认每步生效
- 故障排查：常见坑的对照表

> ⚠️ **流程 B 当前状态提示（2026-12-04 起）**：第二步 add-ultra 在部分账号上会被 **Play 服务端拒绝**——表现为收银台弹「我们无法更改您的订阅方案」，但 `launchBillingFlow` 返回 `code=0`。这是服务端拦截、**不是参数错误**，社区已普遍反馈「$2.89 Ultra 替换 SKU 被拉闸」。遇到时**别重试、别改参数**，先去 Play 订阅页把「30GB + Gmail」基础订阅的自动续订关掉（免得下期白扣 $2.89），再判断是否等 Google 松动。详见 `references/troubleshooting.md` 的「流程 B 专属故障」。另外：若基础订阅 `autoRenewing: false`（已取消续订），第二步也会被拒——先恢复自动续订再试。

## 目录结构

```
google-ai-offer-subscription/
├── SKILL.md                  # 技能主入口（Agent 按需加载）
├── scripts/
│   ├── ultra0.py             # 上游公开脚本原始版
│   ├── ultra0_patched.py     # Android 15 兼容修复版（流程 A 用）
│   ├── plan_a_upgrade.py     # 三步升级到 Ultra（流程 B，item 级替换）
│   ├── patch_ultra.py        # 从原始版重新生成修复版
│   ├── device_probe.py       # 只读环境探测
│   ├── read_screen.py        # uiautomator 读屏
│   └── verify_subscription.py# 订阅状态验收 + 截图
├── modules/
│   └── module_910.apk        # Billing 9.1.0 计费模块（流程 B 依赖）
├── references/
│   ├── setup.md              # 一次性环境准备
│   ├── workflow.md           # 完整命令流程（含流程 B）
│   └── troubleshooting.md    # 故障排查
└── LICENSE
```

## 安装（跨 Agent）

技能遵循通用 Agent Skills 规范（`SKILL.md` + frontmatter）。把整个 `google-ai-offer-subscription/` 目录复制到你所用 Agent 的 skills 目录：

| Agent | 全局目录 | 项目目录 |
|---|---|---|
| OpenCode | `~/.config/opencode/skills/` | `.opencode/skills/` |
| Claude Code | `~/.claude/skills/` | `.claude/skills/` |
| Codex CLI | `~/.codex/skills/` | `.agents/skills/` |

Windows PowerShell 一键装到 OpenCode 全局目录（其他 Agent 改路径即可）：

```powershell
$src = (Resolve-Path .\google-ai-offer-subscription).Path
$dst = Join-Path $env:USERPROFILE ".config\opencode\skills\google-ai-offer-subscription"
New-Item -ItemType Directory -Force -Path (Split-Path $dst) | Out-Null
Copy-Item -Recurse -Force $src $dst
```

安装后重启 Agent（或在会话里 `@google-ai-offer-subscription` 显式加载）。

## 快速开始

1. 先读 `SKILL.md` 和 `references/setup.md`，满足前置条件
2. `python scripts/device_probe.py` 确认环境
3. `python scripts/ultra0_patched.py --account <你的邮箱> --no-add --no-switch --check` 自检
4. 按 `references/workflow.md` 查询 → 下单 → 验收

**重要**：脚本不会索要密码或卡号；账号请自行在模拟器内登录，卡请自行在 Play 内绑定。下单前务必人工核对收银台的套餐名和金额；非 ¥0（或非你同意的价格）不要点订阅。

## 给小白的提示词（怎么让 Agent 用这个技能）

你不需要记命令，直接把下面这段话丢给 Agent 即可（把「<设备端口>」换成你的模拟器 adb 端口，如 `127.0.0.1:16384`；把「<你的目标>」换成你想做的）：

### 只想先看看有没有优惠（不下单、零风险）

> 加载 google-ai-offer-subscription 技能。设备是 `<设备端口>`，账号已经在模拟器里登录好了。
> 先只做「只读查询」：跑 `plan_a_upgrade.py --stage inspect` 列出这个号的 offer 和当前订阅，把结果告诉我，**不要下单、不要拉起收银台**。

### 我就是想要 Ultra（三步升级）

> 加载 google-ai-offer-subscription 技能。用流程 B（`plan_a_upgrade.py`）三步升级到 Ultra，设备 `<设备端口>`。
> 要求：① 用**美区全新号**（必须从没订阅过 Google One）；② 每一步只拉起收银台，**付款必须我自己核对金额后亲自点**，你不要替点；③ 每步付完款，下一步开头先回查上一步是否真的成功，不成功就停，别带着半截状态往下走；④ 收银台今天不是 $0 的步骤先截图给我看，我确认再点；⑤ 三步完成后告诉我怎么取消续订保底。

### 只想查某个具体档位

> 加载 google-ai-offer-subscription。用 `ultra0_patched.py --list --allow-paid --sku <SKU>` 只查 `<SKU>` 这个商品在这个号上有没有 offer，结果给我，别下单。

**给 Agent 的三个铁律（提示词里最好带上）**：
1. 账号、卡都由我自己在模拟器和 Play 里弄好，你不碰密码/卡号。
2. 任何「要花钱/会改订阅」的收银台，**拉起来后先截图给我看金额，我确认了你才能点**；脚本自己不许自动点订阅。
3. 三步流程必须走完——每步付款后下一步开头先验收上一步，验收不过就停，不许拿半截状态当成功。

## 上游与许可

- `scripts/ultra0.py` 来自公开项目 `github.com/gylive/google-ultra`，按其原许可使用；本仓库的补丁、文档与辅助脚本为 MIT（见 LICENSE）。
- 本仓库不包含任何账号、邮箱、卡号、设备标识、token 或运行报告；运行产生的 `ultra0-report/` 与截图已被 `.gitignore` 排除，请勿提交。

## 免责声明

本工具仅供个人学习与自动化操作自有账号使用。作者不对优惠资格、服务方政策变化、账号风险或任何费用承担责任。付费档必须经使用者明确知情同意。
