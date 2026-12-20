# SNS Notification Bot

集中管理 YouTube、Cosmo、b.stage（含 Plus Chat）、Berriz 與 Weverse 的通知與資料同步服務，將新內容傳送到 Discord，並使用 Firestore 保存訂閱與處理進度。

## 專案結構

| 目錄 | 用途 | 執行指令 |
| --- | --- | --- |
| `youtube/` | YouTube 影片、Shorts 與直播通知 | `python -m youtube.main` |
| `cosmo/` | Cosmo Room 通知、Session 失效告警，以及公告、行程與歷史資料同步 | `python -m cosmo.main` |
| `bstage/` | b.stage 與 Mnet Plus（Plus Chat）貼文通知 | `python -m bstage.main` |
| `berriz/` | Berriz 貼文通知 | `python -m berriz.main` |
| `weverse/` | Weverse 匿名 artist 貼文通知與排程錯誤告警 | `python -m weverse.main` |
| `shared/` | 共用的 Firebase 存取與 `sns_core.clients.discord_cards` 相容匯出 | — |

## 本機執行

需要 Python 3.12、`ffmpeg`，以及可存取 Firebase、Discord 和各服務 API 的環境變數。

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt   # Windows
# .venv/bin/pip install -r requirements.txt     # Linux/macOS
```

在專案根目錄設定 `.env` 後，依需求執行個別服務：

```bash
python -m youtube.main
python -m cosmo.main
python -m bstage.main
python -m berriz.main
python -m weverse.main
```

執行單元測試：

```bash
python -m unittest discover -s tests -v
```

`berriz` 與 `bstage` 下載 `.m3u8` 影片附件時需要系統已安裝 `ffmpeg`。

## 環境變數

| 變數 | 用途 |
| --- | --- |
| `FIREBASE_ADMIN_KEY` | Base64 編碼的 Firebase service-account JSON |
| `BOT_TOKEN` | Discord Bot token |
| `YOUTUBE_DATA_API_KEY` | YouTube Data API 金鑰（僅 YouTube 服務） |
| `COSMO_USER_SESSION` | Cosmo Room 讀取用 session（僅 Cosmo 服務） |
| `COSMO_ROOM_DISCORD_CHANNEL_ID` | Cosmo Room 通知頻道 ID |
| `SUPABASE_URL`、`SUPABASE_KEY` | Cosmo 資料同步目標 |
| `DISCORD_CARD_COLOR_<PLATFORM>` | （選填）覆寫卡片色條顏色，支援 `#RRGGBB`、`0xRRGGBB` 或整數（如 `DISCORD_CARD_COLOR_COSMO`） |
| `DISCORD_CARD_EMOJI_<PLATFORM>` | （選填）覆寫平台 Bot Application Emoji 名稱（如 `DISCORD_CARD_EMOJI_BERRIZ`） |

請勿將 `.env` 或任何密鑰提交到版本庫。

## 排程與部署

- GitHub Actions 每 5 分鐘執行 YouTube、b.stage 與 Berriz。
- 推送至 `main` 後，GCE 部署工作流程會更新服務並設定 cron：YouTube 每 3 分鐘、Cosmo 每 5 分鐘、b.stage 每 5 分鐘、Berriz 每 5 分鐘（錯開 2 分鐘）、Weverse 每 5 分鐘（錯開 3 分鐘）。

GCE 部署需要儲存在 GitHub Secrets 的 `GCP_SA_KEY`；GitHub Actions 執行通知服務時使用 `BOT_TOKEN`、`FIREBASE_ADMIN_KEY` 與 `YOUTUBE_DATA_API_KEY`。

## Discord Components v2 通知卡片與媒體處理

**Weverse、Cosmo Room、Berriz、b.stage 與 Plus Chat（Mnet Plus）** 統一透過 `sns_core.clients.discord_cards` 發送 Discord Components v2 卡片（`flags=32768`、`allowed_mentions={'parse': []}`）：

- **卡片結構**：作者名稱（可連結平台保留 emoji 在連結外；無法安全辨識文字時補「查看貼文」連結）、頭像縮圖、內文（Markdown 跳脫與 mentions 防護）、Media Gallery（每卡最多 10 項媒體）與底部來源／時間戳。
- **平台圖示（Application Emoji）**：執行時依當前 `BOT_TOKEN` 動態查詢 Bot 應用程式的 `sns_*` emoji（`sns_weverse`、`sns_cosmo`、`sns_berriz`、`sns_bstage`、`sns_pluschat`），不寫死 App ID 或 Emoji ID；Cosmo、Berriz、b.stage、Plus Chat 查無時會自動下載官方圖示並上傳至該 Bot。有圖示時 footer 僅顯示 `<emoji> · <t:...:s>`，無圖示時退回顯示平台名稱。
- **圖片與影片處理**：圖片直接以 HTTPS URL 放入 Media Gallery（不再下載）；影片依來源走串流 HTTP 或 `ffmpeg`（`.m3u8`）下載至暫存檔，以 `attachment://videoN.mp4` 嵌入卡片並於傳送後或出錯時自動清理。
- **自動合併與回覆續接**：同一篇貼文在 Discord 上限內（單則訊息 ≤ 40 元件、≤ 10 個上傳檔、影片總量 ≤ 8 MiB）會將多張卡片合併在同一則訊息；若被迫拆成第 2 則以上訊息，後續訊息會自動帶入 `message_reference` 回覆第 1 張卡片。單支影片超過上限或無法取得時，於原位置顯示提示文字。
- **游標安全**：貼文依時間由舊到新逐篇發送，每篇成功送達後才更新 Firestore 游標，發送失敗時停止且不推進游標。

## Weverse 訂閱與限制

Weverse 圖片僅接受 `phinf.wevpstatic.net`、連結僅接受 `weverse.io`；公開影片會依畫質逐一嘗試下載 MP4，僅接受指定的 HTTPS 影片 CDN 且不跟隨重新導向。

Firestore collection 為 `Weverse`，document ID 為經 `sns_core.clients.weverse.artist_document_id` 清理後的 `artist_name`（例如 `Weverse/QWER`）；worker 要求 document ID 與清理結果完全一致，不支援舊格式。清理方式：將 `/` 換為 `_`，移除編碼小於 32 及等於 127 的控制字元，截斷至最多 1500 個 UTF-8 bytes（不切斷字元）；若結果為空、`.`、`..` 或符合 `__.*__`，則改為 `artist`。其他欄位為數字字串 `discord_channel_id`、數字字串 `community_id`、Firestore server timestamp `subscribed_at`、可為 null 的整數 `cursor_ms`、字串陣列 `cursor_ids`。

最多查詢 10 頁（每頁 20 篇），直到找到嚴格早於 cursor 或訂閱時間的貼文，或 API 確認沒有下一頁；相同毫秒會繼續翻頁並依 ID 去重。所有頁面驗證完成後才依時間順序發送。若到達頁數上限、分頁游標重複或任一頁失敗，會停止該訂閱，不發送也不推進。

Weverse **只由單一 GCE cron 執行**，未加入既有 GitHub Actions 排程。cron 用 `~/.weverse-poll.lock` 的 `flock` 避免同機重疊；排程包裝器（`weverse.scheduled`）在 worker 失敗或超過 270 秒時，使用現有 `BOT_TOKEN` 向維運頻道傳送不含貼文或錯誤內容的警示，持續失敗時每小時最多一次，恢復成功後重置。這是至少一次（at-least-once）投遞：一篇貼文的所有 Discord 訊息成功後才更新 cursor；若後續訊息失敗或更新前中斷，重試可能重複發送已成功的訊息。
