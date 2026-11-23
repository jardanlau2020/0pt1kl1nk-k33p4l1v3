#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OptikLink 免費機保活（面板層 · 多帳號）—— OptikLink01 / OptikLink02 …

2026-11-23 改版：**砍掉 dashboard 層的 Discord OAuth 路徑**。
舊版每次 Discord token 一失效就整條線報紅、要人手換 token（11-19、11-21、11-23
同因第 3 次以上），實際上面板 Pterodactyl Client API Key 一直有效、實例一直在跑。
即所謂「紅一次換一次 token 才綠」的半自動結構 —— 本次改為單軌：

  面板層（唯一軌）—— Pterodactyl Client API Key（`ptlc_` 或裸 key）
      · GET /api/client/account                     驗 key + 帳號活躍
      · GET /api/client                             伺服器清單
      · GET /api/client/servers/{id}/resources      即時狀態
      · 離線/停機 → POST .../power {"signal":"start"} 自動開返機（可關）
      · 判據 = 面板 API 正常 **而且** 實例 current_state ∈ {running, starting}

改版前的 dashboard 層（Discord OAuth + 有頭瀏覽器過 Quick Verification）整段移除：
  `DISCORD_TOKEN` / `{PREFIX}_DISCORD_TOKEN`、`browser_verify.py`、住宅出口換節點 ——
  已經唔再需要。`browser_verify.py` 同 `setup_proxy.sh` 留喺 repo 但唔再被引用。

多帳號環境變數（每個帳號一組，PREFIX = OPTIKLINK01 / OPTIKLINK02 …）
------------------------------------------------------------------
  {PREFIX}_API_KEY          必填。Pterodactyl Client API Key（`ptlc_` 或裸 key）
  {PREFIX}_SERVER_ID        選填。唔填自動攞該帳號第一台
  **兼容舊名**：OptikLink01 如果冇 `OPTIKLINK01_*`，會退回用 `OPTIKLINK_API_KEY` /
  `OPTIKLINK_SERVER_ID`（2026-10-15 之前嘅命名），唔使重貼憑據。

共通環境變數
-----------
  OPTIKLINK_AUTOSTART  選填，預設 "1"。偵測到離線就自動開機；"0" 只報告唔動手
  TG_BOT_TOKEN / TG_CHAT_ID  選填。通知
  DRY_RUN=1            只讀，唔開機、唔提交任何嘢

（2026-11-21 起已經唔用：PROXY_SERVER / SUB_URL / MIHOMO_API /
  OPTIKLINK_DISCORD_CLIENT_ID / OPTIKLINK_DISCORD_REDIRECT）
