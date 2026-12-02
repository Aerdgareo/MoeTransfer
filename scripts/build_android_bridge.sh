#!/usr/bin/env bash
# 编译 pywebview 的 Android 桥，产出 lib/pywebview-android.jar。
#
# 为什么不用上游的 gradle：那是 com.android.library 插件 + AGP 8.1 的完整工程，
# 为了 7 个零依赖的 Java 文件拉一整套构建链不划算。源码只 import android.* 和
# java.*，用 javac 直接对着 android.jar 编就够了。
#
# 用法：
#   ANDROID_HOME=/path/to/sdk scripts/build_android_bridge.sh
# 前置：JDK 11+（javac），SDK 里装了 platforms;android-<API>
set -euo pipefail

cd "$(dirname "$0")/.."

API="${ANDROID_API:-33}"
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
if [ -z "$SDK" ]; then
    echo "请设置 ANDROID_HOME 指向 Android SDK 根目录" >&2
    exit 1
fi

ANDROID_JAR="$SDK/platforms/android-$API/android.jar"
if [ ! -f "$ANDROID_JAR" ]; then
    echo "找不到 $ANDROID_JAR" >&2
    echo "先执行：sdkmanager \"platforms;android-$API\"" >&2
    exit 1
fi

if ! command -v javac >/dev/null 2>&1; then
    echo "需要 JDK（找不到 javac）" >&2
    exit 1
fi

OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT

# --release 8 而不是 -bootclasspath：android.jar 只提供 android.* 与 org.json，
# java.* 用 JDK 自带的 Java 8 API 子集即可，源码没用到更新的东西。
# -Xlint:-options 是压掉 JDK 对旧目标版本的提示，不影响产物。
javac --release 8 -Xlint:-options -classpath "$ANDROID_JAR" \
    -d "$OUT" android-bridge/src/com/pywebview/*.java

mkdir -p lib
jar --create --file lib/pywebview-android.jar -C "$OUT" .

echo "已生成 lib/pywebview-android.jar（$(du -h lib/pywebview-android.jar | cut -f1)，API $API）"
