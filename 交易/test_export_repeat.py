# -*- coding: utf-8 -*-
"""验证同一分钟重复导出不会覆盖，并检查工作簿内容。"""
import csv
import json
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook
from ashare_pattern_scanner import export_excel

root = Path(__file__).resolve().parent / "compatibility_test"
with (root / "results" / "pattern_matches_2026-11-25.csv").open(encoding="utf-8-sig", newline="") as file:
    rows = list(csv.DictReader(file))
summary = json.loads((root / "results" / "scan_summary_2026-11-25.json").read_text(encoding="utf-8"))
generated = datetime.fromisoformat(summary["generated_at"])
first = Path(summary["excel"])
second = export_excel(rows, summary, first.parent, generated)
assert second != first and second.exists() and first.exists(), "同分钟文件被覆盖"
assert generated.strftime("%Y%m%d_%H%M") in second.name, "文件名未使用网络北京时间"
book = load_workbook(second, read_only=True, data_only=True)
assert book.sheetnames == ["扫描结果", "运行信息", "筛选条件", "数据来源"]
assert book["扫描结果"]["A6"].value == "002685"
assert book["数据来源"].max_row >= 5
book.close()
print(f"REPEAT_EXPORT_OK: {second}")
