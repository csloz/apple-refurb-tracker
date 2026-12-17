#!/usr/bin/env python3
"""
apple_refurb_check.py — Weekly Apple Certified Refurbished price tracker (HK + mainland China).

Scans apple.com/hk and apple.com.cn refurbished Mac + iPad grids:
  - Macs: laptops (MacBook Pro / MacBook Air) with RAM above a threshold
    (default: >36 GB) and desktops (Mac mini / Mac Studio) with >=64 GB RAM
  - iPads: OLED iPad Pro only (M4 2024+ generation; older LCD Pros excluded)
Appends to a local price history (JSONL), and reports:
  - BUY NOW signals (new all-time low, or >=5% drop since last check)
  - price changes since the previous run
  - current inventory with best-value highlights (>=64 GB RAM preferred)

Data sources: REFURB_GRID_BOOTSTRAP JSON embedded in the refurb store pages.
No API key needed. Pure stdlib (urllib + json).

Usage:
  apple_refurb_check.py                full report to stdout
  apple_refurb_check.py --silent       only print if there are changes/signals
  apple_refurb_check.py --json-out     also write machine-readable snapshot JSON
  apple_refurb_check.py --min-ram 48   only laptops with RAM >= 48 GB
  apple_refurb_check.py --products mac only Macs (skip iPad Pro)
  apple_refurb_check.py --ipad-sizes 11,13  track both iPad Pro sizes (default 11)
  apple_refurb_check.py --ipad-min-storage 256 --ipad-max-storage 1024  iPad storage range (default 512-1024GB; 0 = no limit)
  apple_refurb_check.py --ipad-cellular  include Cellular iPads (WiFi-only by default)
  apple_refurb_check.py --budget-min-ram 16 --budget-min-storage 512  budget M-laptop section thresholds

Exit codes: 0 success, 1 error (message on stderr).
"""

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
DEFAULT_DATA_DIR = os.path.join(SCRIPT_DIR, "data")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

REGIONS = {"hk", "cn"}
PRODUCT_PAGES = {
    "mac": {
        "hk": "https://www.apple.com/hk/shop/refurbished/mac",
        "cn": "https://www.apple.com.cn/shop/refurbished/mac",
    },
    "ipad": {
        "hk": "https://www.apple.com/hk/shop/refurbished/ipad",
        "cn": "https://www.apple.com.cn/shop/refurbished/ipad",
    },
}
LAPTOP_MODELS = {"macbookpro", "macbookair"}
DESKTOP_MODELS = {"macmini", "macstudio"}
MODEL_NAMES = {
    "macbookpro": "MacBook Pro", "macbookair": "MacBook Air",
    "macmini": "Mac mini", "macstudio": "Mac Studio",
}
IPAD_PRO_MODELS = {
    "ipadpro_11": "iPad Pro 11-inch", "ipadpro_13": "iPad Pro 13-inch",
    "ipadpro_12_9": "iPad Pro 12.9-inch",
}
IPAD_OLED_MIN_YEAR = 2024  # OLED tandem = M4 (2024) and later; older LCD Pro excluded
BASE_URLS = {"hk": "https://www.apple.com", "cn": "https://www.apple.com.cn"}
CURRENCY_SYMBOL = {"HKD": "HK$", "CNY": "¥"}


def parse_size(val):
    """'48gb' -> 48, '1tb' -> 1024, '1point5tb' -> 1536, '512gb' -> 512."""
    if not val or not isinstance(val, str):
        return None
    v = val.strip().lower()
    m = re.match(r"^(\d+(?:point\d+)?)\s*(gb|tb)$", v)
    if not m:
        return None
    num = float(m.group(1).replace("point", "."))
    unit = 1 if m.group(2) == "gb" else 1024
    return int(num * unit)


def extract_chip(title):
    """Pull the chip name out of a product title: 'M4 Pro', 'M5 Max', 'M3 Ultra'."""
    m = re.search(r"\bM\d(?:\s?(?:Pro|Max|Ultra))?\b", title or "")
    return m.group(0) if m else "?"


def fetch_region(region, product, timeout):
    url = PRODUCT_PAGES[product][region]
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    m = (re.search(r"window\.REFURB_GRID_BOOTSTRAP\s*=\s*(\{.*?\});\s*\n", html, re.S)
         or re.search(r"window\.REFURB_GRID_BOOTSTRAP\s*=\s*(\{.*\})", html))
    if not m:
        raise ValueError(f"{region}: REFURB_GRID_BOOTSTRAP not found in page")
    return json.loads(m.group(1))


def extract_items(region, grid, desktop_min_ram=64):
    items = []
    for tile in grid.get("tiles", []):
        dims = (tile.get("filters") or {}).get("dimensions") or {}
        model = dims.get("refurbClearModel", "")
        if model not in MODEL_NAMES:
            continue
        ram = parse_size(dims.get("tsMemorySize"))
        if ram is None:
            continue
        # desktops only count at high RAM (default >=64GB); laptops use min_ram filter later
        if model in DESKTOP_MODELS and ram < desktop_min_ram:
            continue
        price = (tile.get("price") or {}).get("currentPrice") or {}
        raw = price.get("raw_amount")
        try:
            price_val = float(raw)
        except (TypeError, ValueError):
            continue
        mrp_raw = ((tile.get("price") or {}).get("fullMrpPrice") or {}).get("raw_amount")
        mrp = float(mrp_raw) if mrp_raw else None
        url_path = tile.get("productDetailsUrl", "")
        items.append({
            "product": "mac",
            "region": region,
            "part_number": tile.get("partNumber", ""),
            "title": (tile.get("title") or "").strip(),
            "model": MODEL_NAMES[model],
            "chip": extract_chip(tile.get("title", "")),
            "ram_gb": ram,
            "storage_gb": parse_size(dims.get("dimensionCapacity")),
            "year": dims.get("dimensionRelYear"),
            "color": dims.get("dimensionColor"),
            "price": price_val,
            "mrp": mrp,
            "currency": (tile.get("price") or {}).get("priceCurrency", ""),
            "url": BASE_URLS[region] + url_path.split("?")[0] if url_path else "",
        })
    return items


