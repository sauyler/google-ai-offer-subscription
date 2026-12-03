#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Plan A 三步升级：30GB+Gmail -> 30GB+Ultra -> Ultra。

基于实测验证过的流程（Billing 9.1.0 Item 级替换 API）：
  第 1 步 initial：   30GB + Gmail Professional Add On（普通付费档，约 US$2.89/月）
  第 2 步 add-ultra： 保留 30GB，用 g1.ai.pro 替换 Gmail 项（WITHOUT_PRORATION，今天 $0）
  第 3 步 strip-base：移除 30GB，只留 Ultra（Ultra 项设 KEEP_EXISTING，不提交 30GB）

关键点（实测踩坑修正）：
  - 第 3 步不能用「只下 Ultra、keep:False」的原版做法，会撞 ITEM_ALREADY_OWNED（收银台报「你已拥有此内容」）。
    正确做法：只提交 Ultra 项并设 KEEP_EXISTING，30GB 不提交 = 被移除；外层只带 oldToken，不设 replacementMode。
  - 第 2 步替换要用 item 级 replaceFrom + WITHOUT_PRORATION；不要再在 SubscriptionUpdateParams 上设模式，否则冲突报错 code 5。
  - 每步只拉起 Play 收银台，绝不自动点订阅；由用户核对金额后亲自点「订阅」，再回来跑下一步。
  - token 实时从 Play 的 library.db 读取，不依赖状态文件。
  - item 级替换依赖 modules/module_910.apk（Billing 9.1.0），需先推送到设备并 Frida 注入 Google One。

用法（在 skill/scripts 目录执行，或写全脚本路径）：
  python plan_a_upgrade.py --stage inspect      # 只读：列 offer 与当前订阅（零风险）
  python plan_a_upgrade.py --stage initial      # 第 1 步：拉起 30GB+Gmail 收银台
  python plan_a_upgrade.py --stage add-ultra     # 第 2 步：拉起 30GB+Ultra 收银台（需已有 30GB+Gmail 订阅）
  python plan_a_upgrade.py --stage strip-base    # 第 3 步：拉起 纯 Ultra 收银台（需已有 30GB+Ultra 订阅）
  python plan_a_upgrade.py --stage auto          # 依次跑三步（每步拉收银台后停止，等你付款确认）

可选：
  --serial 127.0.0.1:16416   指定设备（默认自动取 adb devices 第一台）
  --frida-port 27042
