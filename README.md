# ARS2AMR

ARS2AMR 讀取 AOI 匯出的 XML 和影像，將重新命名的影像與改寫路徑的 XML 存到 SFC 暫存目錄，並送一份 XML 到 AMR。

## 在 Windows 啟動

1. 安裝 uv。已有 WinGet 的電腦可執行下列指令。其他安裝方式見 [uv 官方安裝文件](https://docs.astral.sh/uv/getting-started/installation/)。

   ```powershell
   winget install --id astral-sh.uv -e
   ```

2. 在專案目錄編輯 [config.json](config.json)，確認來源磁碟與輸出目錄可由執行程式的帳號存取。使用 Windows 工作排程器時，也要確認排程帳號能存取設定中的磁碟機代號。

3. 在專案目錄執行下列指令。uv 會依照 `.python-version` 選用 Python 3.12，並建立本機虛擬環境。

   ```powershell
   uv sync --locked
   uv run --locked python ARS2AMR.py
   ```

程式每輪掃描結束後會等待 1 秒再繼續。按 `Ctrl+C` 結束。只掃描一次時，使用下列指令。

```powershell
uv run --locked python ARS2AMR.py --once
```

第一次試跑可將 `config.json` 複製為 `config.test.json`，把來源指向 AOI 資料副本，並設定獨立的輸出目錄。兩處 XML 都成功輸出後，程式會刪除該筆來源 XML。試跑時可指定測試設定檔。

```powershell
uv run --locked python ARS2AMR.py --once --config .\config.test.json
```

## 補處理指定日期或時間區段

按日期掃描指定的 `YYYYMMDD` 目錄及其子目錄。`--date` 接受 `YYYY-MM-DD` 或 `YYYYMMDD`。

```powershell
uv run --locked python ARS2AMR.py --date 2026-11-18
```

按時間區段補資料時，同時指定 `--start` 和 `--end`。程式會掃描區段涵蓋的日期目錄，並依來源 XML 檔名末尾的 `YYYYMMDDHHMMSS` 時間戳篩選。起訖時間都包含在內，跨日也適用。請使用 AOI 檔名所用的本地時間。

```powershell
uv run --locked python ARS2AMR.py --start 2026-11-18T23:00:00 --end 2026-11-19T01:00:00
```

兩種補資料模式都掃描一輪後結束，也可以搭配 `--config`。補資料需要仍存在的來源 XML 和影像。兩處 XML 都成功輸出後，程式會刪除該筆來源 XML。

## 設定

Windows 路徑在 JSON 中要寫成 `"W:\\"` 或 `"D:\\Project\\J58\\sfcTemp"`。相對路徑以設定檔所在的目錄為基準。

| 設定 | 用途 |
| --- | --- |
| `folder_path.src_xml` | AOI 匯出根目錄。預設掃描執行電腦當天的 `YYYYMMDD` 資料夾及其子目錄。 |
| `folder_path.folder_sfcTemp` | 存放輸出 XML 和影像的暫存目錄。 |
| `folder_path.folder_AMR` | 接收改寫後 XML 的 AMR 目錄。 |
| `folder_path.folder_AMR_Error_Image` | 接收影像驗證失敗的來源 XML。 |
| `folder_path.folder_AMR_Error_Xml` | 接收檔名或 XML 格式錯誤的來源 XML。 |
| `debug_mode` | 設為 `true` 時啟用除錯日誌。`debug.log` 與正在使用的設定檔放在同一個目錄。 |
| `images.validation` | 影像驗證模式。預設為 `any_available`。 |
| `images.wait_seconds` | 等待影像最長秒數，預設為 2。 |

### 影像驗證

- `any_available` 要求每個有影像引用的 `Image` 或 `Window` 至少有一張可讀取的影像。等待時間到仍缺其中一張時，會複製找得到的影像，並清空輸出 XML 中缺圖的欄位。
- `both_required` 要求每個有影像引用的 `Image` 或 `Window` 的 `PicPath1` 與 `PicPath2` 都指向可讀取的檔案。
- 沒有影像引用的 `PASS` XML 仍會輸出。沒有影像引用的 `FAIL` XML，或任一有引用的節點完全沒有可讀取影像，會移到影像錯誤目錄。

## AOI 檔案與輸出位置

- 來源 XML 檔名使用 `<條碼>_<YYYYMMDDHHMMSS>.xml`，根元素為 `Panel`。程式從 `PicPath1` 和 `PicPath2` 取出檔名，到來源 XML 的同一層尋找影像。
- SFC 輸出目錄為 `<folder_sfcTemp>/<YYYY-MM-DD>/<時間戳>/`，內含 `<時間戳>_<條碼>_T.xml` 與對應影像。輸出 XML 裡的影像路徑以 SFC 暫存根目錄為基準。
- AMR 目錄會收到一份同名 XML。程式先複製影像，再發布 XML。

## 排查缺圖與掃描問題

| 現象 | 檢查方式 |
| --- | --- |
| `sfcTemp` 只有 XML | 先看 XML 的 `Panel Status`。若為 `PASS` 且沒有影像引用，只有 XML 是正常結果。 |
| 缺少其中一張影像 | 在 `debug.log` 搜尋 `omitted missing image(s)`，確認列出的影像是否已匯出到來源 XML 同一層。若影像到達較慢，可調整 `images.wait_seconds`。 |
| `FAIL` XML 沒有進到輸出目錄 | 查看 `folder_AMR_Error_Image` 與 `debug.log` 的原因，確認 AOI 影像檔名、可讀取性及目前的驗證模式。 |
| 程式完全掃不到 XML | 確認 `src_xml` 指向日期目錄的上一層，來源有對應日期的 `YYYYMMDD` 目錄，且執行帳號能讀取該位置。 |