def extract_ipad_items(region, grid, ipad_sizes=None, ipad_min_storage=512, ipad_max_storage=1024,
                       include_cellular=False):
    """OLED iPad Pro only: refurbClearModel is an iPad Pro AND release year >= 2024
    (M4 tandem-OLED generation and later; M5+ covered automatically). Older LCD
    iPad Pro (M2 2022 etc.) excluded.
    ipad_sizes: optional set of screen sizes to keep, e.g. {'11'} (default: all).
    ipad_min_storage / ipad_max_storage: inclusive storage range in GB
    (default 512..1024 = 512GB and 1TB only; 0/0 = no limit).
    include_cellular: WiFi-only by default; set True to include Cellular variants.
    iPads have no RAM dimension."""
    items = []
    for tile in grid.get("tiles", []):
        dims = (tile.get("filters") or {}).get("dimensions") or {}
        model = dims.get("refurbClearModel", "")
        if model not in IPAD_PRO_MODELS:
            continue
        if ipad_sizes:
            # 'ipadpro_11' -> '11', 'ipadpro_12_9' -> '12.9'
            size = model.replace("ipadpro_", "").replace("_", ".")
            if size not in ipad_sizes:
                continue
        year = dims.get("dimensionRelYear") or ""
        try:
            if int(year) < IPAD_OLED_MIN_YEAR:
                continue
        except ValueError:
            continue
        storage_gb = parse_size(dims.get("dimensionCapacity"))
        if storage_gb is None:
            continue
        if ipad_min_storage and storage_gb < ipad_min_storage:
            continue
        if ipad_max_storage and storage_gb > ipad_max_storage:
            continue
        price = (tile.get("price") or {}).get("currentPrice") or {}
        try:
            price_val = float(price.get("raw_amount"))
        except (TypeError, ValueError):
            continue
        mrp_raw = ((tile.get("price") or {}).get("fullMrpPrice") or {}).get("raw_amount")
        title = (tile.get("title") or "").strip()
        if not include_cellular and ("ellular" in title or "蜂窝" in title):
            continue
        name = IPAD_PRO_MODELS[model]
        if "ellular" in title or "蜂窝" in title:
            name += " ·cell"
        if "Nano" in title or "纳米" in title:
            name += " ·nano"
        url_path = tile.get("productDetailsUrl", "")
        items.append({
            "product": "ipad",
            "region": region,
            "part_number": tile.get("partNumber", ""),
            "title": title,
            "model": name,
            "chip": extract_chip(title),
            "ram_gb": None,
            "storage_gb": parse_size(dims.get("dimensionCapacity")),
            "year": year,
            "color": dims.get("dimensionColor"),
            "price": price_val,
            "mrp": float(mrp_raw) if mrp_raw else None,
            "currency": (tile.get("price") or {}).get("priceCurrency", ""),
            "url": BASE_URLS[region] + url_path.split("?")[0] if url_path else "",
        })
    return items


def load_history(data_dir):
    path = os.path.join(data_dir, "history.jsonl")
    entries = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return entries


def analyze(history, current, min_ram, prefer_ram, run_date):
    """history: list of past entries; current: list of today's items.
    Returns per-item analysis dicts sorted for reporting."""
    # group history by (region, part_number)
    hist_by_key = {}
    for e in history:
        hist_by_key.setdefault((e["region"], e["part_number"]), []).append(e)

    results = []
    for item in current:
        key = (item["region"], item["part_number"])
        past = hist_by_key.get(key, [])
        past_prices = [p["price"] for p in past]
        prev_price = past_prices[-1] if past_prices else None
        all_low = min(past_prices) if past_prices else None
        all_high = max(past_prices) if past_prices else None
        avg = sum(past_prices) / len(past_prices) if past_prices else None

        signals = []
        if prev_price is not None and item["price"] < prev_price * 0.95:
            signals.append(f"DROP {100 * (prev_price - item['price']) / prev_price:.0f}% since last check")
        if past_prices and item["price"] < min(past_prices):
            signals.append("NEW ALL-TIME LOW")
        if prev_price is not None and item["price"] > prev_price * 1.05:
            signals.append(f"RISE +{100 * (item['price'] - prev_price) / prev_price:.0f}%")

        # count distinct run-days (a same-day re-run is not a new run)
        past_dates = {p.get("date") for p in past}
        runs_seen = len(past_dates) + (0 if run_date in past_dates else 1)

        results.append({
            **item,
            "prev_price": prev_price,
            "all_time_low": all_low,
            "all_time_high": all_high,
            "avg_price": round(avg, 0) if avg else None,
            "runs_seen": runs_seen,
            "first_seen": past[0]["date"] if past else None,
            "signals": signals,
            "preferred": (item.get("ram_gb") or 0) >= prefer_ram,
        })
    results.sort(key=lambda r: (-int(r["preferred"]), -(r.get("ram_gb") or 0), r["price"]))
    return results