"""
from __future__ import annotations

import json
import time

import requests

from renewkit import Outcome, RenewReport
from renewkit import env
from renewkit.timeutil import now_local

SERVICE = "OptikLink"

PANEL = env.get("OPTIKLINK_PANEL", "https://control.optiklink.net").rstrip("/")
AUTOSTART = env.get("OPTIKLINK_AUTOSTART", "1") != "0"
DRY_RUN = env.dry_run()
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 帳號順序 + 舊名兼容（2026-10-15 之前只有一個帳號，用咗通用名）
ACCOUNT_PREFIXES = (("OptikLink01", "OPTIKLINK01"), ("OptikLink02", "OPTIKLINK02"))

#: 實例「算活著」的狀態。starting = 剛剛被 track_panel 發開機指令，正在起，
# 唔應該當失敗（每日第一輪幾乎必然見到 starting）。
_ALIVE_STATES = ("running", "starting")

#: 發開機指令之後等幾秒再重讀狀態（見 track_panel 內註解）。
#: 可用 OPTIKLINK_POWER_SETTLE_SEC 覆蓋；設 0 = 唔等、直接跳過重讀。
POWER_SETTLE_SEC = int(env.get("OPTIKLINK_POWER_SETTLE_SEC", "15"))


def _accounts() -> list[dict]:
    out: list[dict] = []
    for label, prefix in ACCOUNT_PREFIXES:
        acc = {"label": label,
               "key": env.get(f"{prefix}_API_KEY"),
               "sid": env.get(f"{prefix}_SERVER_ID")}
        if label == "OptikLink01" and not acc["key"]:
            acc["key"] = env.get("OPTIKLINK_API_KEY")
            acc["sid"] = acc["sid"] or env.get("OPTIKLINK_SERVER_ID")
        if acc["key"]:
            out.append(acc)
    return out


def _headers(extra: dict | None = None) -> dict:
    h = {"User-Agent": UA, "Accept": "application/json"}
    if extra:
        h.update(extra)
    return h


# ────────────────────────────── 面板層（唯一軌） ──────────────────────────────

def _panel_get(path: str, key: str, timeout: int = 25):
    """面板 API 一律直連。

    2026-10-15 實測：`control.optiklink.net` 對機房 IP 完全正常（200），
    反而經 socks5h:// 要有 PySocks、又會撞住宅節點掉線 ——
    dashboard 層拆走之後代理已經冇任何用途。
    """
    return requests.get(f"{PANEL}{path}",
                        headers=_headers({"Authorization": f"Bearer {key}"}),
                        timeout=timeout)


def _read_state(sid: str, key: str) -> tuple[str, int]:
    """讀一台實例嘅 current_state，回 (state, uptime_ms)。讀唔到回 ("unknown", 0)。"""
    try:
        st = _panel_get(f"/api/client/servers/{sid}/resources",
                        key).json().get("attributes", {})
        return (st.get("current_state") or "unknown",
                int((st.get("resources") or {}).get("uptime") or 0))
    except Exception:
        return "unknown", 0


def track_panel(report: RenewReport, acc: dict) -> str:
    """面板層：驗 key → 攞伺服器 → 睇狀態 → 離線自動開機。回傳 server identifier（可空）。

    呢一層同時就係保活判據：key 有效 + 實例 running/starting = 正常，
    唔再靠「登入 dashboard」做依據。
    """
    label = acc["label"]
    if not acc["key"]:
        report.add(f"{label} · 面板", Outcome.FAILED,
                   detail="未配置 API Key（面板 Account → API Credentials）")
        return ""

    try:
        r = _panel_get("/api/client/account", acc["key"])
    except Exception as exc:
        report.add(f"{label} · 面板", Outcome.TRANSIENT,
                   detail=f"連唔到面板（{type(exc).__name__}）")
        return ""
    if r.status_code == 401:
        report.add(f"{label} · 面板", Outcome.FAILED,
                   detail="API Key 被拒（401）—— 去面板 Account → API Credentials 重發一條")
        return ""
    if r.status_code >= 500:
        report.add(f"{label} · 面板", Outcome.TRANSIENT,
                   detail=f"面板 {r.status_code}（上游故障）")
        return ""
    if r.status_code != 200:
        report.add(f"{label} · 面板", Outcome.FAILED, detail=f"帳號端點回 HTTP {r.status_code}")
        return ""

    try:
        acc_info = r.json().get("attributes", {})
    except Exception:
        acc_info = {}
    who = acc_info.get("username") or "?"

    try:
        rs = _panel_get("/api/client", acc["key"]).json().get("data", [])
    except Exception:
        rs = []
    if not rs:
        report.add(f"{label} · 面板", Outcome.FAILED, detail=f"{who}：帳號下冇任何伺服器")
        return ""

    srv = None
    if acc["sid"]:
        for s in rs:
            if s["attributes"]["identifier"] == acc["sid"]:
                srv = s
                break
    srv = srv or rs[0]
    a = srv["attributes"]
    sid = a["identifier"]
    name = a.get("name") or sid

    state, uptime = _read_state(sid, acc["key"])

    row = f"{label} · {name}"
    if state in _ALIVE_STATES:
        report.add(row, Outcome.SKIPPED,
                   detail=f"伺服器 {state}（uptime {uptime // 3_600_000}h）· 面板 API 正常（{who}）")
    elif DRY_RUN:
        report.add(row, Outcome.SKIPPED, detail=f"伺服器 {state} · DRY_RUN 唔開機")
    elif not AUTOSTART:
        report.add(row, Outcome.UNKNOWN, detail=f"伺服器 {state}（AUTOSTART=0，唔動手）")
    else:
        try:
            p = requests.post(f"{PANEL}/api/client/servers/{sid}/power",
                              headers=_headers({"Authorization": f"Bearer {acc['key']}",
                                                "Content-Type": "application/json"}),
                              data=json.dumps({"signal": "start"}),
                              timeout=25)
        except Exception as exc:
            report.add(row, Outcome.UNKNOWN, detail=f"開機指令失敗（{type(exc).__name__}）")
            return sid
        if p.status_code not in (200, 204):
            report.add(row, Outcome.UNKNOWN,
                       detail=f"開機指令回 HTTP {p.status_code}（原本 {state}）")
            return sid
        # 2026-11-23（冷王复核 #2 第①处）：「指令已發出」≠「狀態已恢復」。
        # 原本只要開機指令回 200/204 就寫 RENEWED（✅ 已保活）—— 等於給一台
        # 仍然 offline 嘅機器發綠燈，同本檔自己嘅判據（實例 current_state ∈
        # _ALIVE_STATES）對著幹，係同一款假綠。改為：發指令 → 等 15s → 重讀
        # 狀態，真係入返 _ALIVE_STATES 才 RENEWED；重讀仍然唔係就 UNKNOWN
        # （renew-kit v0.5.3 只有 FAILED 會令 rc=1，UNKNOWN 唔會整紅 job）。
        time.sleep(POWER_SETTLE_SEC)
        state2, uptime2 = _read_state(sid, acc["key"])
        if state2 in _ALIVE_STATES:
            report.add(row, Outcome.RENEWED,
                       detail=f"伺服器原本 {state} → 已發開機指令，{POWER_SETTLE_SEC}s 後 "
                              f"{state2}（uptime {uptime2 // 3_600_000}h）· 面板 API 正常（{who}）")
        else:
            report.add(row, Outcome.UNKNOWN,
                       detail=f"已發開機指令，但 {POWER_SETTLE_SEC}s 後狀態仍係 "
                              f"{state2} —— 未確認回到 running（唔當已保活）")
    return sid


# ────────────────────────────── 主流程 ──────────────────────────────

def main() -> int:
    print("#" * 46)
    print("   OptikLink 保活（面板層 · 多帳號 · 無 Discord OAuth）")
    print("#" * 46)
    accounts = _accounts()
    print(f"  面板 {PANEL} ｜ DRY_RUN={DRY_RUN} ｜ AUTOSTART={AUTOSTART}"
          f" ｜ 帳號 {len(accounts)} 個"
          f"：{', '.join(a['label'] for a in accounts) or '（冇）'}")

    report = RenewReport(SERVICE)
    report.renderer = render_tg

    if not accounts:
        report.add("配置", Outcome.FAILED,
                   detail="冇任何帳號憑據（設 OPTIKLINK01_API_KEY / OPTIKLINK02_API_KEY …）")
        return report.finish(notify_tg=True)

    for acc in accounts:
        print(f"\n── {acc['label']} ──")
        track_panel(report, acc)

    return report.finish(notify_tg=(report.worst != Outcome.TRANSIENT))


def render_tg(report: RenewReport) -> str:
    """精簡通知：表頭一行 + 每項一行（同 fleet 其他 repo 一致）。"""
    head = f"🎮 OptikLink ｜ {now_local()} ｜ {report.worst.icon} {_status_word(report)}"
    lines = []
    for r in report.results:
        d = f" · {r.detail}" if r.detail else ""
        lines.append(f"{r.outcome.icon} {r.name}{d}")
    body = "\n".join(lines) if lines else "（冇結果）"
    tail = ""
    if any(x.outcome is Outcome.FAILED for x in report.results):
        tail = "\n⚠️ 需要你處理（睇上面行）"
    return f"{head}\n{body}{tail}"


def _status_word(report: RenewReport) -> str:
    return {Outcome.RENEWED: "已保活", Outcome.SKIPPED: "狀態正常",
            Outcome.ALREADY_MAX: "無需操作", Outcome.UNKNOWN: "要留意",
            Outcome.TRANSIENT: "上游故障", Outcome.FAILED: "需要處理"}[report.worst]


if __name__ == "__main__":
    raise SystemExit(main())
