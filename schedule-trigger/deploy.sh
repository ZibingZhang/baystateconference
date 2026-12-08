#!/bin/sh
set -e

cd "$(dirname "$0")"

aws cloudformation deploy \
  --region us-east-2 \
  --template-file template.yaml \
  --stack-name bsc-schedule-trigger \
  --capabilities CAPABILITY_NAMED_IAM
