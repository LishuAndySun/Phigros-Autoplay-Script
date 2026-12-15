#!/bin/sh
set -eu
cd "$(dirname "$0")"
adb push build/phi-touch-monitor.jar /data/local/tmp/phi-touch-monitor.jar
# Output stays in /data/local/tmp. Each run replaces the previous JSONL file.
adb shell "su 0 sh -c 'CLASSPATH=/data/local/tmp/phi-touch-monitor.jar app_process / PhiTouchMonitor /data/local/tmp/phi-touch-monitor.jsonl 0 ${1:-60000}'"
