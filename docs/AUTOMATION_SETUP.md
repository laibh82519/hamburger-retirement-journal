# 每日更新的設定與維護

目前狀態：使用者已核准；Google 正式自用授權、Secrets、GitHub Pages 及真實雲端驗收均已完成。每日台灣 06:00 排程已啟用，結果見 [TEST_RESULTS.md](TEST_RESULTS.md)。

## 資料流

私人 Drive 完整庫存／截圖 → 暫存記憶體／OCR 暫存目錄 → 解析、交叉檢查 → 只含公開欄位的 dist → GitHub Pages → 發布成功才確認私人 checkpoint。

- 同一個輸入檔改名或再次上傳但內容相同，不會重複產生異動。
- 台股與美股分開選最新檔、分開比較；缺少任一市場的輸入時拒絕整次更新，不將市場誤認為已清倉。
- 預設檔名須含「台股」或「美股」且為 CSV；截圖為 PNG／JPG。資料夾內最新圖片應是指定的 APP 截圖。可依日常檔名調整 `automation/config.example.json` 的選擇規則。
- 最新檔若格式不正確，不默默退回較舊檔而假稱更新成功。
- 標頭、數字、幣別、摘要與身分鍵檢查；不使用價格差異推算成交價格。
- 只保留最近一次持股變化批次，不將交易歷史提交進 Git。退休歷史則完整累積，不插值。

## 私人狀態

使用 Google Drive 的 `appDataFolder` 保存最後有效持股快照及一個待發布版本。此隱藏區域只能由同一 OAuth 應用存取，不能公開分享。原始「交易明細」資料夾只讀，不更動其中檔案或分享權限。[Google appDataFolder 說明](https://developers.google.com/workspace/drive/api/guides/appdata)

只有待發布版本的 releaseId 與實際公開版本一致時，才將其提升為有效基準。若雲端部署完成但 checkpoint 寫入暫時失敗，下次會依公開 releaseId 恢復。若私人狀態遺失但網站已存在，系統拒絕自行重建基準，避免錯誤交易。

## 已完成的一次性設定與重建參考

1. 建立新的公開 GitHub 儲存庫，與 Kronos 完全分開。先以 `python3 -m automation.prepare_repo --output .private/github-source` 產生來源白名單；只推送此目錄，**不要直接 git add 整個工作資料夾**。其中不含原始 CSV、截圖、私人 checkpoint、實際持股資料或憑證。
2. 在 Google Cloud 建立供自己使用的 OAuth Desktop client，啟用 Drive API，使用 `drive.readonly` 與 `drive.appdata` 兩種 scope。不開啟付費方案或額外用量。下載的 client JSON 放 `.private/`。
3. 執行 `python3 -m automation.authorize_google --client .private/client-secret.json`。在 Google 授權畫面自行核對及授權；輸出寫入 `.private/google-oauth.json`，不會輸出 refresh token 至終端或聊天。
4. OAuth consent 若是 External／Testing，Drive refresh token 通常僅有效 7 天。正式自用時需先完成適用的 production 設定，不使用每週失效的測試 token。[Google OAuth 有效期限](https://developers.google.com/identity/protocols/oauth2#expiration)
5. 設定 GitHub Secrets：`GOOGLE_OAUTH_JSON`（上一個私人 JSON 檔的內容）與 `DRIVE_FOLDER_ID`（已核對的私人資料夾 ID）。資料夾 ID 已留在本機 `.private/cloud-config.json`，不放公開原始碼或聊天。
6. 設定 repository variables：`PUBLIC_SITE_URL` 為實際 Pages 網址、`STATE_NAMESPACE` 為獨立名稱。目前 `PUBLICATION_APPROVED=true`，已獲擁有者明確核准。
7. 設定 Pages source 為 GitHub Actions；先手動執行不讀私人資料的 `Test without private data`。現有 Sites 網站維持原狀。
8. 使用者確認公開欄位後，才將 `PUBLICATION_APPROVED` 設為 `true`，手動執行一次受控更新、核對公開內容與 checkpoint。保持 schedule 尚未啟用，直到這次測試也確認成功。
9. 最後啟用 `daily-update.yml` 的 `schedule`，時間 `0 22 * * *`（台灣 06:00）。GitHub 可能延遲啟動。檔案每天放入私人 Drive，Mac 不需開機。

## 工作流程限制

工作只允許 default branch 與公開儲存庫執行；預設使用免費標準 `macos-26-intel`，手動執行可選 `macos-15-intel` 作為容量不足時的備援；選項只允許這兩種免費標準執行器，不使用 self-hosted 或 Larger runner，也不呼叫 Codex／ChatGPT。GitHub Pages 的 artifact 只包含明確白名單內容，保留 1 天；沒有私人 artifact 或 cache。免費帳戶的儲存額度與其他儲存庫共用，啟用前應確認可用額度並將付費支出限制維持為零。[GitHub 計費](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

每 28 天最多一次的 date-only Git 提交僅維護排程活動，不包含財務內容、不重新發布網站。它需要這個獨立儲存庫的 `contents: write`。維護提交前會先同步主分支再 rebase，避免開發提交造成非快轉拒絕。維護提交失敗不改變已驗證的公開資料；應檢查排程是否接近 60 天無儲存庫活動的限制。

## 本機指令

```sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
node --test tests/data.test.mjs
python3 -m automation.run preview --manifest .private/sources.json --output .private/preview
python3 -m http.server 4174 --bind 127.0.0.1 --directory .private/preview
```

preview 不會連線寫入 Drive，不會發布。只有受控的 `stage`／`finalize` 模式會在明確允許後使用雲端長期授權。`stage` 產出 dist 並暫存私人 pending；`finalize` 先檢查正式網址的 releaseId，再確認有效基準。

## 開休市閘門

`automation.market_calendar` 在私密資料存取及 OCR 安裝之前執行。它以執行當時的台灣／紐約當地日期查核各市場交易日，只有兩邊確定休市才輸出 `should_update=false` 與 `BOTH_MARKETS_CLOSED_SKIP`。任一市場確定開市就繼續；若無法確定是否兩邊休市，回報錯誤並保留正式版本。

排程仍為 UTC `0 22 * * *`。一般手動執行也遵守同一閘門，只有手動勾選既有 Force publish 才可為維護明確略過休市限制。閘門測試先行，不會讀取私人 Drive 或 OCR 截圖。官網年度資料在每次需要判斷平日時重新讀取，跨年會依各市場年份分別查核，不維護寫死的假日清單。
