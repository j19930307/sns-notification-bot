# SNS Notification Bot

集中管理 YouTube、Cosmo、b.stage 與 Berriz 的通知與資料同步服務，將新內容傳送到 Discord，並使用 Firestore 保存訂閱與處理進度。

## 專案結構

| 目錄 | 用途 | 執行指令 |
| --- | --- | --- |
| `youtube/` | YouTube 影片、Shorts 與直播通知 | `python -m youtube.main` |
| `cosmo/` | Cosmo Room 通知，以及公告、行程與歷史資料同步 | `python -m cosmo.main` |
| `bstage/` | b.stage 與 Mnet Plus 貼文通知 | `python -m bstage.main` |
| `berriz/` | Berriz 貼文通知 | `python -m berriz.main` |
| `shared/` | YouTube 與 Cosmo 共用的 Firebase 存取程式 | — |
| `weverse/` | Weverse 匿名 artist 貼文通知 | `python -m weverse.main` |

## 本機執行

需要 Python 3.12、ffmpeg，以及可存取 Firebase、Discord 和各服務 API 的環境變數。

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

`bstage` 會下載影片附件，因此需要系統已安裝 `ffmpeg`。

## 環境變數

| 變數 | 用途 |
| --- | --- |
| `FIREBASE_ADMIN_KEY` | Base64 編碼的 Firebase service-account JSON |
| `BOT_TOKEN` | Discord Bot token |
| `YOUTUBE_DATA_API_KEY` | YouTube Data API 金鑰（僅 YouTube 服務） |
| `COSMO_USER_SESSION` | Cosmo Room 讀取用 session（僅 Cosmo 服務） |
| `COSMO_ROOM_DISCORD_CHANNEL_ID` | Cosmo Room 通知頻道 ID |
| `SUPABASE_URL`、`SUPABASE_KEY` | Cosmo 資料同步目標 |

請勿將 `.env` 或任何密鑰提交到版本庫。

## 排程與部署

- GitHub Actions 每 5 分鐘執行 YouTube、b.stage 與 Berriz。
- 推送至 `main` 後，GCE 部署工作流程會更新服務並設定 cron：YouTube 每 3 分鐘、Cosmo 每 5 分鐘、b.stage 每 5 分鐘、Berriz 每 5 分鐘（錯開 2 分鐘）、Weverse 每 5 分鐘（錯開 3 分鐘）。

GCE 部署需要儲存在 GitHub Secrets 的 `GCP_SA_KEY`；GitHub Actions 執行通知服務時使用 `BOT_TOKEN`、`FIREBASE_ADMIN_KEY` 與 `YOUTUBE_DATA_API_KEY`。

## Weverse 訂閱與限制

通知使用 Discord Components v2：作者連結、頭像（可用時）、照片與貼文時間；每則訊息最多 10 項媒體，超過時依原順序分多則訊息。Discord 不支援在遮罩連結文字內放 emoji：作者名稱中可安全辨識的英文字母、中文字或韓文字會連結至貼文，emoji 保留在連結外；無法安全辨識文字（包括自訂 emoji 名稱）時顯示獨立的「查看貼文」連結。作者名稱最多保留 100 個字元；自訂 emoji 是否顯示取決於 Discord 權限。文字過長會截斷；無效或非 Weverse CDN 的圖片會略過，並停用 mentions。已安裝的 `sns_core` 不支援 Components v2，故 Weverse 使用獨立的 Discord HTTP 傳送器；HTTP 失敗不會推進 cursor。

公開影片會依畫質逐一嘗試下載 MP4，與照片依原順序顯示，以 Discord 附件上傳；每則訊息影片總量上限為 8 MiB，超過時拆分訊息，單支超過上限則在原位置提示查看貼文。下載使用暫存檔並在傳送後或出錯時刪除；僅接受指定的 HTTPS 影片 CDN，不跟隨重新導向。無影片資料、影片不存在或超過上限時，通知會提示透過原貼文連結觀看；暫時性網路或 API 失敗則停止處理、保留 cursor 以便重試。Discord 上傳受伺服器實際限制影響；上傳失敗同樣不推進 cursor。

Firestore collection 為 `Weverse`，document ID 僅為清理後的 `artist_name`，例如 `Weverse/QWER`；worker 要求 document ID 與清理結果完全一致，不支援舊格式 `{safe_artist_name}_{community_id}_{discord_channel_id}` 或 `{discord_channel_id}_{community_id}`。清理方式：將 `/` 換為 `_`，移除編碼小於 32 及等於 127 的控制字元，截斷至最多 1500 個 UTF-8 bytes（不切斷字元）；若結果為空、`.`、`..` 或符合 `__.*__`，則改為 `artist`。原始名稱保留於 `artist_name` 欄位；worker 不修改該欄位。名稱清理後相同的藝人共用同一 document ID，無法建立獨立訂閱。其他欄位為數字字串 `discord_channel_id`、數字字串 `community_id`、Firestore server timestamp `subscribed_at`、可為 null 的整數 `cursor_ms`、字串陣列 `cursor_ids`。建立訂閱時應以 server timestamp 寫入 `subscribed_at`，初始 cursor 設為 null、IDs 設為空陣列。timestamp 尚未確定時會跳過；首次從訂閱時間之後開始發送。每篇成功發送後才更新 cursor，同毫秒以 IDs 去重。通知包含貼文連結及文字；其他類型附件請由連結查看。

最多查詢 10 頁（每頁 20 篇），直到找到嚴格早於 cursor 或訂閱時間的貼文，或 API 確認沒有下一頁；相同毫秒會繼續翻頁並依 ID 去重。所有頁面驗證完成後才依時間順序發送。若到達頁數上限、分頁游標重複或任一頁失敗，會停止該訂閱，不發送也不推進。相同 community 可重用同一次執行中成功處理的頁面；失敗不快取。分頁期間網站內容可能變動，不能保證快照一致。公開網頁簽章設定會動態擷取；網站變更、HTTP 或資料格式錯誤會停止處理且不推進，請檢查 `~/cron_weverse.log`。訂閱仍依序處理，270 秒 timeout 在訂閱過多或請求緩慢時可能使尾端訂閱長期得不到處理；快取僅減少重複請求，不能保證公平性。

Weverse **只由單一 GCE cron 執行**，未加入既有 GitHub Actions 排程。cron 用 `~/.weverse-poll.lock` 的 `flock` 避免同機重疊；排程包裝器在 worker 失敗或超過 270 秒時，使用現有 `BOT_TOKEN` 向既有維運頻道傳送不含貼文或錯誤內容的警示，持續失敗時成功送達後每小時最多一次，恢復成功後重置；警示發送或 cooldown 紀錄失敗會記錄於 `~/cron_weverse.log`，無法保證送達或限頻。缺少 token、啟動包裝器失敗或主機故障時也可能無法通知。其他機器、GitHub Actions 或手動執行不受此鎖保護，禁止同時啟動其他執行來源；在 GCE 手動執行也須使用相同 flock。這是至少一次（at-least-once）投遞：一篇貼文的所有 Discord 訊息成功後才更新 cursor；若後續訊息失敗，或 Discord 成功後、Firestore 更新前 crash 或更新失敗，重試可能重複發送已成功的訊息；無法保證 exactly-once。既有其他服務的 Actions 與 GCE 排程仍可能重複，與 Weverse 獨立。