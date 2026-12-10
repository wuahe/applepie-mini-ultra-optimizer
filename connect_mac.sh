#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$SCRIPT_DIR/device.env"

# 1. Load local device.env if present
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

ADB_PORT="${ADB_PORT:-5555}"
AUDIO_MODE="no-audio"
IP_ARG=""

# 2. Parse optional args: [IP] [--audio]
for arg in "$@"; do
  case "$arg" in
    --audio)
      AUDIO_MODE="audio"
      ;;
    --no-audio)
      AUDIO_MODE="no-audio"
      ;;
    -h|--help)
      echo "用法: $0 [車機IP] [--audio | --no-audio]"
      echo ""
      echo "建議先複製範本設定本機 IP（已加入 .gitignore，不會上傳 GitHub）："
      echo "  cp device.env.example device.env"
      echo "  # 編輯 device.env 內的 DEVICE_IP"
      echo ""
      echo "範例："
      echo "  $0                    # 讀取 device.env 並以靜音模式投影（最穩定）"
      echo "  $0 --audio            # 讀取 device.env 並同步播放車機聲音"
      echo "  $0 192.168.1.50       # 臨時指定 IP 連線"
      exit 0
      ;;
    *)
      IP_ARG="$arg"
      ;;
  esac
done

TARGET_IP="${IP_ARG:-${DEVICE_IP:-}}"

if [[ -z "$TARGET_IP" ]]; then
  echo "❌ 尚未設定車機 IP。"
  echo "請先建立本機設定檔："
  echo "  cp device.env.example device.env"
  echo "並將 device.env 中的 DEVICE_IP 改為您的車機 IP，或直接執行："
  echo "  $0 <車機IP>"
  exit 1
fi

SERIAL="${TARGET_IP}:${ADB_PORT}"

echo "🔌 正在連線至 ApplePie mini Ultra (${SERIAL})..."
adb connect "$SERIAL"

echo "🖥️  啟動 scrcpy 桌面投影..."
if [[ "$AUDIO_MODE" == "audio" ]]; then
  exec scrcpy -s "$SERIAL" --max-size 1280 --audio-buffer=250
else
  exec scrcpy -s "$SERIAL" --max-size 1280 --no-audio
fi
