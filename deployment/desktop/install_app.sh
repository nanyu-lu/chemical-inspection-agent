#!/usr/bin/env bash
# 一条命令：构建 → 打 dmg → 覆盖安装到 ~/Applications → 清空中间件
#
# 本机约定（用户要求）：本地只保留一份软件。
#   ~/Applications/化工巡检.app                  ← 唯一可运行副本
#   ~/Applications/化工巡检-v<版本>-<arch>.dmg    ← 唯一安装包
#   build/ dist/ 只作为过程中转，跑完即删。
#
# 用法：bash deployment/desktop/install_app.sh [版本号]
set -euo pipefail
cd "$(dirname "$0")/../.."

APP_NAME="化工巡检"
DEST="${HOME}/Applications/${APP_NAME}.app"
BUILD_APP="build/dist/${APP_NAME}.app"

echo "▶ 1/4 PyInstaller 构建中…"
uv run pyinstaller deployment/desktop/chem.spec --noconfirm \
  --distpath build/dist --workpath build/work >/dev/null

if [ ! -d "$BUILD_APP" ]; then
  echo "❌ 构建失败：找不到 $BUILD_APP"
  exit 1
fi

echo "▶ 2/4 生成 dmg（先做，才能用构建目录里的 .app）"
bash deployment/desktop/make_dmg.sh "$@"

echo "▶ 3/4 覆盖安装到 ${DEST}"
mkdir -p "${HOME}/Applications"
# 先退掉正在运行的老版本，避免"文本文件忙"
osascript -e "quit app \"${APP_NAME}\"" >/dev/null 2>&1 || true
pkill -f "Applications/${APP_NAME}.app/Contents/MacOS" >/dev/null 2>&1 || true
sleep 2
rm -rf "$DEST"
mv "$BUILD_APP" "$DEST"          # mv 而非 cp：保证同一时刻只有一份
xattr -cr "$DEST"

echo "▶ 4/4 清理中间件"
rm -rf build dist

echo "✓ 安装完成：$DEST"
shasum -a 256 "${DEST}/Contents/MacOS/ChemInspect"
ls -lh "${HOME}/Applications/""${APP_NAME}""-v"*.dmg 2>/dev/null || true
