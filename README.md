# OptikLink 保活（面板層 · 無 Discord OAuth）

跑喺 GitHub Actions，每 **2 日**一次（站方要求每 3 日登入一次，我哋留緩衝）。

## 2026-11-23 改版：拆走 dashboard 層

舊版為咗滿足站方「要登入主 dashboard」嗰條，做咗第二軌：Discord OAuth 換
`optiklink` 會話 + 有頭瀏覽器過 Quick Verification。實際跑咗一個月，個結構係

> **Discord token 一失效就整條線報紅 → 有人手動換 token 才轉綠**（11-19 / 11-21 / 11-23
> 同因第 3 次以上），而同一時刻面板 Pterodactyl Client API Key 一直有效、
> 實例一直 running（uptime 9h / 92h）。

即紅燈係 Discord 憑證嘅事，唔係機器保活失敗嘅事。故 11-23 起**只留面板層**：

| 軌 | 機制 | 憑據 | 狀態 |
|---|---|---|---|
| 面板層 | Pterodactyl Client API：`/api/client/account`、`/api/client`、`/resources`；離線自動 `power start` | `OPTIKLINK_API_KEY` | **保留（唯一軌）** |
| ~~dashboard 層~~ | ~~Discord OAuth（`discord.com/api/v9/oauth2/authorize`）換會話 → 驗登入態~~ | ~~`DISCORD_TOKEN`~~ | **已拆走** |

判據（唯一一套）：**面板 API 正常** 而且 **實例 `current_state` ∈ {running, starting}**。

- 實例離線時會發 `POST …/power {"signal":"start"}`，然後**等 15 秒重讀狀態**
  （`OPTIKLINK_POWER_SETTLE_SEC` 可改，0 = 跳過重讀）：真回到 `running/starting`
  才寫 ✅「已保活」，否則寫 ❓「未確認回到 running」——**唔會發綠燈**。
  「指令已發出」≠「狀態已恢復」，本倉自己就係假綠重災區，唔可以再造同一款。
- ❓（UNKNOWN）唔會令 run 變紅；只有 🚨（FAILED，例如 API Key 被拒 401）會。

拆走之後唔再需要嘅：`DISCORD_TOKEN` / `OPTIKLINK02_DISCORD_TOKEN`、`SUB_URL`、
住宅出口（`setup_proxy.sh`）、有頭瀏覽器 + chromedriver（`pip seleniumbase` /
`xvfb` / `xdotool` / `scrot`）。`browser_verify.py` 同 `setup_proxy.sh` 仍然留喺
repo，但 workflow 已經唔再引用。

> ⚠️ **待確認（改版前已上報）**：站方 ToS 明文寫「Logging into the game panel does
> not count — YOU MUST login to the main dashboard」。本次改版按「砍掉 dashboard 層、
> 判據只留面板 API + 實例 running」執行。若站方真係只認 dashboard 登入，
> 連續 7 日唔登入會被刪機 —— 呢一點需要實測一輪（至少 3–7 日）才知。

## Secrets

每個帳號一組（`PREFIX` = `OPTIKLINK01` / `OPTIKLINK02`）：
`{PREFIX}_API_KEY`、`{PREFIX}_SERVER_ID`（選填）。

> ⚠️ **帳號 01 例外**：佢沿用 2026-10-15 之前嘅通用名（`OPTIKLINK_API_KEY` /
> `OPTIKLINK_SERVER_ID`），腳本會自動退回讀呢兩個名 —— 所以唔使重貼 01 嘅憑據。
> 想統一改名嘅話，寫入 `OPTIKLINK01_*` 之後舊名就可以刪。

| Secret | 說明 |
|---|---|
| `OPTIKLINK_API_KEY` / `OPTIKLINK02_API_KEY` | 面板 Account → API Credentials 發嘅 Client API Key（`ptlc_` 或裸 key） |
| `OPTIKLINK_SERVER_ID` / `OPTIKLINK02_SERVER_ID` | 選填，唔填自動攞該帳號第一台 |
| `TG_BOT_TOKEN` / `TG_CHAT_ID` | 選填：通知 |

## 手動跑

Actions → OptikLink Keepalive → Run workflow（可揀 `dry_run` 只讀）。

## 注意

- `OPTIKLINK_AUTOSTART=0` 可以關掉「離線自動開機」（只報告）。
- 面板 API 一律直連；`control.optiklink.net` 對機房 IP 正常，唔使任何代理。
