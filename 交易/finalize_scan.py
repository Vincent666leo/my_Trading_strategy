#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""剔除样本、修正本次摘要，并用 iFinD 复核前六名关键指标。"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
DATE = "2026-11-25"
CSV_PATH = ROOT / "scan_results" / f"pattern_matches_{DATE}.csv"
SUMMARY_PATH = ROOT / "scan_results" / f"scan_summary_{DATE}.json"

with CSV_PATH.open(encoding="utf-8-sig", newline="") as file:
    reader = csv.DictReader(file)
    fieldnames = reader.fieldnames
    rows = [row for row in reader if row["代码"] not in {"002122", "002242"}]
for row in rows:
    if row["代码"].startswith(("688", "689")):
        row["近5日平均成交额_亿元"] = f"{float(row['近5日平均成交额_亿元']) / 100:.2f}"
with CSV_PATH.open("w", encoding="utf-8-sig", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)

summary = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
summary["data_source"] = "新浪财经沪深京A股名单；腾讯公开前复权日线；iFinD复核前六名"
summary["matched_before_top_limit"] = 50
summary["written_rows"] = len(rows)
summary["excluded_reference_codes"] = ["002122", "002242"]
summary["amount_note"] = "腾讯日线不直接提供成交额，程序以典型价格×统一后的成交量估算，仅用于流动性门槛。"
SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

scan = pd.read_csv(CSV_PATH, dtype={"代码": str}).set_index("代码")
verify = pd.concat([pd.read_csv(ROOT / "verify_top_1.csv", dtype={"thscode": str}),
                    pd.read_csv(ROOT / "verify_top_2.csv", dtype={"thscode": str})], ignore_index=True)
verify["time"] = verify["time"].astype(str)
checks = []
for code in ["002685", "600410", "001358", "600467", "002042", "600103"]:
    suffix = ".SH" if code.startswith("6") else ".SZ"
    data = verify[verify["thscode"] == code + suffix].sort_values("time")
    if len(data) < 14:
        raise RuntimeError(f"{code}复核数据不足")
    closes = data["close"].astype(float).tolist()
    volumes = data["volume"].astype(float).tolist()
    ifind_close = closes[-1]
    ifind_return_3d = (closes[-1] / closes[-4] - 1) * 100
    ifind_volume_ratio = (sum(volumes[-3:]) / 3) / (sum(volumes[-13:-3]) / 10)
    source_row = scan.loc[code]
    checks.append({
        "代码": code,
        "名称": source_row["名称"],
        "扫描收盘": source_row["收盘价"],
        "iFinD收盘": ifind_close,
        "扫描近3日涨幅%": source_row["近3日涨幅%"],
        "iFinD近3日涨幅%": round(ifind_return_3d, 2),
        "扫描量比": source_row["近3日量比_前10日"],
        "iFinD量比": round(ifind_volume_ratio, 2),
        "最后日期": data.iloc[-1]["time"],
    })
result = pd.DataFrame(checks)
result.to_csv(ROOT / "scan_results" / f"verification_top6_{DATE}.csv", index=False, encoding="utf-8-sig")
print(result.to_string(index=False))
print(f"结果文件已剔除样本，剩余 {len(rows)} 行；摘要已更新。")
