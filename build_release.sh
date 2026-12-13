#!/bin/bash
# Build a distributable LaunchBloom app, zip archive, and SHA-256 checksum.
#
# Optional environment variables:
#   LAUNCHBLOOM_REPO     GitHub repository URL, e.g.
#                        https://github.com/owner/LaunchBloom
#                        If unset, update checking is disabled in config.json.
#   LAUNCHBLOOM_DONATE   Donation URL (defaults to the author's Afdian page).
#   DEVELOPER_ID         Developer ID Application identity for hardened-runtime
#                        signing. If unset, the app is ad-hoc signed.
#   NOTARY_PROFILE       notarytool keychain profile. Requires DEVELOPER_ID;
#                        the app is submitted, stapled, and then re-zipped.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
OUT="$SRC/dist"
APP="$OUT/发射台.app"
RES="$APP/Contents/Resources"
BUILD_TMP="$(mktemp -d "${TMPDIR:-/tmp}/launchbloom-build.XXXXXX")"
trap 'rm -rf "$BUILD_TMP"' EXIT

warn() {
    echo "警告：$*" >&2
}

die() {
    echo "错误：$*" >&2
    exit 1
}

# The runtime depends on the system Python. This is only a build-machine
# warning: the build itself does not use Python to assemble the app.
if [ ! -x /usr/bin/python3 ]; then
    warn "/usr/bin/python3 不存在；目标 Mac 需要可用的系统 Python 3。"
elif ! xcode-select -p >/dev/null 2>&1; then
    warn "未检测到 Xcode Command Line Tools；未安装它的 Mac 首次运行 /usr/bin/python3 时可能弹出安装提示。"
fi

REQUIRED_FILES=(
    VERSION
    launchpad_main.swift
    index.html
    server.py
    build_meta.py
    enrich_desc.py
    catalog.json
    cats.json
    applogo.png
    AppIcon.icns
)
missing=0
for file in "${REQUIRED_FILES[@]}"; do
    if [ ! -f "$SRC/$file" ]; then
        echo "缺少必需文件：$file" >&2
        missing=1
    fi
done
[ "$missing" -eq 0 ] || die "请补齐上述文件后重新构建。"

for command_name in swiftc lipo plutil codesign zip shasum; do
    command -v "$command_name" >/dev/null 2>&1 \
        || die "缺少构建命令：$command_name"
done

VERSION="$(tr -d '[:space:]' < "$SRC/VERSION")"
[ -n "$VERSION" ] || die "VERSION 文件为空。"
if ! printf '%s' "$VERSION" | grep -Eq '^[0-9]+(\.[0-9]+){1,3}([-.+][0-9A-Za-z.-]+)?$'; then
    die "VERSION 格式无效：$VERSION"
fi

REPO="${LAUNCHBLOOM_REPO:-}"
DONATE="${LAUNCHBLOOM_DONATE:-https://ifdian.net/a/infni}"
UPDATE_ENABLED=false
if [ -z "$REPO" ]; then
    warn "未设置 LAUNCHBLOOM_REPO；config.json 将禁用检查更新。"
elif printf '%s' "$REPO" | grep -Eq '^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(\.git)?/?$'; then
    REPO="${REPO%/}"
    REPO="${REPO%.git}"
    UPDATE_ENABLED=true
else
    die "LAUNCHBLOOM_REPO 必须是 https://github.com/owner/repository 形式：$REPO"
fi
printf '%s' "$DONATE" | grep -Eq '^https://[^[:space:]"\\]+$' \
    || die "LAUNCHBLOOM_DONATE 必须是有效的 https URL。"

json_escape() {
    printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'
}

# Refuse to recursively delete anything other than this project's dist/.
[ "$OUT" = "$SRC/dist" ] || die "输出目录异常：$OUT"

echo "==> 编译 universal2 原生壳（macOS 13.0+）"
swiftc "$SRC/launchpad_main.swift" \
    -target arm64-apple-macosx13.0 \
    -O \
    -o "$BUILD_TMP/launchbloom-arm64" \
    -framework Cocoa -framework WebKit -framework Carbon
swiftc "$SRC/launchpad_main.swift" \
    -target x86_64-apple-macosx13.0 \
    -O \
    -o "$BUILD_TMP/launchbloom-x86_64" \
    -framework Cocoa -framework WebKit -framework Carbon
