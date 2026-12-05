#!/bin/bash
cd "$(dirname "$0")"
if [ ! -f "data/health.db" ] && [ -f "export.xml" ]; then
  echo "Building initial health database from export.xml..."
  python3 convert_export.py export.xml
fi
echo "Starting Personal Health Dashboard at http://127.0.0.1:8765 ..."
python3 dashboard.py
