# 雲端部署與自動更新驗收

使用者已核准公開與自動化。正式網站為 <https://laibh82519.github.io/hamburger-retirement-journal/>，獨立儲存庫為 <https://github.com/laibh82519/hamburger-retirement-journal>。保留既有 UI、版面與「交易紀錄／目前持股」活頁；沒有修改 Kronos 或其排程。

## GitHub 雲端實跑

| 工作 | 結果 | 執行器工作時間 |
| --- | --- | --- |
| [46 項測試及免費 OCR 編譯](https://github.com/laibh82519/hamburger-retirement-journal/actions/runs/51282875357) | 通過；36 項 Python、10 項前端資料測試 | 94 秒 |
| [首次完整 Drive → OCR → Pages → checkpoint](https://github.com/laibh82519/hamburger-retirement-journal/actions/runs/51283370335) | 通過；僅上傳篩選後網站，正式版本與私人基準一致 | 96 秒，含排隊總計 4 分 55 秒 |
| [重跑、真實資料核對與錯誤保留驗收](https://github.com/laibh82519/hamburger-retirement-journal/actions/runs/51283838994) | 通過；更新與兩次額外重跑皆無新資料，沒有重新部署 | 104 秒，含額外驗收 |

前兩次 ARM 執行器測試因 GitHub 容量不足未取得機器，沒有執行應用程式；改用免費標準 `macos-26-intel` 後通過。首次發布期間，僅含日期的維護提交與開發提交衝突而被拒絕，不影響發布或 checkpoint；下一輪維護提交成功，程式亦已補上先 fetch／rebase 再 push 的處理。

## 真實來源與公開內容

| 項目 | 驗收結果 |
| --- | --- |
| 台股 | 29 檔，正確排除 3 筆券商摘要列 |
| 美股 | 32 檔，支援小數股數與 BRK/B 類別代號 |
| 持股資料日期 | 2026-12-22，依 Drive 最後修改時間換算台灣日期 |
| OCR | GitHub 執行器內使用 Apple Vision，無付費 OCR 或模型 API |
| 退休進度 | 第 424 天；41,434 元；目標 50,000 元；82.9% 交叉核對一致 |
| 預估倒數 | 2 個月 20 天，取自截圖；不依電腦時鐘自行遞減 |
| 真實歷史 | 1 筆，日期 2026-12-23；舊截圖輪廓不作為歷史數據 |
| 首次交易變化 | 0 筆，只建立有效基準，不假稱新買進 |

只有一組真實持股快照。新建倉、加碼、減碼、清倉等分類由合成資料測試確認；下一組真實庫存到達後才會出現真實異動。庫存變化可能來自轉帳、分割、更名等，不等同逐筆成交，不產生成交價。

## 重複與失敗保留

雲端 acceptance 重新下載真實來源，核對公開持股、OCR、倒數與歷史，連續兩次執行正式 stage 入口，均回報 `NO_NEW_DATA`。另將最新美股 CSV **只在記憶體內**替換為損壞內容，透過同一正式入口確認拒絕更新：沒有產生部署目錄、沒有寫入 checkpoint、公開 releaseId 及私人基準維持不變。測試沒有改動 Drive 原始檔案。

其他自動測試涵蓋：CSV 編碼與摘要檢查、空檔與截斷拒絕、價格變動不產生交易、疑似分割／更名保守判讀、OCR 缺欄與金額／百分比矛盾拒絕、歷史重複與日期衝突、保留下降與超過 100%、發布失敗不前移基準，以及發布成功但 checkpoint 寫入失敗的下次恢復。

## 隱私與網站驗收

- 掃描公開儲存庫完整 Git 歷史：38 個來源 blob；未發現實際憑證、私人來源 ID、原始 CSV／圖片或私人目錄。後續純設定與文件變更另於完成時複查。
- 初版公開 JSON 僅包含持股名稱、代碼、各市場內比例、最近異動類型、退休進度與倒數。擁有者後續另核准公開股數、未實現損益及報酬率（見下方欄位升級紀錄）；成本、實際本金／市值、帳號、原始檔及憑證仍不直接公開。
- 正式網站的四個 HTML／JS／CSS 程式檔與稽核來源逐位元一致；部署使用 7 個檔案的明確白名單，沒有私人 artifact 或 cache。
- 原始 CSV、APP 圖片、私人憑證與後端程式路徑在公開網站皆無法取得。`.nojekyll` 是部署控制檔，GitHub 不公開提供此隱藏檔。
- 正式瀏覽器顯示 29／32 檔持股、首份基準、倒數與退休進度。390px 手機寬度無橫向溢出；未發現 JavaScript 錯誤。
- OAuth 使用正式自用模式；私人資料夾只讀，appDataFolder 保存獨立私人基準。GitHub Secrets 存放憑證與資料夾 ID。

## 免費與排程

每日台灣 07:00 對應 UTC `0 23 * * *`，已在主分支啟用。Mac 關機仍由 GitHub 雲端執行。GitHub 可能排隊或延遲，無法保證準時到分。[GitHub 排程限制](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

實跑每次約 1–2 分鐘，若每天均有新資料，以 96 秒 × 31 天估約 **50 分鐘／月**，預留至 90 分鐘。公開儲存庫使用標準執行器的計算免費、不扣私人儲存庫共用計算額度；工作流程拒絕私人儲存庫，沒有 Larger runner、AI API 或付費 OCR。[標準執行器免費規則](https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job)

本次部署 artifact 為 **21,923 bytes（21.4 KiB）**，保留 1 天，日常約一至兩份暫存，遠低於 GitHub Free 的 500 MB 共用儲存額度。帳戶既有 Actions 零元支出／超額封鎖已確認，未修改其他專案預算；額度不足時讓工作失敗、保留上一版，不轉用付費資源。[GitHub 計費](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

Google Drive API 維持免費標準用量，不開啟額外付費方案；每日僅少量讀取與私人狀態請求。[Drive 配額](https://developers.google.com/workspace/drive/api/guides/quotas)

## 日常操作及判讀範圍

每天將完整台股／美股 CSV（檔名分別包含「台股」「美股」）及最新 APP PNG／JPG 截圖放入原私人「交易明細」資料夾。最新格式錯誤時整次拒絕，不退回舊檔冒充新資料。Actions 失敗時，網站維持上次有效版本。

現金餘額與跨市場換算來源尚未提供，因此只公開各市場內股票占比。目標仍為核定 50,000 元；來源目標改變、空庫存、截圖裁切／APP 排版改變或 OCR 不確定時需核對。歷史從已確認紀錄持續累積，不推估缺漏。手動「管理紀錄」只改訪客本機預覽，不會改動正式資料。

## 持股欄位升級

擁有者已確認公開「股數、未實現損益、報酬率」，並接受可能反推出本金。台股未實現損益直接引用 CSV「預估損益」（TWD），美股引用「投資損益」（USD）；兩者報酬率均引用「報酬率」，不使用含息報酬率、不另算績效或成交價。小數股數與金額保留原始十進位精度，缺值顯示破折號。

本機 39 項 Python 測試及 12 項前端資料測試通過。61 檔實際持股三個欄位逐筆與原 CSV 核對一致，沒有缺值；390px 手機頁面無橫向溢出，持股表可獨立左右滑動。

私人狀態新增持股輸出格式版本。升級時即使 CSV 內容未變，仍重新解析兩個市場以補齊新欄位；不重建退休歷史、不新增假交易、不清除前一次交易批次。完成一次升級後，同資料重跑恢復跳過。
