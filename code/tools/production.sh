#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
runtime=${PYTHON:-python3}
"$runtime" code/main.py --split scored --inference-config code/config/inference.production.json --traces-dir code/traces --resume
"$runtime" code/evaluation/main.py
