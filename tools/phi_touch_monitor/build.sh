#!/bin/sh
set -eu
cd "$(dirname "$0")"
SDK=${ANDROID_SDK_ROOT:-/Users/lishuandysun/Library/Android/sdk}
mkdir -p build/classes
javac -source 8 -target 8 -cp "$SDK/platforms/android-37.0/android.jar" -d build/classes stubs/android/view/*.java PhiTouchMonitor.java
"$SDK/build-tools/36.0.0/d8" --lib "$SDK/platforms/android-37.0/android.jar" --output build/phi-touch-monitor.jar build/classes/PhiTouchMonitor*.class
