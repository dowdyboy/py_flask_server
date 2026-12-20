#!/usr/bin/env bash
docker run --rm python:3.12-slim python -c "from zoneinfo import ZoneInfo; import os; print('zoneinfo:', ZoneInfo('Asia/Shanghai')); print('zoneinfo dir:', os.path.isdir('/usr/share/zoneinfo'))"
echo "exit=$?"
