---
name: google-ai-offer-subscription
description: 在安卓模拟器（MuMu）上通过 Google Play 结算库查询并开通 Google AI Pro/Ultra 的隐藏免费试用或促销 offer，支持订阅升级叠加（12+6+6 个月）。当用户提到 Google AI 优惠、Pro 免费、Ultra 一折、试用叠加、Play 收银台、MuMu 领 Google 会员时使用。
license: MIT
compatibility: Agent Skills 通用规范（OpenCode / Claude Code / Codex CLI 等）
---

# Google AI 优惠订阅（MuMu + Frida）

在已 root 的安卓模拟器上，用 Frida 注入 Google One 进程调用 Play 的 BillingClient，查询**隐藏 offer**（普通页面看不到），拉起收银台，在确认 ¥0 后订阅；支持用订阅升级模式把多个免费档叠加到最长 24 个月。

> ⚠️ 适用范围与风险：仅用于**用户自己的账号、自己的设备、自己的付款方式**。优惠是否可领由 Google 按账号画像投放，本 skill 不保证成功、不绕过付费墙。付费档（非 ¥0）必须由用户明确同意后才可确认。使用前请自行评估是否符合相关服务条款。

## 何时使用

- 用户想查自己的 Google 账号有没有 Pro 免费 12 个月 / Ultra 1 折等隐藏优惠
- 想把已到手的免费档叠加延长（12 个月 + 6 个月 × 2 = 24 个月）
- 调试 Play Billing 流程、验证订阅状态

## 硬护栏（必须遵守）

1. **绝不收集或写入凭据**：账号密码、2FA、卡号、offer token 不写入任何文件；使用 `--no-add --no-switch`（账号由用户在模拟器内自行登录）
2. **写操作前必须人工核对**：下单/叠加前，读屏或截图确认收银台显示套餐名正确 + 金额为 ¥0/免费试用；弹窗出现时把看到的内容告诉用户
3. **非 ¥0 一律不点订阅**，除非用户明确授权付费档
4. **每次叠加后必须验收**：读订阅页「下次付款日期」，未 +6 个月则停止后续叠加
5. 任何取消订阅操作都要用户明确同意（默认保留订阅，靠到期提醒处理）
6. `--force` 仅用于新号读屏读不到账号的场景，**使用前必须确认设备里只有目标账号一个 Google 账号**（`adb shell dumpsys account | grep name=`），否则可能跑错号

## 工作流程

### 流程 A：免费试用查询/叠加（ultra0_patched.py）

1. 读 `references/setup.md`，确认环境前置条件已满足（模拟器/root/frida/Google 登录/绑卡/手机 UI 密度）
2. 读 `references/workflow.md` 获取完整命令序列和参数说明
3. 连接与自检：`adb connect <ADB_HOST>:<ADB_PORT>` → `python scripts/ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --check`
4. 清场：强停 `com.android.vending` 与 `com.google.android.apps.subscriptions.red`（否则账号读屏会失败）
5. 查询（零风险）：`--list --plan pro12` 看免费档；`--list --plan 5x|20x --allow-paid --sku <SKU>` 看 Ultra 促销
6. 下单/叠加：`--plan pro12` → `--plan pro6 --stack` → `--plan pro6b --stack`
7. 每步按硬护栏核对，完成后读订阅页日期并截图留档（本地存，勿上传）

### 流程 B：30GB+Gmail 三步升级到 Ultra（plan_a_upgrade.py）—— 实测可用

这是在本机（Android 15 / MuMu / Billing 9.1.0）上**实测成功**的升级路径：先买一个便宜的「30GB + Gmail 专业版」组合，再用 Play 的 **Item 级替换（Billing 9.1.0 `SubscriptionProductReplacementParams`）**把 Gmail 那一项换成 Ultra 30TB，最后移除 30GB 只留 Ultra。全程今天不扣 Ultra 的钱，权益立即生效，下期（约一个月后）才按 Ultra 价扣款；到期前取消续订即可「白嫖」当前周期。

> **必须用美区（US）结算账号**：这套三步的商品 `g1.30gb` / `g1.workspace_addon` / `g1.ai.pro` 是美区 Play SKU。日区等其它区商品 ID 和价格体系不同，脚本写死美区，跑不了。账号还必须是「从没订阅过 Google One」的全新号（第 1 步前提）。

**三步（必须三步都走完，缺一不可）**：

| 步 | 命令 | 做什么 | 成功判据 |
|---|---|---|---|
| 1 initial | `--stage initial` | 拉起「30GB + Gmail 专业版」收银台（约 US$2.89/月） | 订阅含 `{g1.30gb, g1.workspace_addon}` |
| 2 add-ultra | `--stage add-ultra` | 保留 30GB，用 `g1.ai.pro` 替换 Gmail 项（WITHOUT_PRORATION） | 订阅含 `{g1.30gb, g1.ai.pro}` 且 Gmail 已移除；收银台今天 $0、下期按组合价扣 |
| 3 strip-base | `--stage strip-base` | 移除 30GB，只留 Ultra（Ultra 项 KEEP_EXISTING，30GB 不提交） | 库内订阅有变化且含 Ultra；订阅页「方案变更」+ 下次付款为纯 Ultra 价（30GB 到期生效，需人工核对） |

