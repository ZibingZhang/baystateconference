#!/bin/sh
set -e

cd "$(dirname "$0")"

find function -name "__pycache__" -type d -exec rm -rf {} +
find function -name "*.pyc" -delete

sam build

if [ -f samconfig.toml ]; then
  sam deploy
else
  sam deploy --guided
fi
