#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本次扫描前 6 名画成日 K / 成交量对比图。"""
from __future__ import annotations

import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from ashare_pattern_scanner import history

ROOT = Path(__file__).resolve().parent
SCAN_DATE = "2026-11-25"
CSV_PATH = ROOT / "scan_results" / f"pattern_matches_{SCAN_DATE}.csv"
OUT_PATH = ROOT / f"similar_patterns_{SCAN_DATE}.png"

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Arial Unicode MS"]
plt.rcParams["axes.unicode_minus"] = False

with CSV_PATH.open(encoding="utf-8-sig", newline="") as file:
    selected = [row for row in csv.DictReader(file) if row["代码"] not in {"002122", "002242"}][:6]
if not selected:
    raise SystemExit("没有候选可绘制")

fig, axes = plt.subplots(len(selected), 2, figsize=(16, 2.8 * len(selected)), squeeze=False,
                         gridspec_kw={"width_ratios": [4, 1]}, facecolor="white")
up_color = "#d62728"
down_color = "#159447"
ma_colors = ["#222222", "#d8a400", "#a05195"]

for row_index, item in enumerate(selected):
    code = item["代码"]
    market = 1 if item["市场"] == "沪" else 0
    rows = history(code, market, SCAN_DATE.replace("-", ""), 70)[-32:]
    closes = [r["close"] for r in rows]
    volumes = [r["volume"] for r in rows]
    x_values = list(range(len(rows)))
    ax = axes[row_index][0]
    ax_vol = axes[row_index][1]

    for x, row in zip(x_values, rows):
        color = up_color if row["close"] >= row["open"] else down_color
        ax.vlines(x, row["low"], row["high"], color=color, linewidth=0.8)
        bottom = min(row["open"], row["close"])
        height = abs(row["close"] - row["open"])
        if height == 0:
            ax.hlines(bottom, x - 0.32, x + 0.32, color=color, linewidth=1)
        else:
            ax.add_patch(Rectangle((x - 0.32, bottom), 0.64, height,
                                   facecolor="white" if color == up_color else color,
                                   edgecolor=color, linewidth=0.9))
        ax_vol.bar(x, row["volume"] / 10000, width=0.65, color=color)

    for period, color in zip((5, 10, 20), ma_colors):
        ma = [None if i + 1 < period else sum(closes[i + 1 - period:i + 1]) / period
              for i in range(len(closes))]
        valid_x = [x for x, value in zip(x_values, ma) if value is not None]
        valid_y = [value for value in ma if value is not None]
        ax.plot(valid_x, valid_y, color=color, linewidth=1.1, label=f"MA{period}")

    ax.set_title(
        f"{row_index + 1}. {item['名称']}（{code}）  相似分 {item['形态相似分_0至100']}  "
        f"近3日 {item['近3日涨幅%']}%  量比 {item['近3日量比_前10日']}",
        loc="left", fontsize=12, fontweight="bold", pad=8,
    )
    tick_positions = [0, len(rows) // 2, len(rows) - 1]
    ax.set_xticks(tick_positions, [rows[i]["date"][5:] for i in tick_positions])
    ax.grid(axis="y", alpha=0.18)
    ax.legend(loc="upper left", frameon=False, fontsize=8, ncol=3)
    ax.margins(x=0.015)
    ax_vol.set_title("成交量（万手）", fontsize=10, pad=8)
    ax_vol.set_xticks(tick_positions, [rows[i]["date"][5:] for i in tick_positions], fontsize=8)
    ax_vol.grid(axis="y", alpha=0.18)
    ax_vol.tick_params(axis="y", labelsize=8)

    for axis in (ax, ax_vol):
        axis.spines["top"].set_visible(False)
        axis.spines["right"].set_visible(False)

fig.suptitle(f"A股“回撤/筑底后放量转强”候选 · {SCAN_DATE} 收盘 · 前复权",
             fontsize=17, fontweight="bold", y=0.997)
fig.text(0.01, 0.003, "红色为上涨、绿色为下跌；相似分仅衡量与两张截图的价格及成交量路径相似程度，不代表上涨概率。",
         fontsize=10, color="#555555")
fig.tight_layout(rect=(0, 0.012, 1, 0.985), h_pad=2.2)
fig.savefig(OUT_PATH, dpi=160, bbox_inches="tight")
print(OUT_PATH)
