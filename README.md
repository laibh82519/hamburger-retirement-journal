# 漢堡的慢慢自由

繁體中文個人投資紀實網站，保留既有暖白／墨綠設計、退休進度卡、圖表、日誌與兩個投資紀錄活頁。獨立專案，未修改 Kronos。

## 現況

- 獨立儲存庫：<https://github.com/laibh82519/hamburger-retirement-journal>。
- Google Drive 正式自用授權與 GitHub Secrets 已完成；免費標準 Intel macOS 執行器的 初版 46 項雲端測試與 OCR 編譯通過。
- 正式網站：<https://laibh82519.github.io/hamburger-retirement-journal/>。完整雲端發布、重複執行與錯誤保留驗收已通過；每天台灣 06:00 主排程及有限備援自動更新（GitHub 可能延遲）。
- 原 Sites 網站：<https://hamburger-slow-freedom.boundlesscompass16.chatgpt.site>。
- [測試結果與判讀範圍](docs/TEST_RESULTS.md)、[自動更新設定](docs/AUTOMATION_SETUP.md)、[資料使用說明](docs/PRIVACY.md)。

## 新版資料更新

`automation/` 使用 Python 標準函式庫與 Apple Vision OCR。分別解析台美股庫存 CSV，與上次有效快照比對；從截圖擷取倒數、投資天數、月初提領報酬、目標與達成率並交叉核對。沒有模型 API 呼叫或付費 OCR。

公開內容包含標的名稱／代號、股數、券商 CSV 的未實現損益與報酬率、各市場內占比及已核定退休資料。擁有者已確認公開新增三欄，並接受可能反推出本金。原始檔、成本、市值、帳號及授權資料不進入部署套件。私人基準保存於 Google appDataFolder，僅在新版本成功發布後前移；最近交易變化覆寫，不累積永久交易流水。退休歷史完整保存，不回推或捏造歷史。

目前只有一組真實持股快照，故首次異動為零；第一筆真實退休紀錄為第 424 天、41,434 元、目標 50,000 元、82.9%。最新截圖可讀出 2 個月 20 天。現金餘額與跨市場換算資料未提供，因此不自行推算。

## 執行與驗證

需要 Python 3.9+、Node.js；實際 OCR 需要 macOS 與系統 Swift／Vision，GitHub Actions 模板使用標準 macOS 執行器。沒有套件安裝步驟。

```sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
node --test tests/data.test.mjs
python3 -m automation.run preview --manifest .private/sources.json --output .private/preview
python3 -m http.server 4174 --bind 127.0.0.1 --directory .private/preview
```

若只看無真實持股的新原始碼，可執行 `node server.mjs` 開啟 <http://localhost:4173>；勿用 file:// 直接開 HTML。Google Fonts 不可用時會使用系統字型。

## 部署界線

`.github/workflows/daily-update.yml` 已啟用 UTC `0 22 * * *`（台灣 06:00），另可手動觸發。發布需要 `PUBLICATION_APPROVED=true`，且只允許此公開儲存庫的主分支。手動勾選 acceptance 可重新驗證真實資料、無新資料跳過與錯誤保留。

用 `python3 -m automation.prepare_repo --output .private/github-source` 產生適合新 GitHub 儲存庫的來源白名單，不要推送整個工作資料夾。現有 Sites 的部署副本仍位於 `sites/hamburger-slow-freedom/`，本次未推送或部署該副本。

手動「管理紀錄」仍只改訪客自己的瀏覽器預覽，不會更新網站正式資料。日常雲端更新啟用後，由 Drive 與 GitHub Actions 自動產生公開 JSON，Mac 關機亦不影響。

## 每日心語、持股市場切換與變動股數

日誌區改為每日投資心語：60 則原創短句依 Asia/Taipei 日期輪替，同一天文字固定、換日更新；不呼叫 AI API，也不需要新增雲端排程。

目前持股在原活頁內提供台股／美股一鍵切換，保留股票代號、排序、股數、損益及報酬率。交易紀錄新增 Decimal 精確計算的持股淨變動股數，包含小數股；庫存快照不等於逐筆成交，未提供成交價格或推測成交總量。舊紀錄若沒有可驗證差額，顯示股數待補。

## 休市日更新規則

每日台灣 06:00 仍會觸發一次輕量日曆檢查，分別用 Asia/Taipei 與 America/New_York 當地日期。兩個市場均休市才跳過讀取 Drive、OCR、資料發布及維護提交；任一市場開市就沿用原更新流程，沒有新檔案內容仍跳過。台灣週六若對應美股週五交易日，仍保留更新。

台股依 TWSE 官方年度開休市 JSON，包含僅結算交割而不交易的日期；美股依 NYSE 官方完整休市表，提早收盤仍視為有交易。日曆無法確認且另一市場也未確認開市時，停止本次更新並保留上一版，不猜測。手動 Force publish 是明確的維護例外，日常排程無法使用此例外。

資料來源：[TWSE 市場開休市日期](https://www.twse.com.tw/zh/trading/holiday.html)、[NYSE Holidays & Trading Hours](https://www.nyse.com/trade/hours-calendars)。不新增付費服務、套件或 AI 呼叫，網站 UI 沒有變動。

## 聯合交易週期修正

以日期命名批次 `YYYY-MM-DD_台股庫存.csv`、`YYYY-MM-DD_美股庫存.csv`、`YYYY-MM-DD_離職倒數.png`。主排程 06:00，備援 06:30、08:00、10:00。交易週期、日期定義、有限待處理佇列、停等條件及零費用邊界，以 [聯合稽核說明](docs/JOINT_CYCLE_AUDIT.md) 為最新規範；下方舊版 06:00 單一排程說明已由此取代。
