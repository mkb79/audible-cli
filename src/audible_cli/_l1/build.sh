#!/usr/bin/env bash
# Build the on-phone helper into a DEX jar that app_process can run directly.
# Needs: javac, an Android platform jar and dx (or d8). On Debian:
#   apt install default-jdk-headless aapt libandroid-sdk-23-java? (android-sdk-platform-23)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ANDROID_JAR="${ANDROID_JAR:-/usr/lib/android-sdk/platforms/android-23/android.jar}"
DX="${DX:-/usr/lib/android-sdk/build-tools/debian/dx}"
BUILD="$(mktemp -d)"
trap 'rm -rf "$BUILD"' EXIT
mkdir -p "$BUILD/classes"
find "$HERE/java" -name '*.java' > "$BUILD/sources.txt"
javac -source 8 -target 8 -bootclasspath "$ANDROID_JAR" -classpath "$ANDROID_JAR" \
    -d "$BUILD/classes" @"$BUILD/sources.txt"
"$DX" --dex --output "$BUILD/classes.dex" "$BUILD/classes"
rm -f "$HERE/audible-l1.jar"
(cd "$BUILD" && zip -q -X "$HERE/audible-l1.jar" classes.dex)
ls -la "$HERE/audible-l1.jar"
