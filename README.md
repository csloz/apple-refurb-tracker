# Apple Refurb Price Tracker

Weekly tracker for Apple Certified Refurbished prices (HK + mainland China):
- **Laptops** (MacBook Pro / MacBook Air) with RAM > 36 GB (default)
- **Desktops** (Mac mini / Mac Studio) with RAM ≥ 64 GB (`--desktop-min-ram`)
- **iPad Pro OLED 11-inch, 512GB–1TB, WiFi only** (M4 2024+ generation — M5 covered automatically when it appears in refurb; 2TB, 256GB and Cellular excluded by default. Flags: `--ipad-sizes`, `--ipad-min-storage`, `--ipad-max-storage`, `--ipad-cellular`)
- 🎒 **Budget M laptops** — MacBook Air/Pro, M-chip, ≥16GB RAM · ≥512GB SSD, grouped by M-series (M1→M5) with cheapest first in each series (flags `--budget-min-ram`, `--budget-min-storage`)
- 🆕 **M5 retail reference** — when no M5 iPad Pro is in refurb stock, the report lists current M5 sell-new prices (11-inch, 512GB/1TB) as the comparison anchor
- 64 GB+ units highlighted as preferred (⭐)

## What it does
- Scrapes `REFURB_GRID_BOOTSTRAP` JSON from:
  - HK: https://www.apple.com/hk/shop/refurbished/mac + /ipad
  - CN: https://www.apple.com.cn/shop/refurbished/mac + /ipad
- Keeps only MacBook Pro / MacBook Air tiles with `tsMemorySize` >= min-ram;
  desktops ≥64GB; iPad Pro tiles with `dimensionRelYear` ≥ 2024 (OLED/M4+)
- Appends every run's matches to `data/history.jsonl` (one JSON line per item per run)
- Compares against history and reports:
  - 🚨 **BUY NOW** — new all-time low, or ≥5% drop since last check (with product link)
  - 📊 **Changes** — price moves ≥5% up or down since last check
  - 🏆 **Best options** — current inventory, preferred (≥64 GB) first, with all-time low + run count
  - 📱 **iPad Pro OLED** — cheapest first (cross-region sorted via live FX), ·cell = cellular, ·nano = nano-texture glass
  - 🏷️ **Retail comparison** — current new price for the same chip tier; discount/premium % per unit
  - 💡 **Insights** — auto-computed: cross-region retail arbitrage (HK vs CN), best refurb deals vs retail, refurb-vs-newer-gen value anchors (e.g. M4 refurb vs M5 new)
  - 🎒 **Budget M laptops** — cheap-tier check (M-chip Air/Pro ≥16GB · ≥512GB), grouped by M-series headers, cheapest first within each series, retail notes where the chip generation is still sold new

## Usage
```bash
python3 apple_refurb_check.py                # full report to stdout
python3 apple_refurb_check.py --silent       # only print if changes/signals exist
python3 apple_refurb_check.py --json-out snap.json   # machine-readable snapshot
python3 apple_refurb_check.py --min-ram 48   # stricter RAM filter
python3 apple_refurb_check.py --prefer-ram 96 # change the "preferred" threshold
python3 apple_refurb_check.py --regions hk   # single region
python3 apple_refurb_check.py --products mac # Macs only (skip iPad Pro)
python3 apple_refurb_check.py --ipad-sizes 11,13 # both iPad Pro sizes (default 11)
python3 apple_refurb_check.py --ipad-max-storage 2048 # include 2TB iPads (default range 512GB–1TB)
python3 apple_refurb_check.py --ipad-cellular # include Cellular iPads (WiFi-only default)
python3 apple_refurb_check.py --budget-min-ram 24 --budget-min-storage 1024 # budget laptop thresholds
python3 apple_refurb_check.py -h             # all options
```
Exit codes: `0` success, `1` error (stderr).

## Automation
- Cron job `916f4af4f963` "Apple Refurb Price Check (weekly)" — Mondays 09:00,
  `no_agent` mode (script stdout delivered verbatim to WeChat).
- Entry point: a small wrapper script that calls this script with
  `--email-to you@example.com` (see `apple_refurb_weekly.sh.example`).
- **Email**: HTML table report sent via himalaya (any configured SMTP account;
  sender comes from the himalaya account settings). Table includes chip, RAM, storage,
  region, price + ≈HK$ equiv, all-time low, buy-signal status, product link.
  ⭐ rows = 64GB+ preferred; red rows = buy signals.
- No LLM, no API keys — pure stdlib Python 3.

## Data
- `data/history.jsonl` — append-only price history. Safe to delete to reset
  (baselines rebuild on the next run; buy-signals need ≥2 runs).
- `data/retail_prices.json` — cached retail prices per region/family (refreshed
  when older than 7 days; stale cache used on fetch failure).
- Each history line: product (mac/ipad), region, part_number, title, model, ram_gb
  (null for iPad), storage_gb, year, color, price, mrp, currency, url, ts, date.

## Notes
- Prices are per-SKU (colour variants are separate part numbers).
- **CNY prices show an ≈HK$ equivalent** using a live daily rate from
  open.er-api.com (cached in `data/fx.json`; falls back to cache then 1.17 default).
- HKD and CNY are never mixed in price comparisons.
- Storage ≥1TB displays as TB (1TB/2TB/...); 512GB stays in GB.
- CN grid currently returns up to ~200 tiles; HK ~20 per grid. If Apple changes the
  page structure, the `REFURB_GRID_BOOTSTRAP` regex in `fetch_region()` is the
  thing to update.

## Retail price comparison
- Scrapes the new-product buy pages (`/shop/buy-mac/macbook-pro`, `/mac-studio`,
  `/mac-mini`, `/shop/buy-ipad/ipad-pro`) — `PRODUCT_SELECTION_BOOTSTRAP`.
- **Macs**: tier prices ("from" = cheapest base config per chip/size/finish).
  RAM/storage are build-to-order and not in static HTML, so Mac comparisons are
  vs the base config of the same chip tier — labelled "from".
- **iPads**: exact per-SKU retail prices (chip+size+storage+connectivity+finish).
- Chip generations no longer sold new (e.g. M4/M3 refurb while retail is M5/M6)
  get "—" — no fabricated prices.
- Discount % = (1 − refurb/retail) × 100. Green = refurb cheaper, red = premium.