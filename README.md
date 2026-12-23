# 漢堡的慢慢自由

繁體中文個人投資紀實網站，保留既有暖白／墨綠設計、退休進度卡、圖表、日誌與兩個投資紀錄活頁。獨立專案，未修改 Kronos。

## 現況

- 現有公開網站：<https://hamburger-slow-freedom.boundlesscompass16.chatgpt.site>，仍是先前核定的 Sites 版本。
- 新版真實資料測試預覽：<http://localhost:4174>，僅本機；尚未公開或啟用排程。
- [測試結果與待確認事項](docs/TEST_RESULTS.md)
- [Google Drive／GitHub Pages 自動更新設定](docs/AUTOMATION_SETUP.md)

## 新版資料更新

`automation/` 使用 Python 標準函式庫與 Apple Vision OCR。分別解析台美股庫存 CSV，與上次有效快照比對；從截圖擷取倒數、投資天數、月初提領報酬、目標與達成率並交叉核對。沒有模型 API 呼叫或付費 OCR。

公開內容只含標的名稱／代號、各市場內占比與已核定退休資料；原始檔、股數、成本、市值、帳號及授權資料不進入部署套件。私人基準保存於 Google appDataFolder，僅在新版本成功發布後前移；最近交易變化覆寫，不累積永久交易流水。退休歷史完整保存，不回推或捏造歷史。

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

目前 `.github/workflows/daily-update.yml` 只有手動觸發，schedule 是註解，發布另有 `PUBLICATION_APPROVED` 開關。待使用者確認測試後，才建立獨立 GitHub 儲存庫、設定私人授權、進行受控雲端試跑、公開資料及啟用排程。

用 `python3 -m automation.prepare_repo --output .private/github-source` 產生適合新 GitHub 儲存庫的來源白名單，不要推送整個工作資料夾。現有 Sites 的部署副本仍位於 `sites/hamburger-slow-freedom/`，本次未推送或部署該副本。

手動「管理紀錄」仍只改訪客自己的瀏覽器預覽，不會更新網站正式資料。日常雲端更新啟用後，由 Drive 與 GitHub Actions 自動產生公開 JSON，Mac 關機亦不影響。
