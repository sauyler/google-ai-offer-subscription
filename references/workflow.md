# 完整命令流程

所有命令在 `scripts/` 目录执行（或把脚本路径写全）。`<YOUR_GMAIL>` 等占位符自行替换。

## 0. 连接与自检

```
adb connect <ADB_HOST>:<ADB_PORT>
python ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --check
```

全绿项：设备连接、root 提权、frida、计费模块、Play 进程。

## 1. 清场（重要）

工具的 `current_play_account()` 用读屏找 Play 主页的「账号和设置」按钮里的邮箱。若 Play 停在订阅详情页等页面，会读成"未知"导致 `wrong_account` 中止。每次跑之前：

```
adb shell am force-stop com.android.vending
adb shell am force-stop com.google.android.apps.subscriptions.red
```

## 2. 查询 offer（零风险，不消耗资格）

```
# 查 Pro 免费档（12 个月 + 6 个月 ×3）
python ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --list --plan pro12

# 查 Ultra 20TB / 30TB 档
python ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --list --plan 5x --allow-paid
python ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --list --plan 20x --allow-paid

# 精确查某个促销 SKU（返回 offers: [] = 该账号无此优惠）
python ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --list --allow-paid --sku <SKU>
```

报告写入 `ultra0-report/*.json`（含本次运行的 offer 明细；**勿分享该文件**）。

## 3. 下单与叠加（¥0 才确认）

```
# 第 1 步：开通 12 个月免费
python ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --plan pro12

# 第 2 步：叠加 +6 个月（读当前 purchaseToken，CHARGE_FULL_PRICE 升级模式）
python ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --plan pro6 --stack

# 第 3 步：再叠加 +6 个月（用另一个 offer 档）
python ultra0_patched.py --account <YOUR_GMAIL> --no-add --no-switch --plan pro6b --stack
```

成功标志：日志出现「已拉起收银台」「已确认 0 元订阅」。

**人工核对点（重要）**：工具的 `confirm_zero` 用正则匹配价格，Play 的双栏价格排版（"今天 ¥0 / 2027年 $19.99"）**经常**被误判为收费而不点（实测叠加步骤几乎每次都误判，日志会出现「当前金额 US$19.99，不是 0 元，不点确认」——这通常是误报）。弹窗出现时必须读屏/截图核对：套餐名正确 + 今天免费 + 有折算天数字样；确认无误后**人工点订阅**。点完再读订阅页日期验收，不要只看脚本日志。

## 4. 验收

```
adb shell am start -a android.intent.action.VIEW -d 'https://play.google.com/store/account/subscriptions'
```

读屏找「下次付款金额/日期」。每叠加成功一次，日期应 +6 个月。截图留档（本地保存，勿上传）。

## 5. 参数速查

| 参数 | 含义 |
|---|---|
| `--no-add` | 跳过自动加号，**必须用**，否则弹 Google 登录页 |
| `--no-switch` | 不自动切号，只校验当前 Play 账号匹配 |
| `--force` | 跳过 Play 账号读屏校验（新号界面读不到邮箱时用）。**前提**：设备里只有目标账号一个 Google 账号，先用 `adb shell dumpsys account \| grep name=` 确认，否则可能跑错号 |
| `--list` | 只查询不下单（零风险） |
| `--stack` | 订阅升级叠加（读旧 purchaseToken） |
| `--plan pro12 / pro6 / pro6b / pro6c` | Pro 各免费档 |
| `--plan 5x / 20x` | Ultra 20TB / 30TB 档 |
| `--allow-paid` | 允许付费促销 offer（默认只追 ¥0） |
| `--sku <ID>` | 精确指定商品 ID |

## 6. 收尾

- 每次下单/叠加会触发约 $1 的卡预授权，数日内自动退回，无需操作
- 自动续费默认保留；Google 会在到期前 7 天邮件提醒，到时由用户决定是否取消

# 流程 B：30GB+Gmail 三步升级到 Ultra（plan_a_upgrade.py）

**实测可用**（美区全新号）。核心是用 Play Billing 9.1.0 的 Item 级替换，把「Gmail 专业版」那一项换成 Ultra 30TB，今天不扣 Ultra 的钱、权益立即生效，下期才扣。

## 前提（缺一不可）
- 美区（US）结算账号；从没订阅过 Google One 的全新号
- 设备已 root、frida-server 可用、已推 `modules/module_910.apk`（脚本首次会自动推）
- 目标号里没有别的 Google 账号残留（`adb shell dumpsys account | grep name=` 只应看到目标号）

