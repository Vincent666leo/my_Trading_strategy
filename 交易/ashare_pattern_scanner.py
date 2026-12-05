#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A股“回落/筑底后放量转强”形态扫描器。

数据来自新浪财经名单与腾讯公开前复权日线，不需要 AI、API Key 或 Token。
默认使用最近一个已收盘交易日，输出 CSV、运行摘要 JSON 和独立 Excel。
PyCharm运行后弹出本地看板；Kimi Work或定时任务可加 --no-gui 禁止弹窗。
Excel文件名使用网络服务器时间转换的北京时间，不读取电脑系统日期。

示例：
    python ashare_pattern_scanner.py
    python ashare_pattern_scanner.py --top 30 --workers 16
    python ashare_pattern_scanner.py --as-of 2026-11-25 --no-gui
    python ashare_pattern_scanner.py --excel-dir "E:\每日特定曲线盯盘1"

仅供技术形态研究，不构成投资建议。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import requests

SINA_LIST_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
UNIVERSE_CACHE = Path(__file__).resolve().parent / "stock_universe_cache.json"
DEFAULT_EXCEL_DIR = Path(r"E:\每日特定曲线盯盘1")
NETWORK_TIME_URLS = (
    "https://www.qq.com",
    "https://www.baidu.com",
    "https://www.sina.com.cn",
)
# 固定UTC+8可避免Windows未安装IANA时区库；时间本身仍来自网络服务器。
BEIJING_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}
THREAD_LOCAL = threading.local()

# 截图中可见 K 线的最后日期。形态模板取截至该日的 20 根日 K。
REFERENCES = (
    {"code": "002122", "market": 0, "name": "汇洲智能", "end": "20261119"},
    {"code": "002242", "market": 0, "name": "九阳股份", "end": "20260910"},
)


def session() -> requests.Session:
    if not hasattr(THREAD_LOCAL, "session"):
        s = requests.Session()
        s.headers.update(HEADERS)
        THREAD_LOCAL.session = s
    return THREAD_LOCAL.session


def remember_network_time(response: requests.Response) -> datetime | None:
    """读取HTTP服务器Date头并转北京时间，不读取电脑日期或时区。"""
    try:
        value = response.headers.get("Date")
        if not value:
            return None
        result = parsedate_to_datetime(value).astimezone(BEIJING_TZ)
        THREAD_LOCAL.last_beijing_time = result
        THREAD_LOCAL.last_beijing_time_source = f"HTTP Date：{response.url}"
        return result
    except (TypeError, ValueError):
        return None


def beijing_now_from_network() -> datetime:
    """获取网络北京时间；全部失败时才使用本次行情响应里的服务器时间。"""
    for url in NETWORK_TIME_URLS:
        response = None
        try:
            response = session().get(
                url,
                params={"_": random.randrange(1_000_000_000)},
                headers={"Cache-Control": "no-cache", "Referer": url},
                timeout=(4, 10),
                stream=True,
            )
            response.raise_for_status()
            result = remember_network_time(response)
            if result:
                return result
        except requests.RequestException:
            pass
        finally:
            if response is not None:
                response.close()
    cached = getattr(THREAD_LOCAL, "last_beijing_time", None)
    if cached:
        return cached
    raise RuntimeError("无法从网络获取北京时间。为避免使用电脑系统时间，本次未生成时间戳文件。")


def beijing_time_source() -> str:
    return getattr(THREAD_LOCAL, "last_beijing_time_source", "网络服务器HTTP Date")


def get_json(url: str, params: dict[str, Any], attempts: int = 3) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = session().get(url, params=params, timeout=(5, 15))
            response.raise_for_status()
            remember_network_time(response)
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("接口返回值不是 JSON 对象")
            return payload
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(min(8.0, 1.2 * 2**attempt) + random.random() * 0.6)
    raise RuntimeError(f"行情请求失败：{last_error}")


