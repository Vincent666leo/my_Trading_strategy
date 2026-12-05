# -*- coding: utf-8 -*-
"""自动关闭看板，仅用于验证Tkinter能否真实启动。"""
import csv
import json
from pathlib import Path

from ashare_pattern_scanner import show_dashboard

root = Path(__file__).resolve().parent / "compatibility_test"
with (root / "results" / "pattern_matches_2026-11-25.csv").open(encoding="utf-8-sig", newline="") as file:
    rows = list(csv.DictReader(file))
summary = json.loads((root / "results" / "scan_summary_2026-11-25.json").read_text(encoding="utf-8"))
show_dashboard(rows, summary, Path(summary["excel"]), auto_close_ms=400)
print("DASHBOARD_SMOKE_OK")
