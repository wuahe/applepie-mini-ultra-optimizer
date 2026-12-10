# 在書房用 Mac 電腦直接操作 ApplePie mini Ultra（無線 ADB ＋ scrcpy）

不想每次設定 App、登入帳號或排錯都窩在地下室車上發動引擎猛戳中控螢幕？

只要將 **ApplePie mini Ultra（`APM1688`）** 拔回家中插上一般 **5V/2A USB 充電器**，透過 **無線 ADB ＋ `scrcpy`**，就能直接把車機畫面即時投影到 Mac 桌面上，用滑鼠和鍵盤輕鬆操控、清理背景發熱 App 與抓取即時系統日誌。

---

## 一、環境準備（僅需設定一次）

### 1. Mac 安裝 `adb` 與 `scrcpy`
使用 Homebrew 安裝免費開源工具：
```bash
brew install android-platform-tools scrcpy
```
*(若 Homebrew 自動更新太久，可改執行 `HOMEBREW_NO_AUTO_UPDATE=1 brew install android-platform-tools scrcpy`。)*

### 2. 車機端開啟「開發人員選項」與「USB 偵錯」
在車上（或接螢幕時）先完成以下一次性的授權準備：
1. 點左側齒輪 **「設定」** → 往下滑點 **「更多設定」** → 滑到最底部點 **「關於平板電腦」**。
2. 滑到最底部連續點擊 **「版本號碼」7 次**，直到出現「您現在已是開發人員」。
3. 返回上一頁點 **「系統」** → **「開發人員選項」**。
4. 確認開啟：
   - **「使用開發人員選項」**（開啟）
   - **「USB 偵錯」**（開啟）
   - **「停用 ADB 授權逾時」**（建議開啟，避免七天後需要重新授權）
   - ⚠️ **請勿開啟「無線偵錯」**（副標：`連上 Wi-Fi 時啟用偵錯模式`），部分系統重開機時會干擾 `5555` 埠導致 `Connection refused`。

### 3. 開啟車機內建無線 ADB（Port `5555`）
- 回到車機左側齒輪 **「設定」** → 滑到最底部連續點擊 **「ApplePie mini Ultra 版本」8 次**，即會啟動內建無線 ADB（Port `5555`，重開機自動關閉）。
- 首次從 Mac 連線時若出現 `unauthorized`，在車機畫面彈出的授權視窗勾選 **「一律允許透過這台電腦進行」→「允許」**，之後即可自動連線。

---

## 二、設定您的專屬車機 IP 並一鍵投影

因為每台路由器或手機熱點配發給車機的區網 IP 皆不同，建議將自己的車機 IP 單獨存在本機 `device.env`（已加入 `.gitignore`，不會被推上 GitHub）：

1. **查看車機 IP**：
   - 車機插上 5V 充電器，等待約 30～45 秒自動連上家中 Wi-Fi（或手機熱點）。
   - 至家中路由器管理頁、手機熱點「已連線裝置」，或車機「更多設定 → 網路和網際網路 → Wi-Fi」查看車機 IP。
2. **建立本機 IP 設定檔**（請先進入 `mac-adb` 資料夾）：
   ```bash
   cd mac-adb
   cp device.env.example device.env
   ```
   打開 `mac-adb/device.env`，將 `DEVICE_IP` 改為您查到的車機 IP（例如 `192.168.1.50`）。
3. **一鍵連線＋投影到 Mac 桌面**：
   ```bash
   ./connect_mac.sh
   ```
   *(若在專案根目錄執行，直接打 `./mac-adb/connect_mac.sh` 即可，腳本會自動讀取 `mac-adb/device.env`。)*
   - 預設以 `--no-audio` 靜音模式啟動（最穩、不閃斷）。
   - 若需要同步從 Mac 播放車機聲音，可加上 `--audio`：
     ```bash
     ./connect_mac.sh --audio
     ```
   - 也可不改檔案，直接臨時指定 IP：
     ```bash
     ./connect_mac.sh 192.168.1.50
     ```

*(若想手動下指令，等效為：`adb connect <車機IP>:5555 && scrcpy -s <車機IP>:5555 --max-size 1280 --no-audio`)*

### `scrcpy` 常用快捷鍵
- **滑鼠右鍵**：返回（Back）
- **`Cmd + H`**：回主畫面（Home）
- **`Cmd + S`**：多工切換 App（App Switch）
- **`Cmd + ↑` / `Cmd + ↓`**：調整音量

---

## 三、在 Mac 上常用的 ADB 調校與排錯指令

*(以下 `<車機IP>` 請替換為您的車機實際 IP；若已執行 `source device.env`，可直接用 `$DEVICE_IP`)*

### 1. 一次套用免刷機系統優化
```bash
adb -s <車機IP>:5555 shell '
setprop persist.vendor.cne.feature 0
setprop persist.traced.enable 0
settings put global wifi_sleep_policy 2
settings put global captive_portal_mode 0
settings put global block_untrusted_touches 0
'
```
- `block_untrusted_touches 0`：保留車機懸浮球（快捷小圓點）同時解除 Android 13 彈出視窗無法點擊的封鎖。

### 2. 解決手機版 App（如 `iQIYI`）在車機寬螢幕登入按鈕被切掉
部分手機版 App 的登入彈窗在車機寬矮螢幕（`1264×640`）上會超出邊界被截斷：
1. **暫時切換為直立手機比例（`720×1280`）**：
   ```bash
   adb -s <車機IP>:5555 shell 'wm size 720x1280'
   ```
2. 在 Mac 視窗上順利完成 App 登入。
3. **登入完成後 1 秒還原原廠車機比例**：
   ```bash
   adb -s <車機IP>:5555 shell 'wm size reset'
   ```

### 3. 調整車機媒體音量防止破音
原廠預設媒體音量為滿格 `15/15`，部分原車主機（如福斯 VW MIB）播放 YouTube 大聲段落容易破音；可降為 `12/15`（80%），日常音量改由方向盤／主機旋鈕控制：
```bash
adb -s <車機IP>:5555 shell 'cmd media_session volume --stream 3 --set 12'
```

### 4. 即時系統健檢（溫度、CPU、記憶體、Wi-Fi、錯誤排行）
```bash
adb -s <車機IP>:5555 shell '
echo "=== THERMAL (C) ==="
for z in /sys/class/thermal/thermal_zone*; do
  t=$(cat $z/type 2>/dev/null); v=$(cat $z/temp 2>/dev/null)
  [ -n "$v" ] && [ "$v" -gt 45000 ] 2>/dev/null && echo "  $t: $((v/1000))C"
done | head -n 12
echo "=== MEM & LOAD ==="
uptime; free -h
echo "=== TOP CPU ==="
top -b -n 1 | head -n 15
echo "=== WIFI ==="
dumpsys wifi | grep -E "mWifiInfo|Link speed|Frequency" | head -n 5
echo "=== TOP ERROR TAGS ==="
logcat -d -t 1000 *:E | awk "{print \$6}" | sort | uniq -c | sort -nr | head -n 10
'
```

### 5. 查看與清理背景吃 CPU 的 App
- 列出所有第三方 App 套件名稱：
  ```bash
  adb -s <車機IP>:5555 shell 'pm list packages -3'
  ```
- 卸載背景狂吃 CPU 或沒用到的 App：
  ```bash
  adb -s <車機IP>:5555 shell 'pm uninstall <package_name>'
  ```