## 命令
```
python scripts/plan_a_upgrade.py --stage inspect     --serial <设备>   # 注入读取 offer（不下单）
python scripts/plan_a_upgrade.py --stage status      --serial <设备>   # 看当前进度/该跑哪步
python scripts/plan_a_upgrade.py --stage initial     --serial <设备>   # 第1步：拉起 30GB+Gmail 收银台（约 $2.89/月，付费）
python scripts/plan_a_upgrade.py --stage add-ultra   --serial <设备>   # 第2步：先验收第1步，再拉起换 Ultra 收银台
python scripts/plan_a_upgrade.py --stage strip-base  --serial <设备>   # 第3步：先验收第2步，再拉起移除 30GB 收银台
```

## 工作方式（关键）
每步脚本只做「验收上一步 → 拉起收银台 → 退出」，**付款由你在设备上亲自完成**（脚本从不点「订阅」）。付完款跑下一步，下一步开头的 `precheck_prereq` 从 Play 库回查上一步是否真的成功，不成功即退出码 3、不往下走。

## 每步要点与成功判据
| 步 | 收银台应显示 | 成功判据（下一步开头的自动验收） |
|---|---|---|
| initial | 30GB + Gmail Professional Add On，今天按组合价付费（示例 US$2.89/月） | 当前订阅恰为 `{g1.30gb, g1.workspace_addon}` |
| add-ultra | 30GB + Ultra(30TB)，**无「今天」扣款行**，显示将来某日开始的组合价；提示「将移除 Gmail Add On」 | 当前订阅恰为 `{g1.30gb, g1.ai.pro}`（Gmail 已移除） |
| strip-base | Ultra(30TB)，显示将来的纯 Ultra 价（示例 US$199.99）；页面出现「方案变更」 | 当前含 `g1.ai.pro`；**30GB 是否到期移除必须人工到订阅页看「方案变更」** |

价格与日期只作示例，**以收银台/订阅页实际为准**。

## 已知坑（都已修正，别退回去）
- **第二步收银台弹「我们无法更改您的订阅方案」，但 `launchBillingFlow` 返回 code=0** → 这是 **Play 服务端拦截**，不是参数错误（社区 2026-12-04 起普遍反馈「$2.89 Ultra 替换 SKU 被拉闸」）。**别重试、别改参数**，先去 Play 订阅页关掉「30GB+Gmail」基础订阅的自动续订（免得下期白扣 $2.89），再判断是否等 Google 松动。
- **基础订阅 `autoRenewing: false`（已取消续订）** → 第二步替换会被拒。先在 Play 恢复自动续订、确认 `library.db` 里变回 true，再拉第二步。（恢复后该订阅会照常扣费，Ultra 到手后再按需取消。）
- **第 3 步不能「只下 Ultra + keep:False」** → 撞 `ITEM_ALREADY_OWNED`，收银台报「你已拥有此内容」，30GB 移不掉。正确：只提交 Ultra 且设 **KEEP_EXISTING**，30GB 不提交；外层只带 oldToken、不设 replacementMode。
- **第 2 步不要在 SubscriptionUpdateParams 上设 replacementMode** → 与 item 级替换冲突，报 code 5。只保留 item 级 `replaceFrom + WITHOUT_PRORATION`。
- **`ITEM_ALREADY_OWNED`（code 7）**：把已在订阅里的商品再「当新商品买」就会触发；凡是「保留已在订阅里的项」都要用 KEEP_EXISTING，而不是重复下单。
- 脚本每步拉收银台后**默认等你按回车才回查**；回查不通过就停在该步、返回码 3，不会带着残缺状态进下一步（保证「三步都走完」）。
- 移除 30GB 是**到期生效**：当前周期内订阅页仍显示「30GB + Ultra」+「方案变更」，属正常，不必重跑。

## 收尾（重要）
- 三步完成后，订阅是「30GB + Ultra」的组合：下期按「组合价」扣款（30GB 的月费 + Ultra 月费，示例约 US$200.88）；30GB 移除到期生效后，下下期起变「纯 Ultra 价」（示例约 US$199.99）。具体金额与日期**以订阅页实际显示为准**，脚本不写死。
- **想白嫖当前周期**：在下次付款日（收银台/订阅页显示的日期）之前，到 Play 订阅页**由你自己**取消续订；取消后权益保留到当期结束，不扣 Ultra 的钱。（取消是可逆操作，取消后仍可重新订阅，但当前周期权益以最终页面为准。）
- **人工验收范围**：脚本自动核对的只是「库内订阅商品/订单相对上一步发生了变化」，不保证收银台显示的价格、权益同步、30GB 到期移除一定按预期。这些必须你到 Play 订阅页 / Gemini / Antigravity 亲自确认。
- 若中途某步失败：脚本会停在该步（退出码 3）。核对后用对应 `--stage` 单步续跑，不要从 initial 重来（会重置 token 链）。
- **风险提示**：这是利用 Play 计费规则的非常规升级，不等于 Google 认可；用主力号操作需自担账号风控风险。