**关键实现要点（都是实测踩坑修正）**：
- 第 1 步默认选「单阶段普通付费 P1M offer」（30GB $0.89 + Gmail $2.00），不是免费档——免费档每个号基本只能用一次，且免费试用号常被批量清退，付费起点更稳。
- 第 2 步替换必须用 **item 级 `replaceFrom=g1.workspace_addon` + `WITHOUT_PRORATION`**；不要在 `SubscriptionUpdateParams` 上再设 replacementMode，否则报错 code 5（两处模式不能同时设）。
- **第 3 步绝不能用「只下 Ultra、keep:False」的原版做法**，会撞 `ITEM_ALREADY_OWNED`（收银台报「你已拥有此内容」）。正确做法：只提交 Ultra 项并设 **KEEP_EXISTING**，30GB 不提交 = 被移除；外层 `SubscriptionUpdateParams` 只带 `oldToken`，不设 replacementMode。
- 移除 30GB 是**到期生效**（下个周期才变纯 Ultra），当前周期订阅页仍显示「30GB + Ultra」+「方案变更」属正常过渡。
- 每步 `run_stage` 只做「验收上一步 → 拉起收银台 → 退出」，付款由你在设备上亲自完成；**下一步开头的 `precheck_prereq` 会从 Play 库回查上一步是否真的成功**（第 2 步要求当前恰为 `{30GB,Gmail}`、第 3 步要求含 Ultra），不成功即退出码 3，绝不带着残缺状态往下走（这是「三步必须走完」的保障）。注意：脚本只核对「库内订阅商品集合」，**收银台价格、权益同步、30GB 到期移除仍须你人工核对**。
- 必须用 `modules/module_910.apk`（Billing 9.1.0），老脚本 `ultra0_patched.py` 是 Purchase 级旧 API，做不了 item 级替换。

**典型命令**（每步独立运行；第 2/3 步开头会自动验收上一步是否真的成功，失败即停）：
```
python scripts/plan_a_upgrade.py --stage inspect    --serial 127.0.0.1:16384   # 注入读取 offer（不下单）
python scripts/plan_a_upgrade.py --stage status     --serial 127.0.0.1:16384   # 看当前进度/该跑哪步
python scripts/plan_a_upgrade.py --stage initial    --serial 127.0.0.1:16384   # 第1步：拉起 30GB+Gmail 收银台
python scripts/plan_a_upgrade.py --stage add-ultra  --serial 127.0.0.1:16384   # 第2步：先验收第1步，再拉起换 Ultra 收银台
python scripts/plan_a_upgrade.py --stage strip-base --serial 127.0.0.1:16384   # 第3步：先验收第2步，再拉起移除 30GB 收银台
```

**工作方式（关键）**：每一步脚本只做「验收上一步 → 拉起收银台 → 退出」，**下单付款由你在设备上亲自完成**（脚本从不点订阅）。你付完款，再跑下一步；下一步开头的 `precheck_prereq` 会从 Play 库回查上一步是否真的成功（第 2 步要求当前恰为 `{30GB,Gmail}`、第 3 步要求含 Ultra），**不成功就退出码 3、绝不带着残缺状态往下走**。这样即使某步在收银台取消了，下一步也会被拦住，保证「三步都走完」。

**收尾提醒**：下期约一个月后按 Ultra 价扣款（30GB+Ultra 期间 $200.88，变纯 Ultra 后 $199.99）。要「白嫖」就在到期日之前到 Play 订阅页取消续订（取消后权益保留到当期结束）。

## 常见故障

见 `references/troubleshooting.md`：Java.choose 符号缺失（必须用 patched 版）、wrong_account（Play 停在详情页）、双栏价格误判（人工核对）、Google 组件 enabled=0、Pad UI（密度）、$1 预授权等。

## 文件说明

- `scripts/ultra0.py`：上游公开脚本原始版（来源 github.com/gylive/google-ultra）
- `scripts/ultra0_patched.py`：在本机 Android 15 模拟器上实测修复版（修复 `Java.choose` 的 libart 符号缺失）——免费试用查询/叠加用这个
- `scripts/plan_a_upgrade.py`：**实测可用的三步升级到 Ultra**（30GB+Gmail → 30GB+Ultra → 纯 Ultra，Billing 9.1.0 Item 级替换）——见上面「流程 B」
- `modules/module_910.apk`：Billing 9.1.0 计费模块（plan_a_upgrade.py 的 item 级替换依赖它，缺它无法替换）
- `scripts/patch_ultra.py`：把原始版重新打补丁的脚本（升级上游后重跑）
- `scripts/device_probe.py`：adb 连接、root、frida、屏幕参数只读探测
- `scripts/read_screen.py`：uiautomator 读屏 / 截图辅助
- `references/`：环境准备、命令流程、故障排查