lipo -create \
    "$BUILD_TMP/launchbloom-arm64" \
    "$BUILD_TMP/launchbloom-x86_64" \
    -output "$BUILD_TMP/launchbloom"
ARCHS="$(lipo -archs "$BUILD_TMP/launchbloom")"
case " $ARCHS " in
    *" arm64 "*) ;;
    *) die "universal2 二进制缺少 arm64：$ARCHS" ;;
esac
case " $ARCHS " in
    *" x86_64 "*) ;;
    *) die "universal2 二进制缺少 x86_64：$ARCHS" ;;
esac
echo "    架构：$ARCHS"

echo "==> 组装 App bundle"
rm -rf "$OUT"
mkdir -p "$APP/Contents/MacOS" "$RES"
cp "$BUILD_TMP/launchbloom" "$APP/Contents/MacOS/launchbloom"
chmod +x "$APP/Contents/MacOS/launchbloom"

# Read-only resources only. No personal app/group JSON and no donation QR.
cp "$SRC/index.html" "$SRC/splash.html" "$SRC/server.py" "$SRC/build_meta.py" \
   "$SRC/enrich_desc.py" "$SRC/catalog.json" "$SRC/cats.json" \
   "$SRC/applogo.png" "$SRC/AppIcon.icns" "$RES/"

# 统一权限：资源 0644（多用户可读），可执行文件 0755
find "$APP" -type d -exec chmod 755 {} +
find "$APP" -type f -exec chmod 644 {} +
chmod 755 "$APP/Contents/MacOS/launchbloom"

cat > "$RES/config.json" <<EOF
{
  "version": "$(json_escape "$VERSION")",
  "repo": "$(json_escape "$REPO")",
  "donate": "$(json_escape "$DONATE")",
  "updateEnabled": $UPDATE_ENABLED
}
EOF

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key><string>launchbloom</string>
    <key>CFBundleIdentifier</key><string>com.launchbloom.app</string>
    <key>CFBundleName</key><string>发射台</string>
    <key>CFBundleDisplayName</key><string>发射台</string>
    <key>CFBundleIconFile</key><string>AppIcon</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleVersion</key><string>$VERSION</string>
    <key>CFBundleShortVersionString</key><string>$VERSION</string>
    <key>LSMinimumSystemVersion</key><string>13.0</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSHumanReadableCopyright</key><string>本地运行，数据不出本机</string>
</dict>
</plist>
EOF
plutil -lint "$APP/Contents/Info.plist"

ZIP_NAME="LaunchBloom-$VERSION.zip"
ZIP_PATH="$OUT/$ZIP_NAME"

make_zip() {
    rm -f "$ZIP_PATH"
    (cd "$OUT" && zip -qry "$ZIP_NAME" "发射台.app")
}

if [ -n "${DEVELOPER_ID:-}" ]; then
    echo "==> 使用 Developer ID 签名（hardened runtime）"
    codesign --force --options runtime --timestamp \
        --sign "$DEVELOPER_ID" "$APP"
else
    echo "==> ad-hoc 签名"
    warn "未设置 DEVELOPER_ID；此包未经 Developer ID 签名和公证，下载用户可能被 Gatekeeper 拦截。"
    codesign --force --sign - "$APP"
fi
codesign --verify --deep --strict --verbose=2 "$APP"

if [ -n "${NOTARY_PROFILE:-}" ]; then
    [ -n "${DEVELOPER_ID:-}" ] \
        || die "设置 NOTARY_PROFILE 时必须同时设置 DEVELOPER_ID。"
    command -v xcrun >/dev/null 2>&1 || die "缺少构建命令：xcrun"
    echo "==> 提交公证"
    make_zip
    xcrun notarytool submit "$ZIP_PATH" \
        --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$APP"
    xcrun stapler validate "$APP"
    codesign --verify --deep --strict --verbose=2 "$APP"
elif [ -n "${DEVELOPER_ID:-}" ]; then
    warn "已用 Developer ID 签名但未设置 NOTARY_PROFILE；此包尚未公证。"
fi

echo "==> 打包 zip 和 SHA-256"
make_zip
(cd "$OUT" && shasum -a 256 "$ZIP_NAME" > "$ZIP_NAME.sha256")

echo "完成：$ZIP_PATH"
echo "校验：$ZIP_PATH.sha256"
du -h "$ZIP_PATH"
cat "$ZIP_PATH.sha256"
