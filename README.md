# ApplePie mini Ultra (APM1688) Firmware Optimizer

<p align="center">
  <img src="https://www.navlynx.com.tw/images/ApplePie%20mini%20UltraII.png" alt="NAVLYNX ApplePie mini Ultra" width="240" />
</p>

> 🔍 **機型辨識提醒**：ApplePie mini Ultra 第一代（`APM1688`）與第二代 Ultra II（`APM1688S`）外觀極為相似，動手前請務必至車機主畫面左側齒輪 **「設定」→ 滑到最底部「ApplePie mini Ultra 版本」** 確認版本號開頭為 **`APM1688`**。

針對 **NAVLYNX ApplePie mini Ultra 第一代（`APM1688` / Qualcomm Snapdragon 662 `SM6115` / 8GB RAM）** 的 Android 13 原廠韌體所製作的**輕量、安全、可重現**一鍵優化工具。

> ⚠️ **免責聲明與刷機風險提醒**
> - 本專案**不包含任何原廠韌體檔案或專有二進位檔**，所有使用者皆須自行至 NAVLYNX 官方網站下載正版韌體。
> - 刷入非官方修改之韌體永遠存在一定風險（尤其刷機中途若車子熄火斷電或 USB 鬆脫可能導致變磚），請自行評估並承擔風險。
> - **僅適用於第一代 ApplePie mini Ultra（`APM1688` / `bengal`）**。第二代 Ultra II（`APM1688S` / Snapdragon 680）或其他機型**切勿使用**（腳本內建防呆檢查會自動中止）。

---

## 解決哪些痛點？

拆解官方 Android 13 韌體（`SM6115.01.EAU.2026-03-11`）後，發現系統雖升級至 Android 13，但底層 `vendor` 分區仍沿用 Android 11 的手機省電與低階機預設，造成：
1. **連手機熱點（尤其 Pixel / Android 15~16 熱點）極慢、難自動連上**（插電車機開著手機休眠省電、DFS 慢速掃描、廣播過濾、隨機 MAC、高通 CNE 干擾與 `wpa_supplicant -dd` 除錯負載）。
2. **8GB RAM 卻鎖死 `128MB` 單一 App 記憶體上限**，導致導航／YouTube 容易卡死或 OOM。
3. **缺少高通 SSR 子系統獨立重啟保護**，Wi-Fi / 藍牙模組偶發異常時直接觸發整機重開機。

本工具只對 **`vendor.img` 與 `system.img` 內的 4 個純文字設定檔進行「同長度原位覆寫」**，完全不動 `boot`、`dtbo`、`vbmeta` 或任何二進位程式，100% 保留 SELinux 權限與 `ext4` 結構。

---

## 具體修改清單（共 4 個文字設定檔）

| 檔案路徑 | 修改內容 | 目的 |
| :--- | :--- | :--- |
| `/vendor/etc/wifi/WCNSS_qcom_cfg.ini` | `gEnableImps=0`, `gEnableBmps=0`, `gEnablePowerSaveOffload=0`, `gEnableMemDeepSleep=0`, `gEnableDFSChnlScan=0`, `gAllowDFSChannelRoam=0`, `McastBcastFilter=0`, `gEnableMacAddrSpoof=0`, `gEnableNUDTracking=0`, `gEnablefwlog=0` | 關閉插電車機不需要的省電休眠、DFS 被動慢掃描、廣播過濾、隨機 MAC、NUD 誤判與除錯日誌 |
| `/vendor/etc/init/android.hardware.wifi.supplicant-service.rc` | 移除 `-dd` 除錯旗標 | 降低 CPU 與 I/O 負擔 |
| `/vendor/build.prop` | `dalvik.vm.heapgrowthlimit=256m`（原 `128m`）、`dalvik.vm.heapsize=512m`（原 `256m`）、新增 `persist.vendor.ssr.restart_level=ALL_ENABLE` | 解放 8GB RAM 記憶體上限，並啟用 Wi-Fi/BT 子系統獨立重啟防止整機重開 |
| `/system/build.prop` | `persist.vendor.cne.feature=0`、`persist.traced.enable=0` | 關閉干擾純熱點的高通 CNE 與背景追蹤 |