def fetch_fx(timeout, data_dir):
    """CNY->HKD rate from open.er-api.com (free, no key, daily updates).
    Cached in data/fx.json; falls back to cache, then to 1.17 default."""
    cache_path = os.path.join(data_dir, "fx.json")
    try:
        req = urllib.request.Request("https://open.er-api.com/v6/latest/CNY",
                                     headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        rate = float(data["rates"]["HKD"])
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump({"date": datetime.now().strftime("%Y-%m-%d"), "cny_hkd": rate}, f)
        return rate, None
    except Exception as exc:  # noqa: BLE001
        if os.path.exists(cache_path):
            try:
                with open(cache_path, encoding="utf-8") as f:
                    cached = json.load(f)
                return float(cached["cny_hkd"]), f"FX live fetch failed ({exc}); using cached rate from {cached.get('date')}"
            except (json.JSONDecodeError, KeyError, ValueError):
                pass
        return 1.17, f"FX live fetch failed ({exc}); using default rate 1.17"


def fmt_money(amount, currency, cny_hkd=None):
    if amount is None:
        return "?"
    sym = CURRENCY_SYMBOL.get(currency, currency + " ")
    base = f"{sym}{amount:,.0f}"
    if currency == "CNY" and cny_hkd:
        base += f" (\u2248HK${amount * cny_hkd:,.0f})"
    return base


def fmt_storage(gb):
    """Show >=1024GB clean multiples as TB (1024 -> 1TB, 2048 -> 2TB)."""
    if gb is None:
        return "?"
    if gb >= 1024 and gb % 1024 == 0:
        return f"{gb // 1024}TB"
    return f"{gb}GB"


def build_report(results, regions_seen, min_ram, prefer_ram, run_date, is_silent, cny_hkd=None,
                 ipad_min_storage=512, ipad_max_storage=1024, m5_ref=None, insights=None,
                 budget_results=None, budget_label=""):
    lines = []
    buys = [r for r in results if any(s.startswith(("DROP", "NEW")) for s in r["signals"])]
    changes = [r for r in results if r["signals"] and r not in buys]

    if is_silent and not buys and not changes:
        return None  # nothing new — suppress output

    def money(amount, currency):
        return fmt_money(amount, currency, cny_hkd)

    def spec(r):
        """Compact spec string: 'MacBook Pro M4 Max 48GB/1TB' or 'iPad Pro 13-inch M4 1TB'."""
        ram = f"{r['ram_gb']}GB/" if r.get("ram_gb") else ""
        return f"{r['model']} {r['chip']} {ram}{fmt_storage(r['storage_gb'])}"

    def retail_note(r):
        """' · retail from HK$36,999 (−12%)' — current new price for same chip tier."""
        rp = r.get("retail_price")
        if not rp:
            return ""
        d = r.get("discount_pct") or 0
        label = "retail" if r.get("retail_kind") == "same config" else "retail from"
        delta = f"−{d}%" if d >= 0 else f"+{-d}%"
        return f" · {label} {fmt_money(rp, r['currency'], cny_hkd)} ({delta})"

    lines.append(f"**🍎 Apple Refurb — {run_date}**")
    rate_note = f" · CNY→HKD @ {cny_hkd:.4f}" if cny_hkd else ""
    lines.append(f"(laptops >{min_ram}GB + mini/Studio ≥64GB + iPad Pro OLED · HK + mainland China · "
                 f"{len(results)} matches{rate_note})")
    lines.append("")

    if buys:
        lines.append("🚨 **BUY NOW:**")
        for r in buys:
            tag = "⭐" if r["preferred"] else "·"
            lines.append(f"{tag} {spec(r)} "
                         f"[{r['region'].upper()}] {money(r['price'], r['currency'])}"
                         f"{retail_note(r)} "
                         f"({' , '.join(r['signals'])})")
            if r["url"]:
                lines.append(f"   {r['url']}")
        lines.append("")

    if changes:
        lines.append("📊 **Changes since last check:**")
        for r in changes:
            lines.append(f"· {spec(r)} [{r['region'].upper()}] "
                         f"{money(r['price'], r['currency'])} — {', '.join(r['signals'])}")
        lines.append("")

    # best value: price per GB of RAM among preferred (64GB+) first
    pref = [r for r in results if r["preferred"]]
    show = pref if pref else results
    if show:
        lines.append(f"🏆 **Best options ({'>=%dGB' % prefer_ram if pref else 'all'}):**")
        for r in show[:8]:
            hist = ""
            if r["all_time_low"] is not None:
                # low stays in original currency — the ≈HK$ equiv is already on the main price
                hist = f" (low {fmt_money(r['all_time_low'], r['currency'])}, {r['runs_seen']} run{'s' if r['runs_seen'] != 1 else ''})"
            lines.append(f"· {spec(r)} "
                         f"[{r['region'].upper()}] {money(r['price'], r['currency'])}{hist}{retail_note(r)}")
        lines.append("")

    def hkd_val(r):
        return r["price"] * (cny_hkd or 1.17) if r["currency"] == "CNY" else r["price"]

    # iPad Pro OLED section (cheapest first, normalized to HKD for cross-region sort)
    ipads = [r for r in results if r.get("product") == "ipad"]
    if ipads:
        sizes = sorted({m.group(1) for r in ipads
                        for m in [re.search(r"(\d+)-inch", r["model"])] if m})
        size_note = f" {'/'.join(sizes)}-inch" if sizes else ""
        if ipad_min_storage and ipad_max_storage:
            stor_note = f" {ipad_min_storage}GB–{fmt_storage(ipad_max_storage)}"
        elif ipad_min_storage:
            stor_note = f" ≥{ipad_min_storage}GB"
        else:
            stor_note = ""
        lines.append(f"📱 **iPad Pro OLED{size_note}{stor_note} ({len(ipads)} in stock):**")
        for r in sorted(ipads, key=hkd_val)[:6]:
            hist = ""
            if r["all_time_low"] is not None:
                hist = f" (low {fmt_money(r['all_time_low'], r['currency'])}, {r['runs_seen']} run{'s' if r['runs_seen'] != 1 else ''})"
            lines.append(f"· {spec(r)} [{r['region'].upper()}] {money(r['price'], r['currency'])}{hist}{retail_note(r)}")
        if len(ipads) > 6:
            lines.append(f"  (+{len(ipads) - 6} more — full table in the email report)")
        lines.append("")

    # M5 iPad retail reference — when no M5 iPads in refurb stock yet
    if m5_ref:
        def m5_hkd(x):
            return x["price"] * (cny_hkd or 1.17) if x["region"] == "cn" else x["price"]
        m5_sorted = sorted(m5_ref, key=m5_hkd)  # low → high (HKD-normalized)
        base = [x for x in m5_sorted if x["conn"] == "wifi" and x["finish"] == "glossy"]
        lines.append(f"🆕 **M5 iPad Pro — current retail ({len(m5_ref)} SKUs; none in refurb yet):**")
        for x in base:
            cap_label = "1TB" if x["cap"] == "1tb" else "512GB"
            cur = "HKD" if x["region"] == "hk" else "CNY"
            lines.append(f"· 11-inch {cap_label} WiFi [{x['region'].upper()}] "
                         f"{fmt_money(x['price'], cur, cny_hkd)}")
        if len(m5_ref) > len(base):
            lines.append(f"  (+{len(m5_ref) - len(base)} nano-texture variants — full list in the email report)")
        lines.append("")

    # Budget M-laptop section — grouped by M series (M1→M5), cheapest first
    # within each series; dedupe identical spec+price rows (colour variants)
    if budget_results:
        lines.append(f"🎒 **Budget M laptops ({budget_label} — {len(budget_results)} in stock, by chip series):**")
        groups = {}
        for r in budget_results:
            m = re.match(r"(M\d+)", (r.get("chip") or "").upper())
            groups.setdefault(m.group(1) if m else "Other", []).append(r)

        def series_key(s):
            m = re.match(r"M(\d+)", s)
            return (0, int(m.group(1))) if m else (1, 0)

        seen_b = set()
        for s in sorted(groups, key=series_key):
            group = sorted(groups[s], key=hkd_val)
            lines.append(f"**{s}** ({len(group)}):")
            shown_g = 0
            for r in group:
                key = (r["model"], r["chip"], r.get("ram_gb"), r.get("storage_gb"), r["region"], r["price"])
                if key in seen_b:
                    continue
                seen_b.add(key)
                hist = ""
                if r["all_time_low"] is not None:
                    hist = f" (low {fmt_money(r['all_time_low'], r['currency'])}, {r['runs_seen']} run{'s' if r['runs_seen'] != 1 else ''})"
                lines.append(f"· {spec(r)} [{r['region'].upper()}] {money(r['price'], r['currency'])}{hist}{retail_note(r)}")
                shown_g += 1
                if shown_g >= 3:
                    break
            if len(group) > shown_g:
                lines.append(f"  (+{len(group) - shown_g} more {s} — full table in the email report)")
        lines.append("")

    # Insights (auto-computed analysis)
    if insights:
        lines.append("💡 **Insights:**")
        for ins in insights:
            lines.append(ins)
        lines.append("")

    if not buys and not changes:
        lines.append("No price changes since last check.")
    return "\n".join(lines)


def build_html_report(results, run_date, cny_hkd, min_ram, prefer_ram, ipad_min_storage=512,
                      ipad_max_storage=1024, m5_ref=None, insights=None,
                      budget_results=None, budget_label=""):
    """Render results as an HTML table for email."""
    def esc(s):
        return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    buys = [r for r in results if any(s.startswith(("DROP", "NEW")) for s in r["signals"])]

    def row_html(r):
        is_buy = any(s.startswith(("DROP", "NEW")) for s in r["signals"])
        bg = "#ffebee" if is_buy else ("#fff8e1" if r["preferred"] else "#ffffff")
        star = "⭐" if r["preferred"] else ""
        status = "🚨 " + " · ".join(r["signals"]) if r["signals"] else "—"
        price_cell = esc(fmt_money(r["price"], r["currency"], cny_hkd))
        rp = r.get("retail_price")
        if rp:
            d = r.get("discount_pct") or 0
            color = "#2e7d32" if d >= 0 else "#c62828"
            delta = f"−{d}%" if d >= 0 else f"+{-d}%"
            kind = "same cfg" if r.get("retail_kind") == "same config" else "from"
            retail_cell = (f'{esc(fmt_money(rp, r["currency"], cny_hkd))}'
                           f'<br><span style="font-size:11px;color:{color}">{delta} ({kind})</span>')
        else:
            retail_cell = '<span style="color:#999">—</span>'
        low_cell = esc(fmt_money(r["all_time_low"], r["currency"])) if r["all_time_low"] is not None else "—"
        link = f'<a href="{esc(r["url"])}">link</a>' if r["url"] else ""
        return (
            f'<tr style="background:{bg}">'
            f'<td>{star}</td>'
            f'<td>{esc(r["model"])}</td>'
            f'<td>{esc(r["chip"])}</td>'
            f'<td>{str(r["ram_gb"]) + "GB" if r.get("ram_gb") else "—"}</td>'
            f'<td>{esc(fmt_storage(r["storage_gb"]))}</td>'
            f'<td>{r["region"].upper()}</td>'
            f'<td style="white-space:nowrap">{price_cell}</td>'
            f'<td style="white-space:nowrap">{retail_cell}</td>'
            f'<td style="white-space:nowrap">{low_cell}</td>'
            f'<td>{status}</td>'
            f'<td>{link}</td>'
            f'</tr>'
        )

    table_head = ('<tr style="background:#f5f5f5;text-align:left">'
                  '<th></th><th>Model</th><th>Chip</th><th>RAM</th><th>Storage</th><th>Region</th>'
                  '<th>Price</th><th>Retail (new)</th><th>All-time low</th><th>Status</th><th></th>'
                  '</tr>')
    def hkd_b(r):
        return r["price"] * (cny_hkd or 1.17) if r["currency"] == "CNY" else r["price"]

    # Macs in analyze order; iPad Pro rows sorted low → high (HKD-normalized,
    # so mixed CNY/HKD currencies order correctly)
    mac_results = [r for r in results if r.get("product") != "ipad"]
    ipad_results = sorted((r for r in results if r.get("product") == "ipad"), key=hkd_b)
    rows = [row_html(r) for r in mac_results + ipad_results]

    budget_section = ""
    if budget_results:
        groups = {}
        for r in budget_results:
            m = re.match(r"(M\d+)", (r.get("chip") or "").upper())
            groups.setdefault(m.group(1) if m else "Other", []).append(r)

        def series_key(s):
            m2 = re.match(r"M(\d+)", s)
            return (0, int(m2.group(1))) if m2 else (1, 0)

        seen_bh = set()
        body_rows = []
        for s in sorted(groups, key=series_key):
            group_rows = []
            for r in sorted(groups[s], key=hkd_b):  # cheapest first within series
                key = (r["model"], r["chip"], r.get("ram_gb"), r.get("storage_gb"), r["region"], r["price"])
                if key in seen_bh:
                    continue
                seen_bh.add(key)
                group_rows.append(row_html(r))
            if not group_rows:
                continue
            body_rows.append(
                f'<tr style="background:#e3f2fd"><td colspan="11" '
                f'style="font-weight:bold;padding:8px 6px">{s} &middot; {len(group_rows)} units</td></tr>')
            body_rows.extend(group_rows)
        budget_section = (
            f'<h3 style="margin:24px 0 4px">&#127890; Budget M laptops '
            f'({esc(budget_label)} — grouped by chip series, cheapest first within series)</h3>'
            '<table border="0" cellpadding="6" cellspacing="0" '
            'style="border-collapse:collapse;font-size:13px">'
            + table_head
            + ''.join(body_rows)
            + '</table>')
    rate_note = f"CNY&rarr;HKD @ {cny_hkd:.4f}" if cny_hkd else ""
    buy_note = f' &middot; <b style="color:#c62828">{len(buys)} BUY signal(s)</b>' if buys else ""
    if ipad_min_storage and ipad_max_storage:
        ipad_stor_note = f"{ipad_min_storage}GB&ndash;{fmt_storage(ipad_max_storage)}"
    elif ipad_min_storage:
        ipad_stor_note = f"&ge;{ipad_min_storage}GB"
    else:
        ipad_stor_note = "all storages"
    m5_section = ""
    if m5_ref:
        def m5_hkd_h(x):
            return x["price"] * (cny_hkd or 1.17) if x["region"] == "cn" else x["price"]
        m5_rows = []
        for x in sorted(m5_ref, key=m5_hkd_h):  # low → high (HKD-normalized)
            cap_label = "1TB" if x["cap"] == "1tb" else "512GB"
            conn_label = "WiFi" if x["conn"] == "wifi" else "WiFi + Cellular"
            fin_label = "Standard" if x["finish"] == "glossy" else "Nano-texture"
            cur = "HKD" if x["region"] == "hk" else "CNY"
            m5_rows.append(
                f'<tr><td>{x["region"].upper()}</td>'
                f'<td>iPad Pro 11-inch {cap_label} &middot; {conn_label} &middot; {fin_label}</td>'
                f'<td style="white-space:nowrap">{esc(fmt_money(x["price"], cur, cny_hkd))}</td></tr>')
        m5_section = (
            '<h3 style="margin:24px 0 4px">&#127380; M5 iPad Pro &mdash; current retail prices</h3>'
            '<p style="color:#555;font-size:12px;margin-top:0">No M5 iPads in refurb stock yet &mdash; '
            'these are the sell-new prices (11-inch, 512GB/1TB) to compare against when refurb M5s appear.</p>'
            '<table border="0" cellpadding="6" cellspacing="0" style="border-collapse:collapse;font-size:13px">'
            '<tr style="background:#f5f5f5;text-align:left"><th>Region</th><th>Config</th><th>Retail</th></tr>'
            + ''.join(m5_rows) + '</table>')
    insight_section = ""
    if insights:
        items_html = "".join(f'<li style="margin-bottom:5px">{esc(i)}</li>' for i in insights)
        insight_section = ('<h3 style="margin:24px 0 4px">&#128161; Insights</h3>'
                           f'<ul style="font-size:13px;padding-left:18px;margin-top:4px">'
                           f'{items_html}</ul>')
    html = f"""\
<html><body style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif">
<h2 style="margin-bottom:4px">&#127822; Apple Refurb Weekly &mdash; {esc(run_date)}</h2>
<p style="color:#555;margin-top:0">Laptops &gt;{min_ram}GB + Mac mini/Studio &ge;64GB + iPad Pro OLED (M4+ &middot; {ipad_stor_note}) &middot; HK + mainland China
&middot; {len(results)} matches{buy_note} &middot; {rate_note}<br>
<span style="font-size:12px">⭐ = {prefer_ram}GB+ preferred &middot; red rows = buy signals &middot; prices per SKU (colour variants separate)<br>
Retail (new) = current sell-new price for the same chip tier (&ldquo;from&rdquo; = base config price; iPad = exact SKU config); green/red % = refurb discount/premium; — = chip generation no longer sold new</span></p>
<table border="0" cellpadding="6" cellspacing="0" style="border-collapse:collapse;font-size:13px">
{table_head}
{''.join(rows)}
</table>
{budget_section}
{m5_section}
{insight_section}
<p style="color:#888;font-size:12px">Generated by apple_refurb_check.py &middot; history: ~/apple-refurb/data/history.jsonl</p>
</body></html>"""
    return html


RETAIL_PAGES = {
    "macbookpro": {
        "hk": "https://www.apple.com/hk/shop/buy-mac/macbook-pro",
        "cn": "https://www.apple.com.cn/shop/buy-mac/macbook-pro",
    },
    "macbookair": {
        "hk": "https://www.apple.com/hk/shop/buy-mac/macbook-air",
        "cn": "https://www.apple.com.cn/shop/buy-mac/macbook-air",
    },
    "macstudio": {
        "hk": "https://www.apple.com/hk/shop/buy-mac/mac-studio",
        "cn": "https://www.apple.com.cn/shop/buy-mac/mac-studio",
    },
    "macmini": {
        "hk": "https://www.apple.com/hk/shop/buy-mac/mac-mini",
        "cn": "https://www.apple.com.cn/shop/buy-mac/mac-mini",
    },
    "ipadpro": {
        "hk": "https://www.apple.com/hk/shop/buy-ipad/ipad-pro",
        "cn": "https://www.apple.com.cn/shop/buy-ipad/ipad-pro",
    },
}
FAMILY_TO_RETAIL = {
    "macbookpro": "macbookpro", "macstudio": "macstudio", "macmini": "macmini",
    "ipadpro_11": "ipadpro", "ipadpro_13": "ipadpro", "ipadpro_12_9": "ipadpro",
}
RETAIL_CACHE_TTL_DAYS = 7


def norm_chip(chip):
    """'M5 Max' -> 'm5max', 'M4' -> 'm4'."""
    return re.sub(r"\s+", "", (chip or "").lower()) or None


def _retail_boot(html):
    idx = html.find("productSelectionData:")
    if idx < 0:
        raise ValueError("productSelectionData not found")
    start = html.find("{", idx)
    data, _ = json.JSONDecoder().raw_decode(html[start:])
    return data


def parse_retail_family(html, retail_family):
    """Extract retail prices from a buy-page bootstrap.
    Returns {'tier': {'chip|size|finish': price}, 'sku': {'chip|size|cap|conn|finish': price}}.
    Macs: tier prices are 'from' (base config) per chip/size/finish — RAM/storage are CTO.
    iPads: exact per-SKU prices (each retail product is a fixed config)."""
    data = _retail_boot(html)
    tier, sku = {}, {}
    products = data.get("products") or []

    if retail_family == "macbookair":
        # Air buy page: products keyed by size-color-cpu/gpu — the bootstrap has NO
        # chip dimension. Chip generation comes from product slugs on the page
        # ('...-m5-chip-...'); used only when exactly one generation is sold.
        chips = {m.group(1).lower() for m in re.finditer(r"-(m\d+)-chip-", html)}
        tier_chip = chips.pop() if len(chips) == 1 else ""
        prices = ((data.get("mainDisplayValues") or {}).get("prices")) or {}
        for p in products:
            entry = prices.get(p.get("priceKey")) or {}
            raw = (entry.get("currentPrice") or {}).get("raw_amount")
            try:
                price = float(raw)
            except (TypeError, ValueError):
                continue
            size = (p.get("dimensions") or {}).get("chassis-dimensionScreensize") or ""
            if not size:
                continue
            key = f"{tier_chip}|{size}|"
            if key not in tier or price < tier[key]:
                tier[key] = price
        return {"tier": tier, "sku": {}}

    if retail_family in ("macbookpro", "macstudio", "macmini"):
        prices = ((data.get("mainDisplayValues") or {}).get("prices")) or {}
        for p in products:
            pk = p.get("priceKey")
            entry = prices.get(pk) or {}
            raw = (entry.get("currentPrice") or {}).get("raw_amount")
            try:
                price = float(raw)
            except (TypeError, ValueError):
                continue
            dims = p.get("dimensions") or {}
            chip = norm_chip(dims.get("processor-dimensionChip"))
            if not chip:
                continue
            size = dims.get("chassis-dimensionScreensize") or ""
            finish = dims.get("display-dimensionFinish") or ""
            key = f"{chip}|{size}|{finish}"
            if key not in tier or price < tier[key]:
                tier[key] = price
    else:  # ipadpro — exact SKU prices
        price_map = ((data.get("displayValues") or {}).get("prices")) or {}
        for p in products:
            part = (p.get("partNumber") or "").lower().replace("/", "_").replace("-", "_")
            entry = price_map.get(part) or {}
            raw = (entry.get("currentPrice") or {}).get("raw_amount")
            if raw is None:
                raw = entry.get("amountAfterTradeIn") or entry.get("amountBeforeTradeIn")
            try:
                price = float(raw)
            except (TypeError, ValueError):
                continue
            fam = p.get("familyType") or ""  # e.g. ipadpro11_m5_2025
            m = re.match(r"ipadpro(\d+)_([a-z0-9]+)_(\d{4})", fam)
            if not m:
                continue
            size, chip = f"{m.group(1)}inch", norm_chip(m.group(2))
            cap = p.get("dimensionCapacity") or ""
            conn = p.get("dimensionConnection") or ""
            finish = p.get("dimensionFinish") or ""
            sku[f"{chip}|{size}|{cap}|{conn}|{finish}"] = price
    return {"tier": tier, "sku": sku}


def fetch_retail_region(region, timeout):
    """Fetch all retail families for a region; partial failures are tolerated."""
    out = {}
    errors = []
    for family, urls in RETAIL_PAGES.items():
        try:
            req = urllib.request.Request(urls[region], headers={"User-Agent": UA, "Accept-Language": "en"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                html = resp.read().decode("utf-8", errors="replace")
            out[family] = parse_retail_family(html, family)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{family}: {str(exc)[:80]}")
    return out, errors


def build_insights(results, retail_regions, m5_ref, cny_hkd):
    """Deterministic analytical insights for the report:
    1. cross-region retail arbitrage (identical config, HK vs CN, ≥5% gap)
    2. best refurb discounts vs current retail
    3. refurb-vs-newer-generation value anchor (e.g. M4 refurb vs M5 new)"""
    insights = []
    fx = cny_hkd or 1.17

    def hkd(price, currency):
        return price * fx if currency == "CNY" else price

    def money(price, currency):
        return fmt_money(price, currency, cny_hkd)

    fam_titles = {"macbookpro": "MacBook Pro", "macstudio": "Mac Studio", "macmini": "Mac mini"}

    # --- 1. cross-region retail arbitrage ---
    cfg = {}
    for region in ("hk", "cn"):
        cur = "HKD" if region == "hk" else "CNY"
        rdata = retail_regions.get(region) or {}
        for key, price in ((rdata.get("ipadpro") or {}).get("sku") or {}).items():
            parts = key.split("|")
            # only configs the tracker cares about: 11-inch, WiFi, 512GB/1TB
            if (len(parts) == 5 and parts[1] == "11inch" and parts[3] == "wifi"
                    and parts[2] in ("512gb", "1tb")):
                cfg.setdefault(key, []).append((region, hkd(price, cur), cur, price))
        for fam_key, title in fam_titles.items():
            for key, price in ((rdata.get(fam_key) or {}).get("tier") or {}).items():
                if key.split("|")[0]:
                    cfg.setdefault(f"{fam_key}|{key}", []).append((region, hkd(price, cur), cur, price))
    arb = []
    for key, entries in cfg.items():
        if len({e[0] for e in entries}) < 2:
            continue
        lo = min(entries, key=lambda e: e[1])
        hi = max(entries, key=lambda e: e[1])
        save = round((1 - lo[1] / hi[1]) * 100)
        if save < 5:
            continue
        if key.split("|")[0] in fam_titles:
            fam_key, tkey = key.split("|", 1)
            parts = tkey.split("|")
            chip = (norm_chip(parts[0]) or parts[0]).upper()
            size = parts[1].replace("inch", '"') if len(parts) > 1 and parts[1] else ""
            label = f"{fam_titles[fam_key]} {chip} {size} (base config)".strip()
        else:
            chip, size, cap, conn, fin = key.split("|")
            chip = (norm_chip(chip) or chip).upper()
            label = f"iPad Pro {size.replace('inch', chr(34))} {chip} {cap.upper()}"
            if fin == "matte":
                label += " nano"
        arb.append((save, label, lo, hi))
    arb.sort(key=lambda x: -x[0])
    for save, label, lo, hi in arb[:3]:
        insights.append(f"🌏 Retail arbitrage — {label}: {lo[0].upper()} {money(lo[3], lo[2])} "
                        f"is {save}% cheaper than {hi[0].upper()} ({money(hi[3], hi[2])})")

    # --- 2. best refurb discounts vs current retail (dedupe identical-price variants) ---
    deals = sorted((r for r in results
                    if r.get("discount_pct") is not None and r["discount_pct"] > 0),
                   key=lambda r: -r["discount_pct"])
    shown = 0
    seen_deals = set()
    for r in deals:
        key = (r.get("chip"), r.get("ram_gb"), r.get("storage_gb"), r["region"],
               r["price"], r.get("discount_pct"))
        if key in seen_deals:
            continue
        seen_deals.add(key)
        ram = f"{r['ram_gb']}GB/" if r.get("ram_gb") else ""
        label = f"{r['model']} {r['chip']} {ram}{fmt_storage(r['storage_gb'])}"
        insights.append(f"💰 Best refurb deal — {label} [{r['region'].upper()}] "
                        f"{money(r['price'], r['currency'])}, {r['discount_pct']}% below new retail "
                        f"({money(r['retail_price'], r['currency'])})")
        shown += 1
        if shown >= 3:
            break

    # --- 3. refurb vs newer-generation retail anchor (M4 refurb vs M5 new) ---
    if m5_ref:
        ipads = [r for r in results if r.get("product") == "ipad"]
        for cap, cap_l in (("512gb", "512GB"), ("1tb", "1TB")):
            cap_gb = int(cap.replace("gb", "").replace("tb", "")) * (1024 if "tb" in cap else 1)
            refurb = [r for r in ipads if r.get("storage_gb") == cap_gb]
            m5s = [x for x in m5_ref
                   if x["cap"] == cap and x["conn"] == "wifi" and x["finish"] == "glossy"]
            if not refurb or not m5s:
                continue
            rmin = min(refurb, key=lambda r: hkd(r["price"], r["currency"]))
            m5min = min(m5s, key=lambda x: hkd(x["price"], "HKD" if x["region"] == "hk" else "CNY"))
            m5_cur = "HKD" if m5min["region"] == "hk" else "CNY"
            r_h = hkd(rmin["price"], rmin["currency"])
            m5_h = hkd(m5min["price"], m5_cur)
            if m5_h <= r_h:
                insights.append(f"🆕 Buy new, not refurb — M5 {cap_l} WiFi new in {m5min['region'].upper()} "
                                f"({money(m5min['price'], m5_cur)}) is cheaper than the M4 refurb "
                                f"({money(rmin['price'], rmin['currency'])})")
            else:
                pct = round((1 - r_h / m5_h) * 100)
                insights.append(f"📱 Refurb value — M4 {cap_l} refurb ({money(rmin['price'], rmin['currency'])}) "
                                f"saves {pct}% vs new M5 {cap_l} in {m5min['region'].upper()} "
                                f"({money(m5min['price'], m5_cur)})")
    return insights


def load_retail_cache(data_dir, regions, timeout):
    """Cached retail prices (TTL 7 days). Returns {region: {family: {'tier':..,'sku':..}}}."""
    cache_path = os.path.join(data_dir, "retail_prices.json")
    cache = None
    if os.path.exists(cache_path):
        try:
            with open(cache_path, encoding="utf-8") as f:
                cache = json.load(f)
        except (json.JSONDecodeError, OSError):
            cache = None
    fresh = False
    if cache and cache.get("date"):
        try:
            age = (datetime.now() - datetime.strptime(cache["date"], "%Y-%m-%d")).days
            fresh = age < RETAIL_CACHE_TTL_DAYS
        except ValueError:
            fresh = False
    if fresh and cache.get("regions"):
        return cache["regions"], None
    regions_out = {}
    errs = []
    for region in regions:
        try:
            fams, errors = fetch_retail_region(region, timeout)
            if fams:
                regions_out[region] = fams
            errs.extend(f"{region}/{e}" for e in errors)
        except Exception as exc:  # noqa: BLE001
            errs.append(f"{region}: {str(exc)[:80]}")
    if regions_out:
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({"date": datetime.now().strftime("%Y-%m-%d"), "regions": regions_out}, f)
        except OSError:
            pass
        return regions_out, (errs or None)
    if cache and cache.get("regions"):
        return cache["regions"], f"retail fetch failed ({'; '.join(errs)[:120]}); using stale cache from {cache.get('date')}"
    return {}, f"retail fetch failed ({'; '.join(errs)[:120]}); no cache"


def retail_match(item, retail_regions):
    """Look up the current retail price for a refurb item.
    Returns (price|None, kind) where kind is 'same config' (iPad SKU) or 'from' (Mac chip tier)."""
    fam_key = None
    title = item.get("title") or ""
    # family for macs comes from MODEL_NAMES reverse-map; simpler: use refurbClearModel stored on item? not stored.
    # derive from model name:
    model = item.get("model") or ""
    if item.get("product") == "ipad":
        fam_key = "ipadpro"
    elif model.startswith("MacBook Pro"):
        fam_key = "macbookpro"
    elif model.startswith("MacBook Air"):
        fam_key = "macbookair"
    elif model.startswith("Mac Studio"):
        fam_key = "macstudio"
    elif model.startswith("Mac mini"):
        fam_key = "macmini"
    if not fam_key:
        return None, None
    region_data = (retail_regions or {}).get(item.get("region")) or {}
    fam = region_data.get(fam_key)
    if not fam:
        return None, None
    chip = norm_chip(item.get("chip"))
    if not chip:
        return None, None

    if fam_key == "ipadpro":
        size = ""
        # iPad size from model name ('iPad Pro 11-inch')
        m = re.match(r"iPad Pro (\d+)-inch", model)
        if m:
            size = f"{m.group(1)}inch"
        cap = f"{item['storage_gb']}gb" if item.get("storage_gb") else ""
        conn = "wificell" if "·cell" in model else "wifi"
        # retail iPad finish vocabulary: glossy / matte (matte = nano-texture)
        finishes = ["matte", "nanotexture"] if "·nano" in model else ["glossy", "standard"]
        sku = fam.get("sku") or {}
        # exact, then relax finish, then relax connection
        for fin in finishes:
            for key in (f"{chip}|{size}|{cap}|{conn}|{fin}",
                        f"{chip}|{size}|{cap}|{conn}|",
                        f"{chip}|{size}|{cap}|"):
                if key in sku:
                    return sku[key], "same config"
        # prefix match on chip|size|cap — prefer the item's own connectivity
        # (never surface a Cellular retail price for a WiFi unit if a WiFi SKU exists)
        prefix = f"{chip}|{size}|{cap}|"
        for k, v in sku.items():
            if k.startswith(prefix) and k.split("|")[3] == conn:
                return v, "same config"
        for k, v in sku.items():
            if k.startswith(prefix):
                return v, "same config"
        return None, None

    # Macs: tier price by chip (+ size + finish when known)
    tier = fam.get("tier") or {}
    size = ""
    if fam_key in ("macbookpro", "macbookair"):
        m = (re.search(r"(\d+)[-‑\s]inch", title) or re.search(r"(\d+)\s*英寸", title)
             or re.search(r"(\d+)-inch", model))
        if m:
            size = f"{m.group(1)}inch"
    finish = "nano_texture" if ("Nano" in title or "纳米" in title) else "standard"
    for key in (f"{chip}|{size}|{finish}", f"{chip}|{size}|", f"{chip}|"):
        matches = [v for k, v in tier.items()
                   if k == key or (key.endswith("|") and k.startswith(key))]
        if matches:
            return min(matches), "from"  # cheapest = true "from" price
    return None, None


def send_email(to_addr, subject, html_body, from_addr=None, timeout=60):
    """Send an HTML email via himalaya. Sender: from_addr, else $REFURB_MAIL_FROM."""
    import subprocess
    from email.message import EmailMessage
    msg = EmailMessage()
    src = from_addr or os.environ.get("REFURB_MAIL_FROM")
    if src:
        msg["From"] = src
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content("HTML email required — please view in an HTML-capable client.")
    msg.add_alternative(html_body, subtype="html")
    try:
        proc = subprocess.run(["himalaya", "message", "send"],
                              input=msg.as_string().encode("utf-8"),
                              capture_output=True, timeout=timeout)
        if proc.returncode == 0:
            return True, None
        err = proc.stderr.decode(errors="replace").strip()[:200]
        return False, err
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:200]


def main():
    ap = argparse.ArgumentParser(description="Track Apple refurbished laptop prices (HK + CN).")
    ap.add_argument("--silent", action="store_true",
                    help="only print when there are price changes or buy signals")
    ap.add_argument("--json-out", metavar="PATH",
                    help="write machine-readable snapshot+analysis JSON to PATH")
    ap.add_argument("--min-ram", type=int, default=37, metavar="GB",
                    help="minimum RAM in GB (default 37 = more than 36GB)")
    ap.add_argument("--prefer-ram", type=int, default=64, metavar="GB",
                    help="RAM threshold for 'preferred' highlighting (default 64)")
    ap.add_argument("--desktop-min-ram", type=int, default=64, metavar="GB",
                    help="minimum RAM for desktops (Mac mini/Studio) to be tracked (default 64)")
    ap.add_argument("--email-to", metavar="EMAIL",
                    help="also send an HTML table report to this address via himalaya")
    ap.add_argument("--regions", default="hk,cn",
                    help="comma-separated regions: hk,cn (default both)")
    ap.add_argument("--products", default="mac,ipad",
                    help="comma-separated product lines: mac,ipad (default both; "
                         "ipad = OLED iPad Pro M4+ only)")
    ap.add_argument("--ipad-sizes", default="11", metavar="SIZES",
                    help="comma-separated iPad Pro screen sizes to track (default 11; "
                         "e.g. 11,13 for both)")
    ap.add_argument("--ipad-min-storage", type=int, default=512, metavar="GB",
                    help="minimum iPad Pro storage in GB, inclusive (default 512)")
    ap.add_argument("--ipad-max-storage", type=int, default=1024, metavar="GB",
                    help="maximum iPad Pro storage in GB, inclusive (default 1024 = 1TB; "
                         "0 = no limit)")
    ap.add_argument("--ipad-cellular", action="store_true",
                    help="include Cellular iPad Pro variants (WiFi-only by default)")
    ap.add_argument("--budget-min-ram", type=int, default=16, metavar="GB",
                    help="minimum RAM for the budget M-laptop section (default 16)")
    ap.add_argument("--budget-min-storage", type=int, default=512, metavar="GB",
                    help="minimum storage for the budget M-laptop section (default 512)")
    ap.add_argument("--data-dir", default=DEFAULT_DATA_DIR,
                    help=f"history directory (default {DEFAULT_DATA_DIR})")
    ap.add_argument("--timeout", type=int, default=20, help="fetch timeout seconds")
    args = ap.parse_args()

    regions = [r.strip().lower() for r in args.regions.split(",") if r.strip() in REGIONS]
    if not regions:
        print("error: no valid regions (use hk,cn)", file=sys.stderr)
        return 1
    products = [p.strip().lower() for p in args.products.split(",") if p.strip() in PRODUCT_PAGES]
    if not products:
        print("error: no valid products (use mac,ipad)", file=sys.stderr)
        return 1
    ipad_sizes = {s.strip() for s in args.ipad_sizes.split(",") if s.strip()} or None

    os.makedirs(args.data_dir, exist_ok=True)
    run_date = datetime.now().strftime("%Y-%m-%d")
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    history = load_history(args.data_dir)
    current = []
    errors = []
    for region in regions:
        for product in products:
            try:
                grid = fetch_region(region, product, args.timeout)
                if product == "ipad":
                    items = extract_ipad_items(region, grid, ipad_sizes,
                                               args.ipad_min_storage, args.ipad_max_storage,
                                               args.ipad_cellular)
                else:
                    items = extract_items(region, grid, args.desktop_min_ram)
                current.extend(items)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{region}/{product}: {exc}")

    if not current and errors:
        print("error: all regions failed — " + "; ".join(errors), file=sys.stderr)
        return 1

    # budget M-laptops: MacBook Air/Pro, M-chip, >= budget_min_ram RAM, >= budget_min_storage.
    # Captured BEFORE the main RAM threshold filter — this is the cheap-tier check.
    budget_current = [i for i in current
                      if i.get("product") == "mac"
                      and i.get("model") in ("MacBook Pro", "MacBook Air")
                      and (i.get("chip") or "").upper().startswith("M")
                      and (i.get("ram_gb") or 0) >= args.budget_min_ram
                      and (i.get("storage_gb") or 0) >= args.budget_min_storage]

    # filter by RAM threshold (iPads have no RAM — they pass through)
    current = [i for i in current
               if i.get("product") == "ipad" or (i.get("ram_gb") or 0) >= args.min_ram]
    results = analyze(history, current, args.min_ram, args.prefer_ram, run_date)
    budget_results = analyze(history, budget_current, args.min_ram, args.prefer_ram, run_date)

    # attach current retail prices (cached, TTL 7d) for discount comparison
    retail_regions, retail_warn = load_retail_cache(args.data_dir, regions, args.timeout)
    if retail_warn:
        print(f"(note: {retail_warn})", file=sys.stderr)
    for r in results + budget_results:
        rp, kind = retail_match(r, retail_regions)
        r["retail_price"] = rp
        r["retail_kind"] = kind
        r["discount_pct"] = round((1 - r["price"] / rp) * 100) if rp else None

    # M5 iPad retail reference: if no M5 iPad in refurb stock, surface current M5
    # sell-new prices (11-inch, 512GB/1TB) so the report still has an iPad anchor
    m5_ref = None
    if "ipad" in products and retail_regions:
        m5_in_refurb = any(r.get("product") == "ipad" and norm_chip(r.get("chip")) == "m5"
                           for r in results)
        if not m5_in_refurb:
            m5_ref = []
            for region in ("hk", "cn"):
                fam = ((retail_regions.get(region) or {}).get("ipadpro") or {})
                for key, price in (fam.get("sku") or {}).items():
                    parts = key.split("|")
                    if (len(parts) == 5 and parts[0] == "m5" and parts[1] == "11inch"
                            and parts[2] in ("512gb", "1tb") and parts[3] == "wifi"):
                        m5_ref.append({"region": region, "cap": parts[2], "conn": parts[3],
                                       "finish": parts[4], "price": price})
            m5_ref.sort(key=lambda x: (x["cap"], x["region"], x["conn"], x["finish"]))
            if not m5_ref:
                m5_ref = None

    # append today's snapshot to history (one line per item) — skip if
    # today's date is already recorded (protects against re-runs polluting history).
    # Budget-only items (below the main RAM threshold) get history too.
    already_today = any(e.get("date") == run_date for e in history)
    hist_items = list(current)
    seen_keys = {(i["region"], i["part_number"]) for i in hist_items}
    for i in budget_current:
        key = (i["region"], i["part_number"])
        if key not in seen_keys:
            hist_items.append(i)
            seen_keys.add(key)
    hist_path = os.path.join(args.data_dir, "history.jsonl")
    if not already_today:
        with open(hist_path, "a", encoding="utf-8") as f:
            for item in hist_items:
                f.write(json.dumps({**item, "ts": now_iso, "date": run_date}, ensure_ascii=False) + "\n")

    if args.json_out:
        snapshot = {
            "run_date": run_date, "ts": now_iso, "min_ram": args.min_ram,
            "prefer_ram": args.prefer_ram, "errors": errors,
            "items": results,
        }
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=2)

    cny_hkd, fx_warn = fetch_fx(args.timeout, args.data_dir)
    if fx_warn:
        print(f"(note: {fx_warn})", file=sys.stderr)

    insights = build_insights(results, retail_regions, m5_ref, cny_hkd)
    budget_label = f"≥{args.budget_min_ram}GB · ≥{fmt_storage(args.budget_min_storage)}"

    report = build_report(results, regions, args.min_ram, args.prefer_ram, run_date, args.silent,
                          cny_hkd, args.ipad_min_storage, args.ipad_max_storage, m5_ref, insights,
                          budget_results, budget_label)
    if report:
        print(report)

    if args.email_to:
        html = build_html_report(results, run_date, cny_hkd, args.min_ram, args.prefer_ram,
                                 args.ipad_min_storage, args.ipad_max_storage, m5_ref, insights,
                                 budget_results, budget_label)
        subject = f"Apple Refurb Weekly — {run_date} ({len(results)} matches)"
        ok, err = send_email(args.email_to, subject, html)
        if ok:
            print(f"📧 table report emailed to {args.email_to}")
        else:
            print(f"(note: email to {args.email_to} failed: {err})", file=sys.stderr)

    if errors:
        print(f"(note: {len(errors)} region fetch failed: {'; '.join(errors)})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())