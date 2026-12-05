#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用新浪财经 2026-11-26 报价中的昨收价核验扫描末端收盘价。"""
from __future__ import annotations

import csv
import re
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
CODES = ["002685", "600410", "001358", "600467", "002042", "600103", "002122", "002242"]
symbols = [("sh" if code.startswith("6") else "sz") + code for code in CODES]
response = requests.get(
    "https://hq.sinajs.cn/list=" + ",".join(symbols),
    headers={"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0"},
    timeout=20,
)
response.raise_for_status()
response.encoding = "gbk"

with (ROOT / "scan_results" / "pattern_matches_2026-11-25.csv").open(encoding="utf-8-sig", newline="") as file:
    scan_rows = {row["代码"]: row for row in csv.DictReader(file)}
# 样本股已从候选表剔除，昨收来自截图涨幅反推/腾讯日线。
expected = {code: float(scan_rows[code]["收盘价"]) for code in CODES if code in scan_rows}
expected.update({"002122": 3.59, "002242": 38.56})

checks = []
for symbol in symbols:
    match = re.search(rf'hq_str_{symbol}="([^"]+)"', response.text)
    if not match:
        raise RuntimeError(f"缺少 {symbol} 报价")
    fields = match.group(1).split(",")
    code = symbol[2:]
    previous_close = float(fields[2])
    quote_date = fields[30]
    difference = previous_close - expected[code]
    checks.append({
        "代码": code,
        "名称": fields[0],
        "报价日期": quote_date,
        "新浪昨收": previous_close,
        "扫描或样本昨收": expected[code],
        "差值": round(difference, 4),
        "核验": "一致" if abs(difference) <= 0.011 else "不一致",
    })

out = ROOT / "scan_results" / "verification_top6_2026-11-25.csv"
with out.open("w", encoding="utf-8-sig", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=list(checks[0]))
    writer.writeheader()
    writer.writerows(checks)
for row in checks:
    print(row)
if any(row["核验"] != "一致" for row in checks):
    raise SystemExit("存在昨收不一致")
print("前六名及两只样本的末端收盘价均核验一致。")
