#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXT_SRC="$BASE_DIR/Extension"
WF_SDK="${WF_SDK:-$BASE_DIR/WorkflowSDK/WorkflowExtensionsSDK.sdk}"
FCP_APP="${FCP_APP:-/Applications/Final Cut Pro.app}"
BUNDLE_PREFIX="${BUNDLE_PREFIX:-com.local}"
MAC_SDK="${MAC_SDK:-/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk}"
SWIFTC="${SWIFTC:-/Library/Developer/CommandLineTools/usr/bin/swiftc}"

if [[ ! -d "$WF_SDK" ]]; then
    echo "Error: WorkflowExtensionSDK.sdk not found at $WF_SDK" >&2
    echo "Download Apple's Workflow Extensions SDK and set WF_SDK=/path/to/WorkflowExtensionSDK.sdk" >&2
    exit 1
fi

BUILD_DIR="$EXT_SRC/build"
APP_BUNDLE="$BUILD_DIR/FCPAutoSubtitle.app"
APPEX_BUNDLE="$APP_BUNDLE/Contents/PlugIns/FCPAutoSubtitleExtension.appex"

rm -rf "$BUILD_DIR"
mkdir -p "$APP_BUNDLE/Contents/MacOS"
mkdir -p "$APPEX_BUNDLE/Contents/MacOS"

# 1. Host App Info.plist & binary
cat > "$APP_BUNDLE/Contents/Info.plist" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh_TW</string>
    <key>CFBundleDisplayName</key>
    <string>FCP Auto Subtitle</string>
    <key>CFBundleExecutable</key>
    <string>FCPAutoSubtitle</string>
    <key>CFBundleIdentifier</key>
    <string>${BUNDLE_PREFIX}.FCPAutoSubtitle</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>FCPAutoSubtitle</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>13.0</string>
</dict>
</plist>
EOF

"$SWIFTC" \
    -sdk "$MAC_SDK" \
    -target arm64-apple-macosx13.0 \
    -parse-as-library \
    -framework Cocoa \
    "$EXT_SRC/HostAppMain.swift" \
    -o "$APP_BUNDLE/Contents/MacOS/FCPAutoSubtitle"

# 2. Workflow Extension Info.plist, Entitlements & binary
cat > "$APPEX_BUNDLE/Contents/Info.plist" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh_TW</string>
    <key>CFBundleDisplayName</key>
    <string>Auto Subtitle</string>
    <key>CFBundleExecutable</key>
    <string>FCPAutoSubtitleExtension</string>
    <key>CFBundleIdentifier</key>
    <string>${BUNDLE_PREFIX}.FCPAutoSubtitle.Extension</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>Auto Subtitle</string>
    <key>CFBundlePackageType</key>
    <string>XPC!</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>13.0</string>
    <key>NSExtension</key>
    <dict>
        <key>NSExtensionPointIdentifier</key>
        <string>com.apple.FinalCut.WorkflowExtension</string>
        <key>ProExtensionPrincipalViewControllerClass</key>
        <string>AutoSubtitleViewController</string>
    </dict>
    <key>NSViewClipsToBounds</key>
    <true/>
</dict>
</plist>
EOF

cat > "$BUILD_DIR/ext.entitlements" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>com.apple.security.app-sandbox</key>
    <true/>
    <key>com.apple.security.network.client</key>
    <true/>
    <key>com.apple.security.files.user-selected.read-only</key>
    <true/>
</dict>
</plist>
EOF

cat > "$BUILD_DIR/app.entitlements" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>com.apple.security.app-sandbox</key>
    <true/>
</dict>
</plist>
EOF

"$SWIFTC" \
    -sdk "$MAC_SDK" \
    -target arm64-apple-macosx13.0 \
    -parse-as-library \
    -import-objc-header "$EXT_SRC/BridgingHeader.h" \
    -I "$WF_SDK/usr/include" \
    -F "$WF_SDK/Library/Frameworks" \
    -L "$WF_SDK/usr/lib" \
    -lProExtension \
    -framework Cocoa \
    -framework ProExtensionHost \
    -application-extension \
    -Xlinker -rpath -Xlinker "@executable_path/../Frameworks" \
    -Xlinker -rpath -Xlinker "@loader_path/Frameworks" \
    -Xlinker -e -Xlinker _ProExtensionMain \
    "$EXT_SRC/AutoSubtitleViewController.swift" \
    -o "$APPEX_BUNDLE/Contents/MacOS/FCPAutoSubtitleExtension"

# 3. Embed ProExtensionHost.framework into appex so dyld resolves @rpath inside sandbox
mkdir -p "$APPEX_BUNDLE/Contents/Frameworks"
cp -R "/Applications/Final Cut Pro.app/Contents/Frameworks/ProExtensionHost.framework" "$APPEX_BUNDLE/Contents/Frameworks/"
codesign --force --sign - "$APPEX_BUNDLE/Contents/Frameworks/ProExtensionHost.framework"

# 4. Codesign (ad-hoc) & install to /Applications
codesign --force --sign - --entitlements "$BUILD_DIR/ext.entitlements" "$APPEX_BUNDLE"
codesign --force --sign - --entitlements "$BUILD_DIR/app.entitlements" "$APP_BUNDLE"

rm -rf "/Applications/FCPAutoSubtitle.app"
cp -R "$APP_BUNDLE" "/Applications/FCPAutoSubtitle.app"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "/Applications/Final Cut Pro.app/Contents/Helpers/RegisterProExtension.app"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "/Applications/FCPAutoSubtitle.app"
sleep 1
pluginkit -a "/Applications/FCPAutoSubtitle.app/Contents/PlugIns/FCPAutoSubtitleExtension.appex"
pluginkit -e use -i "${BUNDLE_PREFIX}.FCPAutoSubtitle.Extension"
echo "BUILD_AND_REGISTER_OK"