完整技術分析與給原廠之建議詳見 [VENDOR_FEEDBACK.md](VENDOR_FEEDBACK.md)。

---

## 製作與開發工具（Tools Used）

本專案的分析、拆包驗證、原位修補腳本撰寫與排錯皆透過以下工具協作完成：
- **[Google Antigravity](https://antigravity.google/)**（AI 模型：**Gemini 4 Neon**）— AI Agent 開發與除錯協作（負責 OTA 格式拆解、APK/設定檔診斷、撰寫原位修改與 CrAU v2 打包驗簽腳本、逐步排解車機刷機報錯）
- **Python 3（標準函式庫）** — 撰寫 `optimize_apm1688.py`（Protobuf 編解碼、ext4 讀取與同長度原位覆寫、LZMA 重壓縮、OTA 偏移計算與校驗）
- **OpenSSL CLI** — AOSP `testkey` 驗證、CrAU v2 RSA-SHA256 雙簽章與 SignApk Whole-file PKCS#7 簽章
- **Bugjaeger（Android）** — 車上免電腦透過 Pixel 10 Pro 連接車機無線 ADB（Port `5555`）進行免刷機調校與診斷

---

## 完整改造與實戰排錯過程（How It Was Built）

整個從分析到成功刷機上路的流程如下，可供其他車友或使用 Google Antigravity 客製化韌體時參考：

1. **韌體拆包與可行性檢查**：
   - 使用 Google Antigravity 拆解官方 2.48 GB `APM1688.zip`，確認為高通 `bengal`（SM6115）標準 A/B OTA（`payload.bin` 內含 `ext4` 分區）。
   - 驗證外層與內層簽章皆採用 AOSP 公開 `testkey`，且頂層 `vbmeta` 已關閉 dm-verity（`flags=0x1`），確認具備安全修改條件。
2. **問題根因定位**：
   - 檢視 `vendor/etc/wifi/WCNSS_qcom_cfg.ini`、`wpa_supplicant`、`vendor/build.prop`、`system/build.prop` 與車機系統 APK（`ApplePieSetting.apk`、`SystemUpdater.apk`、`UsbService.apk`）。
   - 揪出 Wi-Fi 慢連主因（插電車機啟用手機省電休眠、DFS 慢速掃描、廣播過濾、隨機 MAC、NUD 誤判、高通 CNE 干擾、`wpa_supplicant -dd`）與畫面卡死／重開主因（8GB RAM 卻鎖死 `128m/256m` 記憶體上限、缺少高通 SSR 獨立重啟）。
   - 同步從 `ApplePieSetting.apk` 查出車機內建無線 ADB 快捷開關（連點 ApplePie 版本號 8 次開啟 Port `5555`）。
3. **同長度原位修改（Zero-Risk Ext4 Patching）**：
   - 不重建 `ext4` 檔案系統、不動 `boot`/`dtbo`/`vbmeta` 與二進位檔，直接對 4 個純文字設定檔做「同位元組長度原位覆寫」，100% 保留 SELinux 權限與檔案系統結構。
4. **上車實測並逐一打通 3 個刷機報錯**：
   - **關卡 1：`MSG_ANDROID_FILE_ERROR`** → 反組譯 `SystemUpdater.apk` 並比對原廠檔頭，發現原廠 ZIP 最前面有 **40 bytes 專屬檔頭**（`applepie` + 32 個 `0x00`），且記憶卡須放對齊新偏移量的 `applepie_update.json`；補回檔頭並產出對應 JSON 後通過。
   - **關卡 2：`EngineErrorCode: null (29)`（`kDownloadOperationHashMismatch`）** → 比對 `update_metadata.proto`，修正 `InstallOperation` 的 `data_sha256_hash` 欄位編號為 **field `8`** 後，全部 2,573 個區塊全數寫入通過。
   - **關卡 3：`EngineErrorCode: null / 18`（`kDownloadPayloadPubKeyVerificationError`）** → 實測原廠 `APM1688.zip` 確認 CrAU v2 檔尾簽章雜湊範圍**不包含**中段的 `metadata_signature`；修正後順利完成刷機並自動重啟進入主畫面。
5. **實測驗證與封裝開源**：
   - 實際上路測試，連接 Pixel 10 Pro 熱點速度明顯變快。
   - 將整套驗證通過的流程整合為單檔腳本 `optimize_apm1688.py`（加入 4 項防呆檢查與 5 項自動校驗），移除所有原廠檔案後開源分享。

---

## 環境需求

- **Python 3.8+**（僅使用標準函式庫，免安裝任何第三方 pip 套件）
- **`openssl` CLI**（macOS / Linux 皆內建）
- 磁碟可用空間約 **10 GB**（暫存解壓分區與輸出 2.48 GB OTA 檔用，完成後會自動清除暫存）
- 需能連線網路（執行時會自動從 AOSP 官方公開來源取得公開 `testkey.pk8` 並比對公鑰指紋；亦可透過 `--key` 指定本機 `testkey.pem`）

---

## 使用步驟

### 1. 自行下載原廠韌體
前往 NAVLYNX 官方下載頁下載 ApplePie mini Ultra（`APM1688`）最新版原廠韌體：
- 官方下載頁：https://www.navlynx.com.tw/download_in_a1.asp
- 2026-03-11 官方資料夾：https://drive.google.com/drive/folders/1itt2euSCdBUdgULuR6ImJa0fFb5VKSPf?usp=drive_link

將下載好的原廠 **`APM1688.zip`** 放進本專案資料夾（原廠原檔會保留不動，不會被覆蓋）。

### 2. 一鍵產生並校驗優化版韌體
```bash
python3 optimize_apm1688.py APM1688.zip
```

腳本會自動執行：
1. **4 項安全防呆檢查**（不符合即中止，防止誤刷他機）：
   - 驗證 40-byte `applepie` 專屬檔頭
   - 驗證 `ota-type=AB` 與 `pre-device=bengal`
   - 驗證憑證為 AOSP 公開 `testkey`
   - 驗證頂層 `vbmeta` 已關閉 dm-verity（`flags & 0x1`）
2. 同長度原位修改 `vendor.img` 與 `system.img` 的 4 個設定檔。
3. 增量重建 `payload.bin`、以 AOSP `testkey` 完成 CrAU v2 雙簽章與 SignApk Whole-file 簽章、補回 40-byte 檔頭並產出精準對齊的 `applepie_update.json`。
4. **自動執行 5 項完整獨立校驗**（含全數 2,500+ 個 `InstallOperation` `field 8` SHA-256 雜湊、CrAU v2 檔尾簽章、SignApk CMS 簽章與 JSON 偏移比對）。

執行成功後會產生兩個檔案：
- `APM1688_optimized.zip`
- `applepie_update.json`

*(亦可使用 `python3 optimize_apm1688.py --verify-only APM1688_optimized.zip applepie_update.json` 單獨執行 5 項校驗。)*

### 3. 寫入記憶卡並上車更新
1. 準備 **FAT32 或 exFAT** 格式的 MicroSD 記憶卡。
2. 將這兩個檔案一起複製到記憶卡**根目錄**：
   - `APM1688_optimized.zip` → **務必改名為 `APM1688.zip`**
   - `applepie_update.json` → 維持原檔名（**切勿混用原廠的 JSON**）
3. 車機進入主畫面後插入記憶卡 → 點選更新。
4. 等電源燈號顯示**紅燈閃爍**時取出記憶卡。
5. **全程保持車輛發動供電（切勿熄火斷電）**，約 10～15 分鐘完成後會自動重開機回主畫面。

---

## 推薦搭配的免刷機優化（0% 風險）

1. **手機熱點設定（尤其 Pixel / Android 15~16）**：
   - 熱點安全性改為 **`WPA2-個人`**（避免 `WPA2/WPA3 混合模式` 與舊版驅動握手逾時），頻段選 `2.4 與 5 GHz`（勿選 6 GHz）。
   - 車機連上後，進該 Wi-Fi 詳細設定將隱私權改為 **「使用裝置 MAC 位址」**。
2. **關閉 Play 商店自動更新**：
   - Play 商店 → 設定 → 網路偏好設定 → 自動更新應用程式 → **不要自動更新應用程式**（避免每次冷開機連上網就在背景狂更新造成前 5 分鐘卡頓）。
3. **防止 YouTube 畫面凍結（特別針對福斯 VW MIB 等原車主機）**：
   - 車機左側齒輪 **「設定」** → 開啟 **「畫面修復模式(i 幀)」**（強制定期重送 CarPlay H.264 關鍵幀，大幅減少播影片時原車螢幕定格）。
   - 播放 YouTube 時進齒輪設定 → **關閉「環境模式（Ambient mode）」**，並將 Wi-Fi 畫質設為「數據節省模式」或 `720p`。
4. **開啟「開發人員選項」與無線 ADB（保留「快捷小圓點」同時解除彈出視窗無法點擊）**：
   - **開啟開發人員選項**：車機左側齒輪 **「設定」** → 往下滑點 **「更多設定」** → 滑到最底部點 **「關於平板電腦」** → 滑到最底部連點 **「版本號碼」7 次** → 返回上一頁點 **「系統」** → **「開發人員選項」** → 確認開啟 **「使用開發人員選項」**、**「USB 偵錯」**（可一併開啟 **「停用 ADB 授權逾時」**；請勿開啟「無線偵錯」）。
   - **開啟無線 ADB（Port `5555`）**：回到左側齒輪 **「設定」** → 滑到最底部連點 **「ApplePie mini Ultra 版本」8 次**（重開機自動關閉）。
   - 用手機（如 Bugjaeger）或電腦連線後執行（關機重開依然有效）：
     ```sh
     settings put global block_untrusted_touches 0
     ```

---

## 在書房用 Mac 電腦直接操作車機（無線 ADB ＋ scrcpy）

不想窩在車上低頭戳中控螢幕設定 App 或排錯？可將 ApplePie mini Ultra 拔上樓插 5V 充電器，透過無線 ADB ＋ `scrcpy` 直接把車機畫面投到 Mac 桌面，用滑鼠鍵盤操作與即時健檢。

所有 Mac 投影工具與設定皆獨立整理在 [`mac-adb/`](mac-adb/) 資料夾：
- 完整操作與常用 ADB 指南：[mac-adb/README.md](mac-adb/README.md)
- 本機 IP 設定範本：[mac-adb/device.env.example](mac-adb/device.env.example)（複製為 `mac-adb/device.env` 填入自己的車機 IP，已加入 `.gitignore` 不會上傳）
- 一鍵連線投影腳本：[mac-adb/connect_mac.sh](mac-adb/connect_mac.sh)（執行 `./mac-adb/connect_mac.sh` 自動讀取 `mac-adb/device.env` 並啟動 `scrcpy`）

---

## 給開發者 / AI 協作的擴充說明

若您遇到其他特定問題並希望客製化修改：
- **先抓證據再改**：透過上述無線 ADB（Port `5555`）抓取 `logcat`、`/sys/fs/pstore/`、`/data/vendor/ssrdump/` 定位根因。
- **擴充 Patch**：修改 `optimize_apm1688.py` 中的 `Target Configuration Patches` 區塊，務必維持**同長度原位覆寫**原則（以註解空白補齊長度），即可直接沿用已實戰驗證的打包與 5 項校驗管線。
- **三個已踩平的 ApplePie OTA 封裝細節**（腳本已內建處理）：
  1. 檔案開頭固定有 40 bytes `b"applepie" + b"\x00" * 32` 檔頭（缺少會報 `MSG_ANDROID_FILE_ERROR`）。
  2. `InstallOperation` 的 `data_sha256_hash` 為 protobuf **field 8**（錯誤會報 `EngineErrorCode 29`）。
  3. CrAU v2 尾端 `payload_signature` 雜湊範圍為 `header + manifest + all_op_data`，**不包含** `metadata_signature`（錯誤會報 `EngineErrorCode 18`）。

---

## License

[MIT License](LICENSE)
