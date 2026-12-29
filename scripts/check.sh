#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
site_python=site/.venv-wsl/bin/python

python3 -W error -m unittest -q
"$site_python" site/manage.py makemigrations --check --dry-run
"$site_python" site/manage.py test storefront --pattern='case_*.py'
node --test tests/*.cjs
git diff --check
