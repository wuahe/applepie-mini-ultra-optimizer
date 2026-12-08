# ApplePie mini Ultra（APM1688）Wi-Fi 連線與系統穩定度優化建議回報

## 一、裝置與基準韌體資訊
- **機型**：NAVLYNX ApplePie mini Ultra 第一代（`APM1688`，Qualcomm Snapdragon 662 / SM6115，8GB RAM / 128GB ROM）
- **基準韌體版本**：官方 2026-03-11 版（`ro.build.display.id=SM6115.01.EAU.2026-03-11 09:57`，Android 13 System + Android 11 Vendor）
- **測試熱點環境**：Google Pixel 10 Pro（Android 15/16 雙頻熱點）

## 二、原版韌體遇到之問題
1. **Wi-Fi 自動連線緩慢、不易自動連上**：開機後常需等待很久，甚至必須手動進入 Wi-Fi 設定點選熱點才能連上。
2. **播放影音偶發畫面凍結與當機重開**：播放 YouTube 時偶爾會出現「聲音繼續播放、畫面卡死且觸控無回應」，嚴重時整機自動重開機。

---

## 三、修改檔案與參數對照（共 4 個設定檔）

### 1. `/vendor/etc/wifi/WCNSS_qcom_cfg.ini`
原版沿用手機電池省電與掃描預設值，不適合車內常駐供電之車機環境；修改如下：

| 參數 | 原廠值 | 修改後 | 說明 |
| :--- | :---: | :---: | :--- |
| `gEnableImps` | `1` | `0` | 關閉閒置省電休眠（車機為 USB 供電，無需電池省電） |
| `gEnableBmps` | `1` | `0` | 關閉 Beacon 省電模式，減少喚醒延遲與斷線 |
| `gEnablePowerSaveOffload` | `2` | `0` | 關閉省電卸載 |
| `gEnableMemDeepSleep` | `1` | `0` | 關閉記憶體深層休眠 |
| `gEnableDFSChnlScan` | `1` | `0` | 關閉 5GHz DFS 頻道被動掃描，大幅縮短開機自動掃描時間 |
| `gAllowDFSChannelRoam` | `1` | `0` | 關閉 DFS 頻道漫遊掃描 |
| `McastBcastFilter` | `3` | `0` | 關閉過嚴的廣播／多播封包過濾，避免 ARP／DHCP 延遲 |
| `gEnableMacAddrSpoof` | `1` | `0` | 關閉隨機 MAC 欺騙，提升對手機個人熱點的自動重連相容性 |
| `gEnableNUDTracking` | `1` | `0` | 避免 ARP 探測偶發超時造成不必要的主動斷線重連 |
| `gEnablefwlog` | `1` | `0` | 關閉 WLAN 韌體持續除錯記錄，降低系統負擔 |

### 2. `/vendor/etc/init/android.hardware.wifi.supplicant-service.rc`
- **修改前**：`-O/data/vendor/wifi/wpa/sockets -dd \`
- **修改後**：移除 `-dd`（最高等級除錯輸出旗標）
- **說明**：正式版韌體不需開啟 `-dd` 詳細除錯日誌，可降低 CPU 與 I/O 負擔。

### 3. `/vendor/build.prop`
| 屬性 | 原廠值 | 修改後 | 說明 |
| :--- | :---: | :---: | :--- |
| `dalvik.vm.heapgrowthlimit` | `128m` | `256m` | 本機具 8GB RAM，原 `128m` 為低階 2GB 裝置配置，易造成 Android 13 影音／導航 App OOM 卡死 |
| `dalvik.vm.heapsize` | `256m` | `512m` | 對應 4GB～8GB RAM Android 13 標準配置 |
| `persist.vendor.ssr.restart_level` | *(未設定)* | `ALL_ENABLE` | 啟用高通子系統獨立重啟，避免 WLAN／藍牙模組偶發異常時直接觸發整機重開機 |

### 4. `/system/build.prop`
| 屬性 | 原廠值 | 修改後 | 說明 |
| :--- | :---: | :---: | :--- |
| `persist.vendor.cne.feature` | `1` | `0` | 關閉高通 CNE 連線引擎，減少純熱點連線環境下對 Wi-Fi 自動連線的干擾 |
| `persist.traced.enable` | `1` | `0` | 關閉常駐系統追蹤（Perfetto traced），降低背景資源與發熱壓力 |

---

## 四、修改後實測結果
- 實際刷入上述修改並上路測試後，**車機連接手機熱點的速度已有感變快**，不需再頻繁手動重連。

## 五、額外提供原廠工程團隊參考之觀察
1. **新版手機熱點相容性（WPA2/WPA3 與 PMF）**：Android 15/16 手機（如 Pixel 10 Pro）熱點預設為 `WPA2/WPA3 混合模式`，與本機 Android 11 Vendor 的 `wpa_supplicant`（`pmf=1`）容易在自動連線時握手逾時；若能在驅動或設定層改善相容性，可大幅降低一般車主的連線困擾。
2. **影音播放畫面凍結問題**：`system/build.prop` 目前啟用 `persist.sys.force_sw_gles=1`，在播放高畫質 YouTube（如 1080p60 或開啟環境模式）並同時執行 `SharkCarPlay` H.264 畫面推流時，容易導致畫面與觸控凍結（聲音仍繼續播放）。建議原廠評估軟硬解與推流負載優化。
3. **散熱配置**：`/vendor/etc/thermal-engine.conf` 目前為空白預設檔，建議原廠確認車內高溫環境下的溫控保護策略。