def stock_universe() -> list[dict[str, Any]]:
    """从新浪财经取得沪深京 A 股名单，不含基金债券；成功后缓存。"""
    raw_stocks: list[dict[str, Any]] = []
    page = 1
    try:
        while True:
            response = session().get(
                SINA_LIST_URL,
                params={"page": page, "num": 100, "sort": "symbol", "asc": 1,
                        "node": "hs_a", "symbol": ""},
                headers={"Referer": "https://finance.sina.com.cn"},
                timeout=(5, 25),
            )
            response.raise_for_status()
            remember_network_time(response)
            rows = response.json() or []
            if not isinstance(rows, list):
                raise ValueError("股票名单接口返回值异常")
            raw_stocks.extend(rows)
            if len(rows) < 100:
                break
            page += 1
            if page > 80:
                raise RuntimeError("股票列表分页异常")
            time.sleep(0.15)
    except Exception as exc:
        if not UNIVERSE_CACHE.exists():
            raise
        cached = json.loads(UNIVERSE_CACHE.read_text(encoding="utf-8"))
        print(f"名单接口暂不可用，改用 {cached['saved_at']} 的本地缓存：{exc}", flush=True)
        return cached["stocks"]

    stocks = []
    for row in raw_stocks:
        symbol = str(row.get("symbol") or "")
        code = str(row.get("code") or "")
        name = str(row.get("name") or "")
        if len(code) != 6 or not name or "ST" in name.upper() or "退" in name:
            continue
        stocks.append({
            "f12": code,
            "f13": 1 if symbol.startswith("sh") else 0,
            "f14": name,
            "f2": row.get("trade"),
            "f3": row.get("changepercent"),
            "f6": row.get("amount"),
            "f8": row.get("turnoverratio"),
            "f20": (row.get("mktcap") or 0) * 10000,
            "f21": (row.get("nmc") or 0) * 10000,
        })
    unique = {s["f12"]: s for s in stocks}
    result = list(unique.values())
    if len(result) < 4000:
        raise RuntimeError(f"股票名单仅 {len(result)} 只，拒绝使用不完整名单")
    saved_time = getattr(THREAD_LOCAL, "last_beijing_time", None) or beijing_now_from_network()
    UNIVERSE_CACHE.write_text(
        json.dumps({"saved_at": saved_time.isoformat(timespec="seconds"),
                    "stocks": result}, ensure_ascii=False),
        encoding="utf-8",
    )
    return result


def history(code: str, market: int, end: str, limit: int = 70) -> list[dict[str, Any]]:
    """腾讯前复权日线；成交量单位为手，成交额按典型价格估算。"""
    prefix = "sh" if market == 1 else ("bj" if code.startswith(("4", "8", "9")) else "sz")
    symbol = f"{prefix}{code}"
    end_date = datetime.strptime(end, "%Y%m%d").strftime("%Y-%m-%d")
    payload = get_json(
        KLINE_URL,
        {"param": f"{symbol},day,,{end_date},{limit},qfq"},
    )
    stock_data = (payload.get("data") or {}).get(symbol) or {}
    rows = stock_data.get("qfqday") or stock_data.get("day") or []
    result = []
    previous_close = None
    for fields in rows:
        if len(fields) < 6:
            continue
        open_, close, high, low, volume = map(float, fields[1:6])
        if code.startswith(("688", "689")):
            volume /= 100  # 科创板该接口返回股数，统一为手。
        typical_price = (open_ + close + high + low) / 4
        pct = (close / previous_close - 1) * 100 if previous_close else 0.0
        result.append(
            {
                "date": fields[0],
                "open": open_,
                "close": close,
                "high": high,
                "low": low,
                "volume": volume,
                "amount": typical_price * volume * 100,
                "amplitude": (high / low - 1) * 100 if low else 0.0,
                "pct": pct,
                "change": close - previous_close if previous_close else 0.0,
                "turnover": None,
            }
        )
        previous_close = close
    return result


def mean(values: list[float]) -> float:
    return sum(values) / len(values)