"""

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PKG = "com.google.android.apps.subscriptions.red"
VENDING = "com.android.vending"

BASE_SKU = "g1.30gb"
GMAIL_SKU = "g1.workspace_addon"
ULTRA_SKU = "g1.ai.pro"
WITHOUT_PRORATION = 3

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
MODULE_APK = SKILL_ROOT / "modules" / "module_910.apk"
MODULE_REMOTE = "/data/local/tmp/module_910.apk"

ADB = None
SERIAL = None
FRIDA_PROC = None
FRIDA_PORT = 27042

ADB_CANDIDATES = [
    "adb.exe", "adb",
    r"C:\Program Files\Netease\MuMu\nx_device\15.0\shell\adb.exe",
    r"C:\Program Files\Netease\MuMu\nx_main\adb.exe",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
]


# ---------------------------------------------------------------- 设备 / adb

def find_adb():
    for c in ADB_CANDIDATES:
        if not c:
            continue
        if c in ("adb", "adb.exe") or Path(c).exists():
            try:
                subprocess.run([c, "version"], capture_output=True, timeout=5)
                return c
            except Exception:
                continue
    sys.exit("找不到 adb，请安装 platform-tools 并加入 PATH")


def sh(*args, timeout=60, check=False):
    cmd = [ADB] + (["-s", SERIAL] if SERIAL else []) + list(args)
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "ignore")[:300])
    return r.stdout.decode("utf-8", "ignore").strip()


def sh_raw(*args, timeout=60):
    """不附加 -s 的原始 adb 调用，用于 devices / connect 这类全局命令。"""
    r = subprocess.run([ADB] + list(args), capture_output=True, timeout=timeout)
    return r.stdout.decode("utf-8", "ignore").strip()


def pick_device():
    """确定目标设备。若已通过 --serial 显式指定，则只校验它在线、绝不改写；否则自动发现，但多台设备时拒绝开始购买流程（避免误操作别的设备）。"""
    global SERIAL
    out = sh_raw("devices")
    lines = [l for l in out.splitlines()[1:] if "\tdevice" in l]
    if not lines:
        for port in ("16384", "7555", "16416", "62001", "21503", "5555"):
            try:
                sh_raw("connect", "127.0.0.1:%s" % port, timeout=10)
            except Exception:
                pass
            out = sh_raw("devices")
            lines = [l for l in out.splitlines()[1:] if "\tdevice" in l]
            if lines:
                break
    if not lines:
        sys.exit("没有检测到设备；请启动模拟器并开启 ADB 调试")

    online = [l.split("\t")[0] for l in lines]
    if SERIAL:
        if SERIAL not in online:
            sys.exit("显式指定的设备 %s 不在线（在线：%s）；请检查端口或重新 adb connect" % (SERIAL, online))
        print("   使用显式指定设备：%s" % SERIAL, flush=True)
        return
    if len(online) > 1:
        sys.exit("检测到多台设备：%s。请用 --serial 明确指定要操作的一台，拒绝自动选择以避免误操作" % online)
    SERIAL = online[0]
    print("   设备已连接：%s" % SERIAL, flush=True)


def ensure_root():
    uid = sh("shell", "id", timeout=15)
    if "uid=0" not in uid:
        try:
            sh("root", timeout=20)
            time.sleep(2)
            uid = sh("shell", "id", timeout=15)
        except Exception:
            pass
    if "uid=0" not in uid:
        sys.exit("设备没有 root；请在模拟器设置里开启 ROOT 并重启")


def clear_proxy():
    proxy = sh("shell", "settings get global http_proxy")
    if proxy and proxy not in ("null", ":0"):
        sh("shell", "settings put global http_proxy :0")
        print("   已清除设备代理（原为 %s）" % proxy, flush=True)


def ensure_vending():
    if sh("shell", "pidof %s" % VENDING):
        return
    sh("shell", "monkey -p %s -c android.intent.category.LAUNCHER 1" % VENDING, timeout=30)
    for _ in range(20):
        time.sleep(1)
        if sh("shell", "pidof %s" % VENDING):
            time.sleep(2)
            return
    print("   [!] Play 商店未启动，请手动打开后重试", flush=True)


def launch_app():
    sh("shell", "am force-stop %s" % PKG)
    time.sleep(1)
    sh("shell", "monkey -p %s -c android.intent.category.LAUNCHER 1" % PKG)
    for i in range(25):
        time.sleep(1)
        pid = sh("shell", "pidof %s" % PKG)
        if pid.strip().isdigit():
            if i >= 3:
                time.sleep(2)
            return int(pid)
    sh("shell", "am start -n %s/%s.LauncherActivity" % (PKG, PKG))
    for _ in range(10):
        time.sleep(1)
        pid = sh("shell", "pidof %s" % PKG)
        if pid.strip().isdigit():
            time.sleep(2)
            return int(pid)
    return 0


def kill_frida():
    sh("shell", "ps -A | grep frida | awk '{print $2}' | xargs -r kill -9")


def stop_frida_server():
    global FRIDA_PROC
    if FRIDA_PROC and FRIDA_PROC.poll() is None:
        try:
            FRIDA_PROC.terminate()
            FRIDA_PROC.wait(timeout=3)
        except Exception:
            try:
                FRIDA_PROC.kill()
            except Exception:
                pass
    FRIDA_PROC = None
    kill_frida()


def ensure_frida_server(port):
    global FRIDA_PROC
    stop_frida_server()
    import frida
    version = frida.__version__
    remote = "/data/local/tmp/frida-server-%s" % version
    if not sh("shell", "ls %s 2>/dev/null" % remote):
        # 尝试用已存在的无版本号 frida-server 复制
        if sh("shell", "ls /data/local/tmp/frida-server 2>/dev/null"):
            sh("shell", "cp /data/local/tmp/frida-server %s && chmod 755 %s" % (remote, remote))
        else:
            abi = sh("shell", "getprop ro.product.cpu.abi") or "arm64-v8a"
            arch = {"arm64-v8a": "arm64", "armeabi-v7a": "arm", "x86_64": "x86_64", "x86": "x86"}.get(abi, "arm64")
            import lzma, urllib.request
            url = ("https://github.com/frida/frida/releases/download/%s/frida-server-%s-android-%s.xz"
                   % (version, version, arch))
            print("   下载 %s" % url, flush=True)
            packed = Path(tempfile.gettempdir()) / "plan-a-frida.xz"
            raw = Path(tempfile.gettempdir()) / "plan-a-frida"
            with urllib.request.urlopen(url, timeout=120) as resp, open(packed, "wb") as t:
                t.write(resp.read())
            with lzma.open(packed, "rb") as s, open(raw, "wb") as t:
                t.write(s.read())
            sh("push", str(raw), remote, timeout=180, check=True)
            sh("shell", "chmod 755 %s" % remote, check=True)
    cmd = [ADB] + (["-s", SERIAL] if SERIAL else []) + ["shell", "%s -l 0.0.0.0:%d" % (remote, port)]
    FRIDA_PROC = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        if ":%d" % port in sh("shell", "ss -ltnp | grep %d" % port):
            print("   frida-server %s 已监听 %d" % (version, port), flush=True)
            return
        if FRIDA_PROC.poll() is not None:
            break
        time.sleep(0.5)
    stop_frida_server()
    sys.exit("frida-server 启动失败；请检查 root 与端口")


def push_module():
    if not MODULE_APK.is_file():
        sys.exit("缺少模块 %s（Billing 9.1.0 item 级替换必需）" % MODULE_APK)
    sh("push", str(MODULE_APK), MODULE_REMOTE, timeout=120, check=True)


def ensure_billing_bound(timeout=30):
    """等 Play 的 InAppBillingService 真正绑定给 Google One，避免 billingSetup=BILLING_UNAVAILABLE。

    常见诱因：刚 force-stop 过 Play 商店、设备跑过多个账号、billing 绑定残留。
    做法：重新拉起 Play 商店 -> 打开 Google One（触发绑定）-> 轮询 dumpsys 确认绑定出现。
    """
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            last = sh("shell", "dumpsys activity services %s 2>/dev/null" % VENDING)
        except Exception:
            last = ""
        if "InAppBillingService" in last and PKG in last:
            return True
        # 未绑定时：确保 Play 在跑，再轻拉一次 Google One 触发绑定
        if not sh("shell", "pidof %s" % VENDING).strip().isdigit():
            sh("shell", "monkey -p %s -c android.intent.category.LAUNCHER 1" % VENDING)
        sh("shell", "monkey -p %s -c android.intent.category.LAUNCHER 1" % PKG)
        time.sleep(3)
    return False


# ---------------------------------------------------------------- library.db

def read_purchases():
    remote = "/data/local/tmp/plan_a_library.db"
    local = Path(tempfile.gettempdir()) / "plan_a_library.db"
    # 复制前先删旧副本，避免 cp 失败时误读旧数据；cp 失败即报错，不静默沿用旧快照
    sh("shell", "rm -f %s" % remote)
    sh("shell", "cp /data/data/%s/databases/library.db %s && chmod 600 %s" % (VENDING, remote, remote), check=True)
    sh("pull", remote, str(local), check=True)
    # 用完后清理设备侧副本（不含 token 的残留）
    try:
        sh("shell", "rm -f %s" % remote)
    except Exception:
        pass

    con = sqlite3.connect(str(local))
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(ownership)").fetchall()]
        rows = con.execute("select * from ownership where doc_id like '%g1.%'").fetchall()
    finally:
        con.close()

    result = []
    invalid = 0
    for row in rows:
        d = dict(zip(cols, row))
        raw = d.get("inapp_purchase_data")
        if not isinstance(raw, str):
            invalid += 1
            continue
        try:
            data = json.loads(raw)
        except Exception:
            invalid += 1
            continue
        if not isinstance(data, dict):
            invalid += 1
            continue
        tok = data.get("purchaseToken")
        if not isinstance(tok, str) or not tok:
            invalid += 1
            continue
        prods = data.get("productIds")
        if prods is None and isinstance(data.get("productId"), str):
            prods = [data["productId"]]
        if not isinstance(prods, list) or not prods or not all(isinstance(p, str) and p for p in prods):
            invalid += 1
            continue
        state = data.get("purchaseState")
        try:
            state = int(state) if state is not None else None
        except Exception:
            invalid += 1
            continue
        try:
            ptime = int(data.get("purchaseTime") or 0)
        except Exception:
            ptime = 0
        order = data.get("orderId")
        order = order if isinstance(order, str) else ""
        result.append({
            "products": list(dict.fromkeys(prods)),
            "purchaseToken": tok,
            "purchaseState": state,
            "orderId": order,
            "purchaseTime": ptime,
            "autoRenew": d.get("subs_auto_renewing"),
            "validUntil": d.get("subs_valid_until_time"),
        })
    if invalid:
        print("   [!] library.db 有 %d 条记录无法解析，已跳过（其余 %d 条有效）" % (invalid, len(result)), flush=True)
    return result


def current_subscription():
    rows = [r for r in read_purchases() if r.get("purchaseState") == 0]
    if not rows:
        return None
    return max(rows, key=lambda r: int(r.get("purchaseTime") or 0))


# ---------------------------------------------------------------- Frida JS

FRIDA_JS = r'''// Plan A：Billing 9.1.0 Item 级替换，只构造参数并拉起收银台，不自动确认。
var dexLoader = null, ctxRef = null, clientRef = null;
var pdMap = {}, replacementParamsClass = null, billingReady = false, pending = [];
var KEEP_EXISTING = 6;
function L(v) { Java.classFactory.loader = v; }
function S(o) { send(o); }

function getActivity() {
  L(null);
  try {
    var AT = Java.use("android.app.ActivityThread");
    var Activity = Java.use("android.app.Activity");
    var it = AT.currentActivityThread().mActivities.value.values().iterator();
    while (it.hasNext()) {
      var rec = it.next();
      var f = rec.getClass().getDeclaredField("activity");
      f.setAccessible(true);
      var a = Java.cast(f.get(rec), Activity);
      if (!a.isFinishing() && !a.isDestroyed()) return a;
    }
  } catch (e) { S({ev: "error", where: "getActivity", message: String(e)}); }
  return null;
}

function queryProducts(products) {
  L(dexLoader);
  var Product = Java.use("com.android.billingclient.api.QueryProductDetailsParams$Product");
  var Params = Java.use("com.android.billingclient.api.QueryProductDetailsParams");
  var Listener = Java.use("com.android.billingclient.api.ProductDetailsResponseListener");
  var cb = Java.registerClass({name: "pa.Q" + Date.now(), implements: [Listener], methods: {
    onProductDetailsResponse: function(result, detailsOrList) {
      try {
        L(dexLoader);
        var list = detailsOrList;
        if (detailsOrList && detailsOrList.getProductDetailsList) list = detailsOrList.getProductDetailsList();
        var code = result.getResponseCode();
        if (code !== 0) { S({ev: "error", where: "queryProducts", code: code, message: String(result.getDebugMessage() || "")}); return; }
        var PD = Java.use("com.android.billingclient.api.ProductDetails");
        var Offer = Java.use("com.android.billingclient.api.ProductDetails$SubscriptionOfferDetails");
        var Phase = Java.use("com.android.billingclient.api.ProductDetails$PricingPhase");
        var rows = [];
        pdMap = {};
        for (var i = 0; list && i < list.size(); i++) {
          var pd = Java.cast(list.get(i), PD);
          var pid = String(pd.getProductId());
          pdMap[pid] = pd;
          var offers = pd.getSubscriptionOfferDetails();
          if (!offers) continue;
          for (var j = 0; j < offers.size(); j++) {
            var offer = Java.cast(offers.get(j), Offer);
            var pl = offer.getPricingPhases().getPricingPhaseList();
            var phases = [];
            for (var k = 0; k < pl.size(); k++) {
              var ph = Java.cast(pl.get(k), Phase);
              phases.push({micros: String(ph.getPriceAmountMicros()), period: String(ph.getBillingPeriod()), formatted: String(ph.getFormattedPrice())});
            }
            rows.push({product: pid, id: String(offer.getOfferId()), token: String(offer.getOfferToken()), phases: phases});
          }
        }
        S({ev: "offers", rows: rows});
      } catch (e) { S({ev: "error", where: "onProductDetails", message: String(e)}); }
    }
  }});
  var arr = Java.use("java.util.ArrayList").$new();
  for (var i = 0; i < products.length; i++) arr.add(Product.newBuilder().setProductId(products[i]).setProductType("subs").build());
  clientRef.queryProductDetailsAsync(Params.newBuilder().setProductList(arr).build(), cb.$new());
}

function launch(message) {
  S({ev: "launch_stage", detail: "begin"});
  L(dexLoader);
  if (!replacementParamsClass) throw new Error("需要 Billing 9.1.0 Item 级替换 API");
  var PDP = Java.use("com.android.billingclient.api.BillingFlowParams$ProductDetailsParams");
  var BFP = Java.use("com.android.billingclient.api.BillingFlowParams");
  var list = Java.use("java.util.ArrayList").$new();
  for (var i = 0; i < message.items.length; i++) {
    var item = message.items[i];
    var pd = pdMap[item.product];
    if (!pd) throw new Error("ProductDetails 未加载：" + item.product);
    var b = PDP.newBuilder().setProductDetails(pd);
    if (item.keep) {
      var kept = replacementParamsClass.newBuilder().setOldProductId(item.product).setReplacementMode(KEEP_EXISTING).build();
      b = b.setSubscriptionProductReplacementParams(kept);
    } else {
      if (!item.offerToken) throw new Error("缺少 offerToken：" + item.product);
      b = b.setOfferToken(item.offerToken);
      if (item.replaceFrom) {
        var rep = replacementParamsClass.newBuilder().setOldProductId(item.replaceFrom).setReplacementMode(item.replacementMode).build();
        b = b.setSubscriptionProductReplacementParams(rep);
      }
    }
    list.add(b.build());
  }
  var flow = BFP.newBuilder().setProductDetailsParamsList(list);
  if (message.oldToken) {
    var SUP = Java.use("com.android.billingclient.api.BillingFlowParams$SubscriptionUpdateParams");
    var u = SUP.newBuilder().setOldPurchaseToken(message.oldToken);
    if (message.replacementMode) u = u.setSubscriptionReplaceMode(message.replacementMode);
    flow = flow.setSubscriptionUpdateParams(u.build());
  }
  S({ev: "launch_stage", detail: "params_built", items: message.items.length});
  var params = flow.build();
  var act = getActivity();
  if (!act) { S({ev: "error", where: "launch", message: "没有可用 Activity"}); return; }
  L(null);
  var Handler = Java.use("android.os.Handler"), Looper = Java.use("android.os.Looper"), Runnable = Java.use("java.lang.Runnable");
  var runner = Java.registerClass({name: "pa.R" + Date.now(), implements: [Runnable], methods: {
    run: function() {
      try {
        L(dexLoader);
        var Activity = Java.use("android.app.Activity");
        var r = clientRef.launchBillingFlow(Java.cast(act, Activity), params);
        S({ev: "launched", stage: message.stage, code: r.getResponseCode(), message: String(r.getDebugMessage() || "")});
      } catch (e) { S({ev: "error", where: "launchBillingFlow", message: String(e)}); }
    }
  }});
  Handler.$new(Looper.getMainLooper()).post(runner.$new());
}

function boot() {
  Java.perform(function() {
    try {
      L(null);
      ctxRef = Java.use("android.app.ActivityThread").currentApplication().getApplicationContext();
      var Dex = Java.use("dalvik.system.DexClassLoader");
      dexLoader = Dex.$new(MODULE_REMOTE, ctxRef.getCodeCacheDir().getAbsolutePath(), null, ctxRef.getClassLoader());
      L(dexLoader);
      var BC = Java.use("com.android.billingclient.api.BillingClient");
      var PL = Java.use("com.android.billingclient.api.PurchasesUpdatedListener");
      var listener = Java.registerClass({name: "pa.L" + Date.now(), implements: [PL], methods: {
        onPurchasesUpdated: function(result, purchases) { S({ev: "purchase_cb", code: result.getResponseCode(), message: String(result.getDebugMessage() || "")}); }
      }});
      var builder = BC.newBuilder(ctxRef).setListener(listener.$new());
      try { var Pending = Java.use("com.android.billingclient.api.PendingPurchasesParams"); builder.enablePendingPurchases(Pending.newBuilder().enableOneTimeProducts().build()); }
      catch (_) { try { builder.enablePendingPurchases(); } catch (_) {} }
      clientRef = builder.build();
      try { replacementParamsClass = Java.use("com.android.billingclient.api.BillingFlowParams$ProductDetailsParams$SubscriptionProductReplacementParams"); }
      catch (_) { replacementParamsClass = null; }
      var SL = Java.use("com.android.billingclient.api.BillingClientStateListener");
      var sl = Java.registerClass({name: "pa.S" + Date.now(), implements: [SL], methods: {
        onBillingSetupFinished: function(result) {
          if (result.getResponseCode() !== 0) { S({ev: "error", where: "billingSetup", code: result.getResponseCode(), message: String(result.getDebugMessage() || "")}); return; }
          if (!replacementParamsClass) { S({ev: "error", where: "billingSetup", message: "未找到 Billing 9.1.0 Item 级替换 API"}); return; }
          billingReady = true;
          S({ev: "ready"});
          for (var i = 0; i < pending.length; i++) handle(pending[i]);
          pending = [];
        },
        onBillingServiceDisconnected: function() { billingReady = false; S({ev: "disconnected"}); }
      }});
      clientRef.startConnection(sl.$new());
    } catch (e) { S({ev: "error", where: "boot", message: String(e)}); }
  });
}

function handle(m) {
  try {
    if (m.action === "query") queryProducts(m.products || []);
    else if (m.action === "launch") launch(m);
  } catch (e) { S({ev: "error", where: String(m.action || "cmd"), message: String(e)}); }
}
function commandHandler(m) { if (!billingReady) pending.push(m); else handle(m); recv("command", commandHandler); }
recv("command", commandHandler);

var tries = 0;
var timer = setInterval(function() {
  try { L(null); var app = Java.use("android.app.ActivityThread").currentApplication(); tries++; if (app || tries > 10) { clearInterval(timer); boot(); } }
  catch (_) { tries++; if (tries > 10) { clearInterval(timer); boot(); } }
}, 400);
setInterval(function() {}, 1000);
'''


class Bridge:
    def __init__(self, port, timeout=90, readonly=False):
        self.port = port
        self.timeout = timeout
        self.readonly = readonly
        self.events = {}
        self.payloads = {}
        self.session = None
        self.script = None

    def __enter__(self):
        import frida
        find_adb()
        pick_device()
        ensure_root()
        if not self.readonly:
            clear_proxy()
            ensure_vending()
        pid = launch_app()
        if not pid:
            raise SystemExit("Google One 进程启动失败")
        try:
            ensure_frida_server(self.port)
            push_module()
            sh("forward", "tcp:%d" % self.port, "tcp:%d" % self.port)
            if not ensure_billing_bound():
                print("   [!] Billing 服务绑定未确认，仍尝试注入（部分设备 dumpsys 不含绑定记录）", flush=True)
            last_err = None
            # Billing 服务可能刚被拉起还没就绪，重试若干次；重试时只重建脚本，不重拉进程
            for attempt in range(5):
                try:
                    time.sleep(4 if attempt == 0 else 3)
                    remote = frida.get_device_manager().add_remote_device("127.0.0.1:%d" % self.port)
                    self.events.clear()
                    self.payloads.clear()
                    self.session = remote.attach(pid)
                    src = FRIDA_JS.replace("MODULE_REMOTE", '"%s"' % MODULE_REMOTE)
                    self.script = self.session.create_script(src)
                    self.script.on("message", self._on_msg)
                    self.script.load()
                    self._wait("ready")
                    return self
                except SystemExit as e:
                    last_err = e
                    try:
                        if self.script: self.script.unload()
                        if self.session: self.session.detach()
                    except Exception:
                        pass
                    self.script = None
                    self.session = None
                    # 确保 Play 与 Google One 都在跑
                    ensure_vending()
                    if not sh("shell", "pidof %s" % PKG).strip().isdigit():
                        pid = launch_app() or pid
                    continue
            if last_err:
                raise last_err
            raise SystemExit("Billing 连接失败")
        except Exception:
            stop_frida_server()
            raise

    def __exit__(self, *a):
        if self.script:
            try: self.script.unload()
            except Exception: pass
        if self.session:
            try: self.session.detach()
            except Exception: pass
        stop_frida_server()

    def _on_msg(self, message, _data):
        if message.get("type") != "send":
            payload = {"ev": "error", "where": "frida", "message": str(message)}
        else:
            payload = message.get("payload") or {}
        ev = payload.get("ev", "")
        if not ev:
            return
        self.payloads[ev] = payload
        if ev in self.events:
            self.events[ev].set()
        if ev == "error":
            for w in self.events.values():
                w.set()

    def _wait(self, ev):
        if ev not in self.payloads and "error" not in self.payloads:
            w = self.events.setdefault(ev, __import__("threading").Event())
            if not w.wait(self.timeout):
                raise SystemExit("等待 Frida 事件超时：%s" % ev)
        if "error" in self.payloads:
            e = self.payloads.pop("error")
            raise SystemExit("Frida 错误(%s)：%s" % (e.get("where"), e.get("message")))
        return self.payloads.get(ev) or {}

    def query(self, products):
        self.events.setdefault("offers", __import__("threading").Event()).clear()
        self.payloads.pop("offers", None)
        self.payloads.pop("error", None)
        self.script.post({"type": "command", "action": "query", "products": products})
        return list(self._wait("offers").get("rows") or [])

    def launch(self, message):
        self.events.setdefault("launched", __import__("threading").Event()).clear()
        self.payloads.pop("launched", None)
        self.payloads.pop("error", None)
        self.script.post({"type": "command", **message})
        return self._wait("launched")


# ---------------------------------------------------------------- 阶段构造

def select_regular(rows, product):
    for r in rows:
        if r.get("product") == product and r.get("token") and len(r.get("phases") or []) == 1:
            ph = r["phases"][0]
            if ph.get("period") == "P1M":
                return r
    raise SystemExit("%s 没有单阶段月付 offer" % product)


def build_message(stage, rows, sub):
    old_token = "" if stage == "initial" else (sub or {}).get("purchaseToken", "")
    if stage != "initial" and not old_token:
        raise SystemExit("没有当前订阅 purchaseToken；请先完成上一步")

    if stage == "initial":
        items = [
            {"product": BASE_SKU, "offerToken": select_regular(rows, BASE_SKU)["token"], "keep": False},
            {"product": GMAIL_SKU, "offerToken": select_regular(rows, GMAIL_SKU)["token"], "keep": False},
        ]
        return {"action": "launch", "stage": stage, "oldToken": "", "items": items, "expectedProducts": [BASE_SKU, GMAIL_SKU]}

    if stage == "add-ultra":
        items = [
            {"product": BASE_SKU, "offerToken": select_regular(rows, BASE_SKU)["token"], "keep": True},
            {"product": ULTRA_SKU, "offerToken": select_regular(rows, ULTRA_SKU)["token"], "keep": False,
             "replaceFrom": GMAIL_SKU, "replacementMode": WITHOUT_PRORATION},
        ]
        return {"action": "launch", "stage": stage, "oldToken": old_token, "items": items, "expectedProducts": [BASE_SKU, ULTRA_SKU]}

    if stage == "strip-base":
        # 只提交 Ultra 并设 KEEP_EXISTING，30GB 不提交 = 被移除；外层不设 replacementMode
        items = [{"product": ULTRA_SKU, "offerToken": select_regular(rows, ULTRA_SKU)["token"], "keep": True}]
        return {"action": "launch", "stage": stage, "oldToken": old_token, "items": items, "expectedProducts": [ULTRA_SKU]}

    raise SystemExit("未知阶段：%s" % stage)


STAGE_PRODUCTS = {
    "initial": [BASE_SKU, GMAIL_SKU],
    "add-ultra": [BASE_SKU, ULTRA_SKU],
    "strip-base": [ULTRA_SKU],
}


def print_offers(rows):
    for r in rows:
        phases = " -> ".join("%s/%s" % (p.get("formatted"), p.get("period")) for p in r.get("phases", []))
        print("%s | %s | %s" % (r.get("product"), r.get("id"), phases), flush=True)


def print_subscription(sub):
    if not sub:
        print("没有查询到活跃订阅。", flush=True)
        return
    # 不输出 purchaseToken（敏感凭据），只输出商品与订单信息
    print("products=%s | orderId=%s | validUntil=%s | autoRenew=%s" % (
        sub.get("products"), sub.get("orderId"),
        sub.get("validUntil"), sub.get("autoRenew")), flush=True)


def snapshot_sub():
    """返回可作基线的订阅快照：(orderId, products_set, token)。读不到返回 None。"""
    sub = current_subscription()
    if not sub:
        return None
    return {
        "orderId": sub.get("orderId") or "",
        "products": set(sub.get("products") or []),
        "token": sub.get("purchaseToken") or "",
    }


STAGE_ORDER = ["initial", "add-ultra", "strip-base"]

# 每步执行前，先验收「上一步」是否真的成功（基于库内商品严格集合）。
# 这样把「三步必须走完」的校验落在下一步开头，无需在同一进程里等待人工输入。
PREREQ = {
    "add-ultra": {"prev": "initial", "prev_products": {BASE_SKU, GMAIL_SKU}},
    "strip-base": {"prev": "add-ultra", "prev_products": {BASE_SKU, ULTRA_SKU}},
}


def precheck_prereq(stage):
    """在第 2/3 步拉起收银台之前，验收上一步是否真的成功。返回 (rc, ok)。"""
    req = PREREQ.get(stage)
    if not req:
        return 0, True
    sub = current_subscription()
    if not sub:
        print("   [X] 上一步（%s）尚未完成：读不到活跃订阅。请先完成上一步再跑 %s。流程停止。"
              % (req["prev"], stage), flush=True)
        return 3, False
    prods = set(sub.get("products") or [])
    if prods != req["prev_products"]:
        print("   [X] 上一步（%s）验收不通过：期望已完成 %s，实际订阅为 %s。请先修复上一步（取消/未付款会停在这）。流程停止。"
              % (req["prev"], sorted(req["prev_products"]), sorted(prods)), flush=True)
        return 3, False
    print("   [OK] 上一步（%s）验收通过：当前订阅 %s。" % (req["prev"], sorted(prods)), flush=True)
    return 0, True


def run_stage(stage, port):
    """单个阶段：验收上一步 -> 拍基线 -> 拉起收银台 -> 退出（由用户在设备上付款）。
    返回 rc。下一步开头的 precheck_prereq 会验收本步是否真的成功。"""
    print("=== 阶段：%s ===" % stage, flush=True)
    with Bridge(port) as bridge:
        # 第 1 步前置：账号必须无有效订阅
        try:
            baseline = snapshot_sub()
        except Exception as e:
            print("   [X] 读取订阅基线失败（无法确认当前是否有订阅），停止。原因：%s" % str(e)[:160], flush=True)
            return 3
        if stage == "initial" and baseline is not None:
            print("   [X] 第 1 步要求「全新、无有效订阅的账号」，但当前已有订阅：%s。"
                  "请勿在已有订阅的号上跑第 1 步。流程停止。" % (sorted(baseline.get("products") or []),), flush=True)
            return 3

        rows = bridge.query(STAGE_PRODUCTS[stage])
        print_offers(rows)
        print_subscription(current_subscription())
        try:
            message = build_message(stage, rows, current_subscription())
        except Exception as e:
            print("   [X] 构造下单参数失败，停止。原因：%s" % str(e)[:160], flush=True)
            return 3
        # 脱敏打印构造意图：不输出 offerToken / oldToken
        safe = {k: v for k, v in message.items() if k not in ("oldToken",)}
        safe["items"] = [
            {kk: vv for kk, vv in it.items() if kk != "offerToken"} for it in message.get("items", [])
        ]
        print("构造：%s" % safe, flush=True)
        launched = bridge.launch(message)
        if launched.get("code") != 0:
            print("   拉起失败：code=%s message=%s" % (launched.get("code"), launched.get("message")), flush=True)
            return 1
        print("   已拉起收银台。请在设备上核对金额后亲自点「订阅」付款。", flush=True)
        if stage == "strip-base":
            print("   [!] 付款后请到 Play 订阅页确认「方案变更」且下次付款为纯 Ultra 价；30GB 到期后不再续费。", flush=True)
        print("   付款完成后，运行下一步（或再次运行本检查）即可验收本步是否成功。", flush=True)
        return 0


def verify_stage(stage, baseline, retries=6, delay=5):
    """相对基线回查该步是否真的成功。不成功返回 False，绝不让残缺状态进入下一步。"""
    expect = {
        "initial": {BASE_SKU, GMAIL_SKU},
        "add-ultra": {BASE_SKU, ULTRA_SKU},
        "strip-base": {ULTRA_SKU},
    }[stage]
    base_order = (baseline or {}).get("orderId") or ""
    base_products = (baseline or {}).get("products") or set()
    for attempt in range(retries):
        sub = current_subscription()
        if not sub:
            # 读不到：可能是读取失败而非真的无订阅，不能据此判定，继续重试
            print("   [!] 暂未读到活跃订阅（可能是读库失败或页面延迟），等待…", flush=True)
            time.sleep(delay)
            continue
        prods = set(sub.get("products") or [])
        order = sub.get("orderId") or ""

        if stage == "initial":
            # 第 1 步：基线必须为 None（本次新建），且商品严格等于目标集合
            ok = (baseline is None) and (prods == expect)
        elif stage == "add-ultra":
            # 第 2 步：商品严格等于 {30gb, ultra}，Gmail 不在，且相对基线确有变化（订单号变化或商品集合变化）
            changed = (prods != base_products) or (bool(order) and bool(base_order) and order != base_order)
            ok = (prods == expect) and (GMAIL_SKU not in prods) and changed
        else:  # strip-base
            # 第 3 步：库内只能看到「疑似已提交」——30GB 到期生效，当前周期可能仍含 30GB。
            # 强证据：商品集合里 30GB 已消失且含 Ultra；弱证据：订单号两值非空且变化。
            # 任意「订单号变空/无关变化」不算证据。库内见变化后，仍强制要求用户人工确认订阅页「方案变更」。
            gmail_gone = (BASE_SKU not in prods)
            order_diff = bool(order) and bool(base_order) and (order != base_order)
            ok = (ULTRA_SKU in prods) and (gmail_gone or order_diff)
            if ok:
                print("   [!] 第 3 步库内已见变化迹象，但 30GB 是否真的到期移除、下次账单是否只剩 Ultra，脚本无法确证。", flush=True)
                if not confirm_pending_strip():
                    print("   [X] 未在订阅页确认「方案变更」，判定第 3 步未完成。流程停止。", flush=True)
                    return False

        if ok:
            print("   [OK] 第 %s 步回查通过：products=%s orderId=%s" % (stage, prods, order), flush=True)
            return True
        print("   [!] 第 %s 步尚未确认成功（products=%s orderId=%s），%d 秒后重试…" % (
            stage, prods, order, delay), flush=True)
        time.sleep(delay)
    print("   [X] 第 %s 步回查失败：订阅未达到预期（可能取消了收银台或未付款）。流程停在此步，不进入下一步。" % stage, flush=True)
    return False


def confirm_pending_strip():
    """第 3 步强制人工确认：必须亲眼在 Play 订阅页看到「方案变更」且下次付款去掉了 30GB。
    EOF 或非 y 视为未完成。"""
    print("   请打开 Play 订阅页核对：应出现「方案变更」，且下次付款金额为纯 Ultra 价。", flush=True)
    print("   确认无误输入 y 回车；其它任何输入（含空/EOF）都视为未完成并停止：", flush=True)
    try:
        ans = input().strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")


def main(argv=None):
    global ADB, FRIDA_PORT, SERIAL
    for s in (sys.stdout, sys.stderr):
        try: s.reconfigure(encoding="utf-8", errors="replace")
        except Exception: pass

    ap = argparse.ArgumentParser(description="Plan A 三步升级到 Ultra（Item 级替换）")
    ap.add_argument("--stage", required=True,
                    choices=["inspect", "status", "initial", "add-ultra", "strip-base", "auto"])
    ap.add_argument("--serial", default=None)
    ap.add_argument("--frida-port", type=int, default=27042)
    args = ap.parse_args(argv)

    ADB = find_adb()
    FRIDA_PORT = args.frida_port
    SERIAL = args.serial  # 若指定则强制使用；否则 pick_device 取第一台

    if args.stage == "inspect":
        print("   [提示] inspect 会向 Google One 注入 Frida 读取 Play 计费 offer（启动/重启 Google One 进程），不下单、不改订阅；这不是严格只读，但不动你的钱和订阅。", flush=True)
        with Bridge(FRIDA_PORT, readonly=True) as bridge:
            rows = bridge.query([BASE_SKU, GMAIL_SKU, ULTRA_SKU])
            print("=== ProductDetails / Offers ===")
            print_offers(rows)
            print("\n=== Purchases ===")
            print_subscription(current_subscription())
        return 0

    if args.stage == "status":
        sub = current_subscription()
        prods = set((sub or {}).get("products") or [])
        if not sub:
            print("当前无有效订阅（可能是全新号，或读库失败）。", flush=True)
            return 0
        print("当前活跃订阅：products=%s orderId=%s" % (sorted(prods), sub.get("orderId")), flush=True)
        if prods == {BASE_SKU, GMAIL_SKU}:
            print("→ 处于第 1 步完成态，可跑 add-ultra。", flush=True)
        elif prods == {BASE_SKU, ULTRA_SKU}:
            print("→ 处于第 2 步完成态，可跑 strip-base。", flush=True)
        elif ULTRA_SKU in prods and BASE_SKU not in prods:
            print("→ 纯 Ultra（第 3 步已生效）。", flush=True)
        elif ULTRA_SKU in prods:
            print("→ 含 Ultra 但仍可能有 30GB（第 3 步到期生效中，请到订阅页看「方案变更」）。", flush=True)
        else:
            print("→ 状态不在三步预期内。", flush=True)
        return 0

    if args.stage == "auto":
        stages = STAGE_ORDER
    else:
        stages = [args.stage]

    for idx, st in enumerate(stages):
        # 第 2/3 步：拉起前先验收上一步真的成功
        rc, ok = precheck_prereq(st)
        if rc != 0 or not ok:
            return 3
        rc = run_stage(st, FRIDA_PORT)
        if rc != 0:
            return rc
        if args.stage == "auto":
            if idx < len(stages) - 1:
                print("\n   本阶段收银台已拉起。请到设备上付款；付款并核对无误后，运行下一步：\n"
                      "   python %s --stage %s --serial %s\n" % (
                          sys.argv[0], stages[idx + 1], SERIAL or "<设备>"), flush=True)
                return 0
        elif st != "strip-base":
            print("\n   本步完成。付款后运行下一步：python %s --stage %s --serial %s"
                  % (sys.argv[0], STAGE_ORDER[STAGE_ORDER.index(st) + 1], SERIAL or "<设备>"), flush=True)

    if args.stage == "auto" and stages[-1] == "strip-base":
        print("\n   三步流程已下发到第 3 步收银台。付款后在订阅页确认「方案变更」，再跑 --stage status 验收。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