def correlation(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or len(a) < 3:
        return 0.0
    ma, mb = mean(a), mean(b)
    da = [x - ma for x in a]
    db = [x - mb for x in b]
    denom = math.sqrt(sum(x * x for x in da) * sum(x * x for x in db))
    if denom == 0:
        return 0.0
    return sum(x * y for x, y in zip(da, db)) / denom


def normalized_path(rows: list[dict[str, Any]]) -> tuple[list[float], list[float]]:
    window = rows[-20:]
    first_close = window[0]["close"]
    avg_volume = mean([max(r["volume"], 0.0) for r in window]) or 1.0
    prices = [math.log(max(r["close"], 0.0001) / first_close) for r in window]
    volumes = [math.log1p(max(r["volume"], 0.0) / avg_volume) for r in window]
    return prices, volumes


def reference_templates(scan_date: str) -> list[dict[str, Any]]:
    templates = []
    for ref in REFERENCES:
        rows = history(ref["code"], ref["market"], ref["end"], 60)
        if len(rows) < 20:
            raise RuntimeError(f"{ref['name']}模板数据不足 20 根日 K")
        # 若数据接口尚无截图对应日期，明确报错，不能静默换成别的形态。
        if rows[-1]["date"] != datetime.strptime(ref["end"], "%Y%m%d").strftime("%Y-%m-%d"):
            raise RuntimeError(
                f"{ref['name']}模板最后交易日为 {rows[-1]['date']}，"
                f"与截图日期 {ref['end']} 不一致"
            )
        prices, volumes = normalized_path(rows)
        templates.append({**ref, "prices": prices, "volumes": volumes})
    return templates


def latest_completed_date(network_now: datetime | None = None) -> str:
    now = network_now or beijing_now_from_network()
    rows = history("000001", 1, now.strftime("%Y%m%d"), 10)  # 上证指数
    if not rows:
        raise RuntimeError("无法确定最近交易日")
    # 15:10 前不采用当天尚未收盘的日 K；盘后及非交易日采用最近交易日。
    if now.time().strftime("%H:%M") < "15:10" and rows[-1]["date"] == now.strftime("%Y-%m-%d"):
        rows = rows[:-1]
    if not rows:
        raise RuntimeError("无法确定最近已收盘交易日")
    return rows[-1]["date"]


def evaluate(
    stock: dict[str, Any], rows: list[dict[str, Any]], templates: list[dict[str, Any]],
    scan_date: str,
) -> dict[str, Any] | None:
    if str(stock["f12"]) in {ref["code"] for ref in REFERENCES}:
        return None  # 结果只保留样本之外的股票。
    if len(rows) < 45 or rows[-1]["date"] != scan_date:
        return None
    closes = [r["close"] for r in rows]
    volumes = [r["volume"] for r in rows]
    amounts = [r["amount"] for r in rows]
    if min(closes[-25:]) <= 0 or mean(amounts[-5:]) < 30_000_000:
        return None

    close = closes[-1]
    ma5 = mean(closes[-5:])
    ma10 = mean(closes[-10:])
    ma20 = mean(closes[-20:])
    prior_ma5 = mean(closes[-8:-3])
    return_3d = close / closes[-4] - 1
    return_5d = close / closes[-6] - 1
    return_20d = close / closes[-21] - 1
    max_gain_3d = max(r["pct"] for r in rows[-3:])
    prior_volumes = volumes[-13:-3]
    volume_ratio = mean(volumes[-3:]) / mean(prior_volumes) if mean(prior_volumes) > 0 else 0
    last_volume_ratio = volumes[-1] / mean(volumes[-6:-1]) if mean(volumes[-6:-1]) > 0 else 0
    month_high = max(r["high"] for r in rows[-20:])
    high_distance = close / month_high - 1
    prior_window = closes[-20:-3]
    prior_drawdown = min(prior_window) / max(prior_window) - 1
    turnover_values = [r["turnover"] for r in rows[-3:] if r["turnover"] is not None]
    turnover_3d = mean(turnover_values) if turnover_values else None

    # 可解释的硬性条件：先出现回撤，近期放量上攻，并恢复中短期强势。
    conditions = {
        "站上20日线": close > ma20,
        "5日线转升": ma5 > prior_ma5,
        "短均线修复": ma5 >= ma10 * 0.995,
        "近3日涨幅达标": return_3d >= 0.025,
        "近3日有强阳": max_gain_3d >= 3.5,
        "近3日放量": volume_ratio >= 1.15,
        "接近近月高位": high_distance >= -0.07,
        "近月曾有回撤": prior_drawdown <= -0.04,
    }
    if not all(conditions.values()):
        return None

    prices, vols = normalized_path(rows)
    similarities = []
    for ref in templates:
        price_corr = correlation(prices, ref["prices"])
        volume_corr = correlation(vols, ref["volumes"])
        similarities.append(
            {
                "reference": ref["name"],
                "price_corr": price_corr,
                "volume_corr": volume_corr,
                "score": max(0.0, 0.8 * price_corr + 0.2 * volume_corr) * 100,
            }
        )
    best = max(similarities, key=lambda x: x["score"])
    return {
        "代码": stock["f12"],
        "名称": stock["f14"],
        "市场": {0: "深/北", 1: "沪"}.get(int(stock["f13"]), str(stock["f13"])),
        "交易日": scan_date,
        "收盘价": round(close, 3),
        "近3日涨幅%": round(return_3d * 100, 2),
        "近5日涨幅%": round(return_5d * 100, 2),
        "近20日涨幅%": round(return_20d * 100, 2),
        "近3日最大单日涨幅%": round(max_gain_3d, 2),
        "近3日量比_前10日": round(volume_ratio, 2),
        "末日量比_前5日": round(last_volume_ratio, 2),
        "距近月最高%": round(high_distance * 100, 2),
        "近月先前最大回撤%": round(prior_drawdown * 100, 2),
        "近3日平均换手%": round(turnover_3d, 2) if turnover_3d is not None else "",
        "近5日平均成交额_亿元": round(mean(amounts[-5:]) / 100_000_000, 2),
        "形态相似分_0至100": round(best["score"], 1),
        "更相似模板": best["reference"],
        "价格路径相关系数": round(best["price_corr"], 3),
        "成交量路径相关系数": round(best["volume_corr"], 3),
        "MA5": round(ma5, 3),
        "MA10": round(ma10, 3),
        "MA20": round(ma20, 3),
        "另一模板相似分": round(min(s["score"] for s in similarities), 1),
    }


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("无符合全部条件的股票\n", encoding="utf-8-sig")
        return
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def next_excel_path(root: Path, generated_time: datetime) -> Path:
    """按网络北京时间命名；同一分钟重复运行时保留旧文件。"""
    root.mkdir(parents=True, exist_ok=True)
    base = root / f"每日特定曲线_{generated_time.strftime('%Y%m%d_%H%M')}.xlsx"
    if not base.exists():
        return base
    for index in range(2, 1000):
        candidate = root / f"{base.stem}_{index:02d}.xlsx"
        if not candidate.exists():
            return candidate
    raise RuntimeError("同一分钟内输出文件过多，请稍后再运行")


def export_excel(
    rows: list[dict[str, Any]], summary: dict[str, Any], root: Path, generated_time: datetime,
) -> Path:
    """生成独立、带格式和来源说明的xlsx，不依赖Microsoft Office。"""
    try:
        from openpyxl import Workbook, load_workbook
        from openpyxl.formatting.rule import ColorScaleRule, DataBarRule
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("缺少 openpyxl，请在 PyCharm 终端运行：python -m pip install openpyxl") from exc

    path = next_excel_path(root, generated_time)
    workbook = Workbook()
    ws = workbook.active
    ws.title = "扫描结果"
    ws.sheet_view.showGridLines = False
    headers = list(rows[0].keys()) if rows else [
        "代码", "名称", "交易日", "收盘价", "近3日涨幅%", "近20日涨幅%",
        "近3日量比_前10日", "形态相似分_0至100", "更相似模板",
    ]
    last_column = get_column_letter(len(headers))
    title_fill = PatternFill("solid", fgColor="17365D")
    header_fill = PatternFill("solid", fgColor="D9EAF7")
    ws.merge_cells(f"A1:{last_column}1")
    ws["A1"] = "A股回落／筑底后放量转强 · 每日特定曲线扫描"
    ws["A1"].font = Font(name="Microsoft YaHei", size=16, bold=True, color="FFFFFF")
    ws["A1"].fill = title_fill
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 32
    ws.merge_cells(f"A2:{last_column}2")
    ws["A2"] = (
        f"扫描交易日：{summary['scan_date']}    网络北京时间：{generated_time.strftime('%Y-%m-%d %H:%M')}    "
        f"命中：{summary['matched_before_top_limit']} 只    本表：{len(rows)} 只    "
        f"下载覆盖率：{summary['download_coverage_pct']:.2f}%"
    )
    ws.merge_cells(f"A3:{last_column}3")
    ws["A3"] = "相似分仅衡量价格与成交量路径，不代表上涨概率；技术形态研究，不构成投资建议。"
    ws["A3"].font = Font(name="Microsoft YaHei", size=10, color="9C0006")
    for column, header in enumerate(headers, 1):
        cell = ws.cell(row=5, column=column, value=header)
        cell.font = Font(name="Microsoft YaHei", bold=True, color="17365D")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[5].height = 30

    for row_index, item in enumerate(rows, 6):
        for column, header in enumerate(headers, 1):
            value = item.get(header, "")
            cell = ws.cell(row=row_index, column=column, value=value)
            cell.font = Font(name="Microsoft YaHei", size=10)
            if header == "代码":
                cell.number_format = "@"
                cell.alignment = Alignment(horizontal="center")
            elif isinstance(value, (int, float)):
                cell.number_format = "0.000" if header in {"收盘价", "MA5", "MA10", "MA20"} else "0.00"
        if row_index % 2 == 0:
            for column in range(1, len(headers) + 1):
                ws.cell(row=row_index, column=column).fill = PatternFill("solid", fgColor="F6F9FC")
    if not rows:
        ws["A6"] = "本次没有符合全部条件的股票"
        ws["A6"].font = Font(name="Microsoft YaHei", size=11, italic=True)
    else:
        ws.auto_filter.ref = f"A5:{last_column}{len(rows) + 5}"
        if "形态相似分_0至100" in headers:
            letter = get_column_letter(headers.index("形态相似分_0至100") + 1)
            ws.conditional_formatting.add(
                f"{letter}6:{letter}{len(rows) + 5}",
                ColorScaleRule(start_type="min", start_color="FFF2CC", end_type="max", end_color="63BE7B"),
            )
        if "近3日量比_前10日" in headers:
            letter = get_column_letter(headers.index("近3日量比_前10日") + 1)
            ws.conditional_formatting.add(
                f"{letter}6:{letter}{len(rows) + 5}",
                DataBarRule(start_type="num", start_value=0, end_type="max", color="5B9BD5"),
            )
    ws.freeze_panes = "D6"
    for column, header in enumerate(headers, 1):
        values = [str(item.get(header, "")) for item in rows[:100]]
        width = min(28, max([len(str(header)) * 1.8 + 2] + [len(value) * 1.15 + 2 for value in values]))
        ws.column_dimensions[get_column_letter(column)].width = max(10, width)

    info = workbook.create_sheet("运行信息")
    info.sheet_view.showGridLines = False
    info.append(["项目", "内容"])
    for key, value in summary.items():
        if key in {"filters", "failures"}:
            continue
        info.append([key, str(value)])
    info.append(["Excel文件", str(path)])
    info.append(["时间来源", beijing_time_source()])
    info.append(["失败明细", json.dumps(summary.get("failures", []), ensure_ascii=False)])

    filters_ws = workbook.create_sheet("筛选条件")
    filters_ws.append(["条件", "设定值"])
    for key, value in summary.get("filters", {}).items():
        filters_ws.append([key, str(value)])

    sources = workbook.create_sheet("数据来源")
    sources.append(["Source Name", "Source URL"])
    sources.append(["新浪财经A股名单与当日行情", SINA_LIST_URL])
    sources.append(["腾讯公开前复权日线", KLINE_URL])
    for url in NETWORK_TIME_URLS:
        sources.append(["网络北京时间（HTTP Date）", url])

    for sheet in (info, filters_ws, sources):
        sheet.sheet_view.showGridLines = False
        sheet.freeze_panes = "A2"
        sheet.column_dimensions["A"].width = 34
        sheet.column_dimensions["B"].width = 110
        for cell in sheet[1]:
            cell.font = Font(name="Microsoft YaHei", bold=True, color="FFFFFF")
            cell.fill = title_fill
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.font = Font(name="Microsoft YaHei", size=10)
                cell.alignment = Alignment(vertical="top", wrap_text=True)

    workbook.properties.title = "每日特定曲线盯盘"
    workbook.properties.subject = f"扫描交易日 {summary['scan_date']}"
    workbook.properties.creator = "ashare_pattern_scanner.py"
    temporary = path.with_name(path.stem + ".tmp.xlsx")
    workbook.save(temporary)
    temporary.replace(path)
    # 保存后重新打开，确认文件确实可读且三个核心工作表存在。
    checked = load_workbook(path, read_only=True, data_only=False)
    if {"扫描结果", "运行信息", "数据来源"}.difference(checked.sheetnames):
        checked.close()
        raise RuntimeError("Excel保存后的工作表校验失败")
    checked.close()
    return path


def open_local_path(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def show_dashboard(
    rows: list[dict[str, Any]], summary: dict[str, Any], excel_path: Path,
    auto_close_ms: int | None = None,
) -> None:
    """PyCharm本地Tkinter看板；不启动网页服务，不占用额外端口。"""
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title(f"每日特定曲线盯盘 · {summary['scan_date']}")
    root.geometry("1320x780")
    root.minsize(1050, 620)
    root.configure(bg="#F3F6FA")
    root.option_add("*Font", ("Microsoft YaHei UI", 10))

    header = tk.Frame(root, bg="#17365D", padx=20, pady=16)
    header.pack(fill="x")
    tk.Label(header, text="A股特定曲线扫描看板", bg="#17365D", fg="white",
             font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
    generated = str(summary.get("generated_at", "")).replace("T", " ")[:19]
    tk.Label(header, text=f"扫描交易日 {summary['scan_date']} ｜ 网络北京时间 {generated}",
             bg="#17365D", fg="#D9EAF7").pack(anchor="w", pady=(5, 0))

    metrics = tk.Frame(root, bg="#F3F6FA", padx=16, pady=12)
    metrics.pack(fill="x")
    cards = [
        ("股票池", f"{summary['universe_after_st_exclusion']} 只"),
        ("行情覆盖率", f"{summary['download_coverage_pct']:.2f}%"),
        ("符合形态", f"{summary['matched_before_top_limit']} 只"),
        ("看板显示", f"{len(rows)} 只"),
    ]
    for title, value in cards:
        card = tk.Frame(metrics, bg="white", padx=22, pady=10, highlightbackground="#D8E1EC", highlightthickness=1)
        card.pack(side="left", expand=True, fill="x", padx=5)
        tk.Label(card, text=title, bg="white", fg="#607086").pack(anchor="w")
        tk.Label(card, text=value, bg="white", fg="#17365D",
                 font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w")

    toolbar = tk.Frame(root, bg="#F3F6FA", padx=20)
    toolbar.pack(fill="x", pady=(0, 8))
    tk.Label(toolbar, text="搜索代码／名称：", bg="#F3F6FA").pack(side="left")
    search = tk.StringVar()
    entry = ttk.Entry(toolbar, textvariable=search, width=28)
    entry.pack(side="left", padx=(0, 12))

    columns = (
        ("代码", 82), ("名称", 115), ("收盘价", 85), ("近3日涨幅%", 105),
        ("近5日涨幅%", 105), ("近20日涨幅%", 110), ("近3日量比_前10日", 135),
        ("距近月最高%", 110), ("形态相似分_0至100", 140), ("更相似模板", 110),
        ("MA5", 80), ("MA10", 80), ("MA20", 80),
    )
    body = tk.Frame(root, padx=20, bg="#F3F6FA")
    body.pack(fill="both", expand=True)
    tree = ttk.Treeview(body, columns=[x[0] for x in columns], show="headings")
    vertical = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
    horizontal = ttk.Scrollbar(body, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    tree.pack(side="left", fill="both", expand=True)
    vertical.pack(side="right", fill="y")
    horizontal.pack(side="bottom", fill="x")
    tree.tag_configure("even", background="#F3F7FB")
    tree.tag_configure("odd", background="white")

    def populate() -> None:
        keyword = search.get().strip().lower()
        tree.delete(*tree.get_children())
        visible = [item for item in rows if keyword in str(item["代码"]).lower() or keyword in str(item["名称"]).lower()]
        for index, item in enumerate(visible):
            tree.insert("", "end", values=[item.get(name, "") for name, _ in columns],
                        tags=("even" if index % 2 == 0 else "odd",))
        status.configure(text=f"当前显示 {len(visible)}／{len(rows)} 只")

    def sort_column(name: str) -> None:
        reverse = getattr(sort_column, "last", None) == name and not getattr(sort_column, "reverse", False)
        sort_column.last = name
        sort_column.reverse = reverse
        values = []
        for item_id in tree.get_children(""):
            value = tree.set(item_id, name)
            try:
                key: Any = float(value)
            except (TypeError, ValueError):
                key = str(value)
            values.append((key, item_id))
        values.sort(key=lambda pair: pair[0], reverse=reverse)
        for index, (_, item_id) in enumerate(values):
            tree.move(item_id, "", index)

    for name, width in columns:
        tree.heading(name, text=name, command=lambda n=name: sort_column(n))
        tree.column(name, width=width, minwidth=65, anchor="center")
    search.trace_add("write", lambda *_: populate())

    footer = tk.Frame(root, bg="#F3F6FA", padx=20, pady=10)
    footer.pack(fill="x")

    def copy_code() -> None:
        selected = tree.selection()
        if selected:
            code = str(tree.item(selected[0], "values")[0])
            root.clipboard_clear()
            root.clipboard_append(code)
            status.configure(text=f"已复制股票代码：{code}")

    ttk.Button(footer, text="打开 Excel", command=lambda: open_local_path(excel_path)).pack(side="left", padx=(0, 8))
    ttk.Button(footer, text="打开保存文件夹", command=lambda: open_local_path(excel_path.parent)).pack(side="left", padx=8)
    ttk.Button(footer, text="复制所选代码", command=copy_code).pack(side="left", padx=8)
    status = tk.Label(footer, text="", bg="#F3F6FA", fg="#607086")
    status.pack(side="left", padx=16)
    path_label = tk.Label(root, text=f"已保存：{excel_path}", bg="#E8EEF5", fg="#17365D",
                          anchor="w", justify="left", wraplength=1260, padx=12, pady=8)
    path_label.pack(fill="x", side="bottom")
    populate()
    if auto_close_ms is not None:
        root.after(auto_close_ms, root.destroy)
    root.mainloop()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", help="指定扫描交易日 YYYY-MM-DD；默认最近已收盘交易日")
    parser.add_argument("--top", type=int, default=0, help="最多输出多少只；0 表示全部输出（默认 0）")
    parser.add_argument("--workers", type=int, default=8, help="并发请求数，默认 8；不宜过大，否则易被行情接口限流")
    parser.add_argument("--output-dir", default="scan_results", help="CSV与JSON目录，默认 scan_results")
    parser.add_argument("--excel-dir", default=str(DEFAULT_EXCEL_DIR),
                        help=f"独立Excel保存目录，默认 {DEFAULT_EXCEL_DIR}")
    parser.add_argument("--no-gui", action="store_true", help="不弹出看板；适合Kimi Work测试和定时任务")
    parser.add_argument("--codes", help="仅测试指定代码，逗号分隔；仍会执行相同筛选")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    started = time.time()
    started_beijing = beijing_now_from_network()
    scan_date = args.as_of or latest_completed_date(started_beijing)
    datetime.strptime(scan_date, "%Y-%m-%d")
    compact_date = scan_date.replace("-", "")
    print(f"扫描交易日：{scan_date}（前复权日线，剔除 ST/退市标识）", flush=True)

    universe = stock_universe()
    if args.codes:
        wanted = {x.strip() for x in args.codes.split(",") if x.strip()}
        universe = [s for s in universe if str(s["f12"]) in wanted]
    if not universe:
        raise RuntimeError("股票列表为空")
    templates = reference_templates(scan_date)
    print(f"股票池：{len(universe)} 只；正在下载近月日线……", flush=True)

    matches: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    insufficient = 0
    done = 0

    def worker(stock: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]] | None, str | None]:
        try:
            rows = history(str(stock["f12"]), int(stock["f13"]), compact_date, 70)
            return stock, rows, None
        except Exception as exc:  # 单只股票失败不影响全市场扫描，失败数写入摘要。
            return stock, None, str(exc)

    with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 32))) as pool:
        futures = [pool.submit(worker, stock) for stock in universe]
        for future in as_completed(futures):
            stock, rows, error = future.result()
            done += 1
            if error:
                failures.append({"code": str(stock["f12"]), "name": str(stock["f14"]), "error": error})
            elif rows is None or len(rows) < 45:
                insufficient += 1
            else:
                match = evaluate(stock, rows, templates, scan_date)
                if match:
                    matches.append(match)
            if done % 250 == 0 or done == len(universe):
                print(f"进度 {done}/{len(universe)}，当前符合 {len(matches)} 只", flush=True)

    matches.sort(key=lambda row: (row["形态相似分_0至100"], row["近3日量比_前10日"]), reverse=True)
    selected = matches if args.top <= 0 else matches[: max(1, args.top)]
    coverage = (len(universe) - len(failures)) / len(universe) * 100
    # 覆盖率过低（多为被行情接口限流）时，换文件名保存，避免覆盖掉之前完整的结果。
    low_coverage = coverage < 95
    suffix = "_partial" if low_coverage else ""
    output_dir = Path(args.output_dir).resolve()
    csv_path = output_dir / f"pattern_matches_{scan_date}{suffix}.csv"
    write_csv(csv_path, selected)
    generated_beijing = beijing_now_from_network()
    summary = {
        "scan_date": scan_date,
        "generated_at": generated_beijing.isoformat(timespec="seconds"),
        "time_source": beijing_time_source(),
        "data_source": "新浪财经名单与腾讯公开前复权日线（沪深京A股，前复权日线）",
        "universe_after_st_exclusion": len(universe),
        "successful_downloads": len(universe) - len(failures),
        "failed_downloads": len(failures),
        "insufficient_history_or_suspended": insufficient,
        "download_coverage_pct": round(coverage, 2),
        "matched_before_top_limit": len(matches),
        "written_rows": len(selected),
        "elapsed_seconds": round(time.time() - started, 1),
        "failures": failures,
        "filters": {
            "exclude_st_and_delisting": True,
            "min_history_bars": 45,
            "min_average_amount_5d_cny": 30_000_000,
            "close_above_ma20": True,
            "ma5_rising": True,
            "ma5_at_least_0_995_ma10": True,
            "return_3d_min_pct": 2.5,
            "max_daily_gain_within_3d_min_pct": 3.5,
            "volume_3d_vs_prior_10d_min": 1.15,
            "max_distance_from_20d_high_pct": -7.0,
            "prior_drawdown_max_pct": -4.0,
        },
        "similarity": "与两张截图各自20日窗口比较；0.8×价格路径相关系数+0.2×成交量路径相关系数，负分截为0，乘100。不是上涨概率。",
        "csv": str(csv_path),
    }
    excel_dir = Path(args.excel_dir).expanduser().resolve()
    excel_path = export_excel(selected, summary, excel_dir, generated_beijing)
    summary["excel"] = str(excel_path)
    summary_path = output_dir / f"scan_summary_{scan_date}{suffix}.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"完成：{len(matches)} 只符合，已输出前 {len(selected)} 只。", flush=True)
    print(f"下载覆盖率：{coverage:.2f}%；耗时：{summary['elapsed_seconds']} 秒", flush=True)
    print(f"CSV结果：{csv_path}", flush=True)
    print(f"Excel结果：{excel_path}", flush=True)
    print(f"摘要：{summary_path}", flush=True)
    print(f"网络北京时间：{generated_beijing.strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
    if coverage < 95:
        print(f"警告：行情下载覆盖率低于 95%，本次不能视为完整全市场扫描。", file=sys.stderr)
        print(f"本次结果已改存为带 _partial 后缀的文件，未覆盖之前的完整结果；疑似被限流，请隔一段时间再扫。", file=sys.stderr)
    if not args.no_gui:
        try:
            show_dashboard(selected, summary, excel_path)
        except Exception as exc:
            # 无图形环境时不影响已经完成的CSV和Excel交付。
            print(f"看板未能启动，但数据文件已保存：{exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        raise SystemExit(130)
    except Exception as error:
        print(f"运行失败：{error}", file=sys.stderr)
        raise SystemExit(1)
