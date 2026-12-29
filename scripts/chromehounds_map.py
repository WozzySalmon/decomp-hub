#!/usr/bin/env python3
"""Generate a self-contained offline HTML function progress heatmap for Chromehounds (Xbox 360).

Reads build/534507D4/report.json and config/534507D4/splits.txt and writes an
interactive HTML page showing every in-scope function and unit (excluding XDK)
in binary address order.
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HUB_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = Path(os.environ.get("CH_REPO", "/root/projects/chromehounds-decomp"))
DEFAULT_REPORT = DEFAULT_REPO / "build/534507D4/report.json"
DEFAULT_SPLITS = DEFAULT_REPO / "config/534507D4/splits.txt"
DEFAULT_OUT = HUB_ROOT / "site/chromehounds/map/index.html"

AUTO_ADDR_RE = re.compile(r"auto_\d+_([0-9A-Fa-f]{8})_")


def parse_splits(path: Path):
    """Return (unit_order, unit_vaddr, unit_ext) keyed by unit name without extension."""
    order = {}
    vaddr = {}
    ext_map = {}
    if not path.is_file():
        return order, vaddr, ext_map
    current = None
    idx = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip() and not line[0].isspace() and line.strip().endswith(":"):
            raw = line.strip()[:-1]
            ext = ""
            for cand in (".cpp", ".c", ".s"):
                if raw.endswith(cand):
                    ext = cand
                    raw = raw[: -len(cand)]
                    break
            current = raw
            if current not in order:
                order[current] = idx
                ext_map[current] = ext
                idx += 1
        elif current is not None and current not in vaddr:
            m = re.match(
                r"\s+\.(?:text|embsec\d+|init)\s+start:0x([0-9A-Fa-f]+)\s+end:0x([0-9A-Fa-f]+)",
                line,
            )
            if m:
                vaddr[current] = int(m.group(1), 16)
    return order, vaddr, ext_map


def strip_module_prefix(unit_name: str) -> str:
    if "/" in unit_name:
        first, rest = unit_name.split("/", 1)
        if first == "default":
            return rest
    return unit_name


def is_in_scope(short_name: str, categories: list) -> bool:
    """Exclude Microsoft XDK (sdk) units; keep game, lib (Lua/zlib), and unsplit auto_* code."""
    if "sdk" in set(categories):
        return False
    if short_name.startswith("xdk/"):
        return False
    return True


def is_handwritten_unit(short_name: str, categories: list) -> bool:
    if "lib" in set(categories):
        return True
    if short_name.startswith("ch/") and not short_name.startswith(("ch/auto/", "ch/classes/", "ch/messages/")):
        return True
    return False


def build_payload(report: dict, splits_path: Path) -> dict:
    order, vaddr_map, ext_map = parse_splits(splits_path)

    units_raw = []
    out_of_scope_fns = 0
    for u in report.get("units", []):
        fns = u.get("functions") or []
        if not fns:
            continue
        short = strip_module_prefix(u["name"])
        meta = u.get("metadata") or {}
        cats = meta.get("progress_categories") or []
        if not is_in_scope(short, cats):
            out_of_scope_fns += len(fns)
            continue

        measures = u.get("measures") or {}
        complete = bool(meta.get("complete", False))
        source_path = meta.get("source_path") or ""
        has_src = bool(source_path)
        base_addr = vaddr_map.get(short, 0)
        if not base_addr:
            m = AUTO_ADDR_RE.search(short)
            if m:
                base_addr = int(m.group(1), 16)
        display_unit = source_path.removeprefix("src/") if source_path else (short + ext_map.get(short, ""))
        handwritten = is_handwritten_unit(short, cats)

        fn_rows = []
        matched_fns = 0
        partial_fns = 0
        for f in fns:
            fmeta = f.get("metadata") or {}
            display = fmeta.get("demangled_name") or f["name"]
            size = int(f.get("size") or 0)
            pct = float(f.get("fuzzy_match_percent") or 0.0)
            off = int(f.get("address") or 0)
            addr = base_addr + off if base_addr else off
            if pct >= 100.0:
                matched_fns += 1
            elif pct > 0.0:
                partial_fns += 1
            fn_rows.append([display, size, int(round(pct * 10)), addr])

        total_code = int(measures.get("total_code") or sum(r[1] for r in fn_rows))
        matched_code = int(measures.get("matched_code") or 0)

        units_raw.append({
            "sort_key": (base_addr if base_addr else 10**12, order.get(short, 10**9), short),
            "name": display_unit,
            "base_addr": base_addr,
            "complete": complete,
            "has_src": has_src,
            "handwritten": handwritten,
            "matched_fns": matched_fns,
            "partial_fns": partial_fns,
            "total_fns": len(fn_rows),
            "matched_code": matched_code,
            "total_code": total_code,
            "fns": fn_rows,
        })

    units_raw.sort(key=lambda x: x["sort_key"])

    units_compact = []
    fns_compact = []
    featured_indices = []
    started_units = 0
    for uidx, u in enumerate(units_raw):
        fn_start = len(fns_compact)
        for name, size, pct10, addr in u["fns"]:
            fns_compact.append([uidx, name, size, pct10, addr])
        flags = (1 if u["complete"] else 0) | (2 if u["has_src"] else 0) | (4 if u["handwritten"] else 0)
        units_compact.append([
            u["name"],
            u["base_addr"],
            flags,
            u["matched_fns"],
            u["partial_fns"],
            u["total_fns"],
            u["matched_code"],
            u["total_code"],
            fn_start,
        ])
        if u["has_src"] or u["matched_fns"] > 0 or u["partial_fns"] > 0:
            started_units += 1
            if u["handwritten"]:
                featured_indices.append(uidx)

    total_fns = len(fns_compact)
    matched_fns = sum(u["matched_fns"] for u in units_raw)
    partial_fns = sum(u["partial_fns"] for u in units_raw)
    complete_units = sum(1 for u in units_raw if u["complete"] or (u["total_fns"] > 0 and u["matched_fns"] == u["total_fns"]))
    linked_fns = sum(u["matched_fns"] for u in units_raw if u["complete"] or (u["total_fns"] > 0 and u["matched_fns"] == u["total_fns"]))
    total_code = sum(u["total_code"] for u in units_raw)
    matched_code = sum(u["matched_code"] for u in units_raw)

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "summary": {
            "units": len(units_raw),
            "started_units": started_units,
            "featured_units": len(featured_indices),
            "complete_units": complete_units,
            "total_fns": total_fns,
            "matched_fns": matched_fns,
            "partial_fns": partial_fns,
            "linked_fns": linked_fns,
            "total_code": total_code,
            "matched_code": matched_code,
            "out_of_scope_fns": out_of_scope_fns,
        },
        "started": featured_indices,
        "units": units_compact,
        "fns": fns_compact,
    }


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chromehounds (Xbox 360, 534507D4) — Function Progress Map</title>
<style>
  :root {
    --bg: #0d1117;
    --surface: #161b22;
    --surface-2: #0b0f14;
    --fg: #e6edf3;
    --muted: #8b949e;
    --border: #2a313a;
    --sq-empty: #21262d;
    --sq-partial: #d29922;
    --sq-match-1: #164e31;
    --sq-match-2: #1f7a46;
    --sq-match-3: #2ea043;
    --sq-match: #2ea043;
    --sq-linked: #3fb950;
    --sq-linked-ring: #aff5b4;
    --accent: #58a6ff;
    --radius: 8px;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }
  @media (prefers-color-scheme: light) {
    :root:not([data-theme="dark"]) {
      --bg: #f6f8fa;
      --surface: #ffffff;
      --surface-2: #f0f3f6;
      --fg: #1f2328;
      --muted: #656d76;
      --border: #d0d7de;
      --sq-empty: #ebedf0;
      --sq-partial: #bf8700;
      --sq-match-1: #9be9a8;
      --sq-match-2: #40c463;
      --sq-match-3: #30a14e;
      --sq-match: #2da44e;
      --sq-linked: #1a7f37;
      --sq-linked-ring: #0a3622;
      --accent: #0969da;
    }
  }
  :root[data-theme="light"] {
    --bg: #f6f8fa;
    --surface: #ffffff;
    --surface-2: #f0f3f6;
    --fg: #1f2328;
    --muted: #656d76;
    --border: #d0d7de;
    --sq-empty: #ebedf0;
    --sq-partial: #bf8700;
    --sq-match-1: #9be9a8;
    --sq-match-2: #40c463;
    --sq-match-3: #30a14e;
    --sq-match: #2da44e;
    --sq-linked: #1a7f37;
    --sq-linked-ring: #0a3622;
    --accent: #0969da;
  }

  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: var(--bg);
    color: var(--fg);
    font-family: var(--sans);
    font-size: 13px;
    line-height: 1.45;
    padding: 20px 16px 40px;
  }
  .page {
    max-width: 1400px;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    flex-wrap: wrap;
    gap: 12px;
  }
  h1 { font-size: 18px; font-weight: 650; letter-spacing: -0.01em; }
  .subtitle { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .header-right { display: flex; align-items: center; gap: 8px; }
  button.ctrl {
    background: var(--surface);
    color: var(--fg);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
    font-family: var(--sans);
    cursor: pointer;
  }
  button.ctrl:hover { border-color: var(--muted); }
  button.ctrl.active {
    border-color: var(--accent);
    color: var(--accent);
  }

  .stats {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px;
  }
  .stat {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 12px 14px;
  }
  .stat-label { font-size: 11px; color: var(--muted); }
  .stat-val { font-size: 20px; font-weight: 650; font-family: var(--mono); margin-top: 2px; }
  .stat-sub { font-size: 11px; color: var(--muted); font-family: var(--mono); margin-top: 2px; }

  .panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px;
  }
  .panel-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 10px;
  }
  .panel-title { font-size: 14px; font-weight: 600; }
  .panel-sub { font-size: 11.5px; color: var(--muted); }

  .legend {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    font-size: 11px;
    color: var(--muted);
  }
  .leg-item { display: inline-flex; align-items: center; gap: 4px; }
  .sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }

  .toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
  }
  .search {
    background: var(--surface-2);
    color: var(--fg);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
    font-family: var(--mono);
    min-width: 240px;
    flex: 1 1 240px;
    max-width: 380px;
    outline: none;
  }
  .search:focus { border-color: var(--accent); }
  .pill-group { display: flex; gap: 4px; flex-wrap: wrap; }
  .search-count { font-size: 11.5px; color: var(--muted); font-family: var(--mono); }

  .canvas-box {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 10px;
    max-height: 62vh;
    overflow: auto;
  }
  canvas#fnCanvas { display: block; cursor: crosshair; }

  .inspector {
    margin-top: 10px;
    padding: 8px 12px;
    border-radius: 6px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    font-family: var(--mono);
    font-size: 12px;
    min-height: 35px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
  }
  .inspector-muted { color: var(--muted); }
  .inspector-right { display: flex; gap: 12px; color: var(--muted); }
  .inspector-right strong { color: var(--fg); }

  .unit-blocks { display: flex; flex-direction: column; gap: 14px; max-height: 55vh; overflow-y: auto; padding-right: 6px; }
  .unit-row-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px;
    margin-bottom: 6px;
    font-family: var(--mono);
    font-size: 12px;
  }
  .unit-link {
    background: none; border: none; color: var(--fg);
    font: inherit; font-weight: 600; cursor: pointer; padding: 0;
  }
  .unit-link:hover { color: var(--accent); text-decoration: underline; }
  .badge {
    font-size: 10.5px; padding: 1px 7px; border-radius: 999px;
    font-family: var(--sans); font-weight: 600;
  }
  .badge-linked {
    background: rgba(63, 185, 80, 0.16); color: var(--sq-linked);
    border: 1px solid rgba(63, 185, 80, 0.45);
  }
  .badge-wip {
    background: rgba(88, 166, 255, 0.14); color: var(--accent);
    border: 1px solid rgba(88, 166, 255, 0.35);
  }
  .fn-grid { display: flex; flex-wrap: wrap; gap: 3px; }
  .fn-sq {
    width: 12px; height: 12px; border-radius: 2.5px;
    background: var(--sq-empty); cursor: pointer;
  }
  .fn-sq:hover { outline: 1.5px solid var(--fg); transform: scale(1.25); }
  .fn-sq.matched { background: var(--sq-match); }
  .fn-sq.linked { background: var(--sq-linked); box-shadow: inset 0 0 0 1.5px var(--sq-linked-ring); }
  .fn-sq.partial { background: var(--sq-partial); }

  .unit-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(10px, 1fr));
    gap: 2.5px;
    max-height: 48vh;
    overflow-y: auto;
    padding: 2px;
  }
  .u-cell { aspect-ratio: 1; border-radius: 2px; background: var(--sq-empty); cursor: pointer; }
  .u-cell:hover { outline: 1.5px solid var(--fg); transform: scale(1.3); z-index: 2; }
  .u-cell.selected { outline: 2px solid var(--accent); z-index: 3; }
  .u-cell.lvl-1 { background: var(--sq-match-1); }
  .u-cell.lvl-2 { background: var(--sq-match-2); }
  .u-cell.lvl-3 { background: var(--sq-match-3); }
  .u-cell.lvl-4 { background: var(--sq-linked); box-shadow: inset 0 0 0 1.5px var(--sq-linked-ring); }

  .drill-head {
    display: flex; justify-content: space-between; align-items: center;
    flex-wrap: wrap; gap: 8px; margin-bottom: 10px;
  }
  .fn-table-wrap {
    margin-top: 10px; max-height: 260px; overflow-y: auto;
    border: 1px solid var(--border); border-radius: 6px;
  }
  table.fn-table { width: 100%; border-collapse: collapse; font-family: var(--mono); font-size: 11.5px; }
  table.fn-table th, table.fn-table td { text-align: left; padding: 5px 8px; border-bottom: 1px solid var(--border); }
  table.fn-table th { background: var(--surface-2); color: var(--muted); position: sticky; top: 0; font-weight: 600; }
  table.fn-table td.num, table.fn-table th.num { text-align: right; }
  .dot { width: 8px; height: 8px; border-radius: 2px; display: inline-block; margin-right: 6px; vertical-align: middle; }

  footer {
    font-size: 11.5px; color: var(--muted);
    display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
  }
  @media (max-width: 680px) { .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  :root.embedded, :root.embedded body { background: transparent; padding: 0; }
  :root.embedded header { display: none; }
</style>
<script>if (window.self !== window.top) document.documentElement.classList.add("embedded");</script>
</head>
<body>
<div class="page">
  <header>
    <div>
      <h1>Chromehounds (Xbox 360, 534507D4) — Function Progress Map</h1>
      <div class="subtitle" id="subtitle"></div>
    </div>
    <div class="header-right">
      <button class="ctrl" id="themeBtn" type="button">Toggle Light/Dark</button>
    </div>
  </header>

  <div class="stats" id="stats"></div>

  <div class="panel">
    <div class="panel-head">
      <div>
        <div class="panel-title">All In-Scope Functions (<span id="totalFnCount"></span> Squares)</div>
        <div class="panel-sub">Every square is 1 function in binary address order (click any square to inspect its unit below)</div>
      </div>
      <div class="legend">
        <span class="leg-item"><span class="sw" style="background:var(--sq-empty)"></span>0%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-partial)"></span>Partial</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-match)"></span>100% Match</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-linked);box-shadow:inset 0 0 0 1.5px var(--sq-linked-ring)"></span>Complete Unit</span>
      </div>
    </div>
    <div class="toolbar">
      <input class="search" id="searchInput" type="search" placeholder="Filter by function, class, unit, or address (e.g. MainScene, Decal, 8210)...">
      <div class="pill-group" id="filterPills">
        <button class="ctrl active" data-filter="all" type="button">All</button>
        <button class="ctrl" data-filter="active" type="button">Matched &amp; Partial</button>
        <button class="ctrl" data-filter="unmatched" type="button">Unmatched</button>
        <button class="ctrl" data-filter="handwritten" type="button">Hand-written (ch/ + lib/)</button>
      </div>
      <div class="pill-group" id="sizePills" title="Square size">
        <button class="ctrl" data-size="5" type="button">S</button>
        <button class="ctrl active" data-size="7" type="button">M</button>
        <button class="ctrl" data-size="10" type="button">L</button>
        <button class="ctrl" data-size="13" type="button">XL</button>
      </div>
      <span class="search-count" id="matchCount"></span>
    </div>
    <div class="canvas-box">
      <canvas id="fnCanvas"></canvas>
    </div>
    <div class="inspector" id="canvasInspector">
      <span class="inspector-muted">Hover over any square to inspect function name, address, size, and match %. Click to zoom into its unit.</span>
    </div>
  </div>

  <div class="panel" id="drillPanel" style="display:none">
    <div class="drill-head">
      <div>
        <div class="panel-title" id="drillTitle"></div>
        <div class="panel-sub" id="drillSub"></div>
      </div>
      <button class="ctrl" id="drillClose" type="button">Close</button>
    </div>
    <div class="fn-grid" id="drillGrid"></div>
    <div class="inspector" id="drillInspector">
      <span class="inspector-muted">Hover a square to inspect</span>
    </div>
    <div class="fn-table-wrap">
      <table class="fn-table">
        <thead>
          <tr><th>Function</th><th>Address</th><th class="num">Size</th><th class="num">Match</th></tr>
        </thead>
        <tbody id="drillTable"></tbody>
      </table>
    </div>
  </div>

  <div class="panel">
    <div class="panel-head">
      <div>
        <div class="panel-title">Hand-Written &amp; Library Units (<span id="featuredUnitCount"></span> Units)</div>
        <div class="panel-sub">ch/ and lib/ (Lua + zlib) files — auto-decomp, classgen, message maps, and unsplit units are in the canvas &amp; full grid</div>
      </div>
    </div>
    <div class="unit-blocks" id="startedBlocks"></div>
    <div class="inspector" id="startedInspector">
      <span class="inspector-muted">Hover or click any function square to inspect</span>
    </div>
  </div>

  <div class="panel">
    <div class="panel-head">
      <div>
        <div class="panel-title">All In-Scope Translation Units (<span id="totalUnitCount"></span> Units)</div>
        <div class="panel-sub">Each square = 1 unit in binary address order · click to drill down</div>
      </div>
      <div class="legend">
        <span class="leg-item"><span class="sw" style="background:var(--sq-empty)"></span>0%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-match-1)"></span>1–29%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-match-2)"></span>30–79%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-match-3)"></span>80–99%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-linked);box-shadow:inset 0 0 0 1.5px var(--sq-linked-ring)"></span>100% Complete</span>
      </div>
    </div>
    <div class="unit-grid" id="unitGrid"></div>
    <div class="inspector" id="unitInspector">
      <span class="inspector-muted">Hover or click any unit square to inspect or open its functions</span>
    </div>
  </div>

  <footer>
    <span>Source: build/534507D4/report.json (objdiff-cli)</span>
    <span id="scopeNote"></span>
  </footer>
</div>

<script>
const DATA = __DATA_JSON__;
// Unit tuple: [name, baseAddr, flags(1=complete,2=hasSrc,4=handwritten), matchedFns, partialFns, totalFns, matchedCode, totalCode, fnStart]
// Fn tuple:   [unitIdx, displayName, size, pctTenths, vaddr]

const S = DATA.summary;
const hex = (n) => "0x" + (n >>> 0).toString(16).toUpperCase().padStart(8, "0");
const esc = (s) => s.replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

document.getElementById("subtitle").textContent =
  `Generated ${DATA.generated_at} · ${S.total_fns.toLocaleString()} in-scope functions across ${S.units.toLocaleString()} game, library & unsplit units`;
document.getElementById("totalFnCount").textContent = S.total_fns.toLocaleString();
document.getElementById("totalUnitCount").textContent = S.units.toLocaleString();
document.getElementById("featuredUnitCount").textContent = S.featured_units.toLocaleString();
document.getElementById("scopeNote").textContent =
  `Excludes ${S.out_of_scope_fns.toLocaleString()} Microsoft XDK functions; includes game code, Lua 5.0.2, zlib 1.2.3, and unsplit auto_* blocks`;

const pctFn = S.total_fns ? (100 * S.matched_fns / S.total_fns).toFixed(2) : "0.00";
const pctCode = S.total_code ? (100 * S.matched_code / S.total_code).toFixed(2) : "0.00";
document.getElementById("stats").innerHTML = [
  ["Matched Functions", `${S.matched_fns.toLocaleString()} / ${S.total_fns.toLocaleString()}`, `${pctFn}% (+${S.partial_fns} partial)`],
  ["Matched Code", `${(S.matched_code / 1024 / 1024).toFixed(2)} MB`, `${pctCode}% of ${(S.total_code / 1024 / 1024).toFixed(2)} MB`],
  ["Started Units", `${S.started_units.toLocaleString()} / ${S.units.toLocaleString()}`, `${S.featured_units.toLocaleString()} hand-written / lib`],
  ["100%-Matched Units", `${S.complete_units.toLocaleString()} / ${S.units.toLocaleString()}`, `${S.linked_fns.toLocaleString()} functions in full units`],
].map(([l, v, sub]) =>
  `<div class="stat"><div class="stat-label">${l}</div><div class="stat-val">${v}</div><div class="stat-sub">${sub}</div></div>`
).join("");

const rootEl = document.documentElement;
let palette = null;
function refreshPalette() {
  const cs = getComputedStyle(rootEl);
  palette = {
    empty: cs.getPropertyValue("--sq-empty").trim(),
    partial: cs.getPropertyValue("--sq-partial").trim(),
    match: cs.getPropertyValue("--sq-match").trim(),
    linked: cs.getPropertyValue("--sq-linked").trim(),
    ring: cs.getPropertyValue("--sq-linked-ring").trim(),
    fg: cs.getPropertyValue("--fg").trim(),
    accent: cs.getPropertyValue("--accent").trim(),
  };
}
document.getElementById("themeBtn").addEventListener("click", () => {
  const cur = rootEl.getAttribute("data-theme");
  const prefersLight = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
  const next = cur ? (cur === "dark" ? "light" : "dark") : (prefersLight ? "dark" : "light");
  rootEl.setAttribute("data-theme", next);
  refreshPalette();
  renderBaseCanvas();
  presentCanvas();
});

const canvas = document.getElementById("fnCanvas");
const ctx = canvas.getContext("2d");
const baseCanvas = document.createElement("canvas");
const baseCtx = baseCanvas.getContext("2d");
const canvasInsp = document.getElementById("canvasInspector");
const searchInput = document.getElementById("searchInput");
const matchCountEl = document.getElementById("matchCount");

let activeFilter = "all";
let queryText = "";
let hoverIdx = -1;
let selectedCellSize = 7;
try {
  const savedSize = parseInt(localStorage.getItem("ch_progress_cell_size") || "", 10);
  if ([5, 7, 10, 13].includes(savedSize)) selectedCellSize = savedSize;
} catch (_) {}
let cellSize = selectedCellSize;
let cellGap = 2;
let cols = 160;
let rows = 100;
let canvasDpr = 1;
let filteredMask = null;

function recomputeFilter() {
  const q = queryText.trim().toLowerCase();
  const fns = DATA.fns;
  const units = DATA.units;
  if (activeFilter === "all" && !q) {
    filteredMask = null;
    matchCountEl.textContent = "";
    return;
  }
  filteredMask = new Uint8Array(fns.length);
  let hits = 0;
  for (let i = 0; i < fns.length; i++) {
    const f = fns[i];
    const u = units[f[0]];
    const handwritten = (u[2] & 4) !== 0;
    const pct10 = f[3];
    if (activeFilter === "active" && pct10 === 0) continue;
    if (activeFilter === "unmatched" && pct10 >= 1000) continue;
    if (activeFilter === "handwritten" && !handwritten) continue;
    if (q) {
      const addrHex = (f[4] >>> 0).toString(16);
      if (
        !f[1].toLowerCase().includes(q) &&
        !u[0].toLowerCase().includes(q) &&
        !addrHex.includes(q.replace(/^0x/, ""))
      ) {
        continue;
      }
    }
    filteredMask[i] = 1;
    hits++;
  }
  matchCountEl.textContent = `${hits.toLocaleString()} matching`;
}

function layoutCanvas() {
  const box = canvas.parentElement;
  const avail = Math.max(320, box.clientWidth - 22);
  cellSize = selectedCellSize;
  cellGap = cellSize >= 7 ? 2 : 1;
  const step = cellSize + cellGap;
  cols = Math.max(16, Math.floor((avail + cellGap) / step));
  rows = Math.ceil(DATA.fns.length / cols);
  const w = cols * step - cellGap;
  const h = rows * step - cellGap;
  canvasDpr = Math.min(window.devicePixelRatio || 1, 2);
  if (h * canvasDpr > 15000) canvasDpr = 1;
  canvas.style.width = w + "px";
  canvas.style.height = h + "px";
  canvas.width = Math.round(w * canvasDpr);
  canvas.height = Math.round(h * canvasDpr);
  baseCanvas.width = canvas.width;
  baseCanvas.height = canvas.height;
  ctx.setTransform(canvasDpr, 0, 0, canvasDpr, 0, 0);
  baseCtx.setTransform(canvasDpr, 0, 0, canvasDpr, 0, 0);
}

function renderBaseCanvas() {
  if (!palette) refreshPalette();
  const step = cellSize + cellGap;
  const w = cols * step - cellGap;
  const h = rows * step - cellGap;
  baseCtx.clearRect(0, 0, w, h);

  const fns = DATA.fns;
  const units = DATA.units;
  const mask = filteredMask;
  const hasQuery = queryText.trim().length > 0;

  for (let i = 0; i < fns.length; i++) {
    const f = fns[i];
    const u = units[f[0]];
    const complete = (u[2] & 1) !== 0;
    const pct10 = f[3];
    const x = (i % cols) * step;
    const y = Math.floor(i / cols) * step;
    const dimmed = mask && !mask[i];
    baseCtx.globalAlpha = dimmed ? 0.16 : 1.0;

    if (pct10 >= 1000) {
      baseCtx.fillStyle = complete ? palette.linked : palette.match;
    } else if (pct10 > 0) {
      baseCtx.fillStyle = palette.partial;
    } else {
      baseCtx.fillStyle = (mask && mask[i] && hasQuery) ? palette.accent : palette.empty;
    }
    baseCtx.fillRect(x, y, cellSize, cellSize);

    if (complete && !dimmed && cellSize >= 5) {
      baseCtx.strokeStyle = palette.ring;
      baseCtx.lineWidth = 0.8;
      baseCtx.strokeRect(x + 0.4, y + 0.4, cellSize - 0.8, cellSize - 0.8);
    }
  }
  baseCtx.globalAlpha = 1.0;
}

function presentCanvas() {
  const step = cellSize + cellGap;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(baseCanvas, 0, 0);
  ctx.setTransform(canvasDpr, 0, 0, canvasDpr, 0, 0);

  if (hoverIdx >= 0 && hoverIdx < DATA.fns.length) {
    const x = (hoverIdx % cols) * step;
    const y = Math.floor(hoverIdx / cols) * step;
    ctx.strokeStyle = palette.fg;
    ctx.lineWidth = 1.5;
    ctx.strokeRect(x - 1, y - 1, cellSize + 2, cellSize + 2);
  }
}

function indexAtEvent(ev) {
  const rect = canvas.getBoundingClientRect();
  const x = ev.clientX - rect.left;
  const y = ev.clientY - rect.top;
  const step = cellSize + cellGap;
  const col = Math.floor(x / step);
  const row = Math.floor(y / step);
  if (col < 0 || col >= cols || row < 0 || row >= rows) return -1;
  const idx = row * cols + col;
  return idx < DATA.fns.length ? idx : -1;
}

function formatFnInspector(el, fnIdx) {
  const f = DATA.fns[fnIdx];
  const u = DATA.units[f[0]];
  const complete = (u[2] & 1) !== 0;
  const pct = (f[3] / 10).toFixed(1);
  const status = complete ? "COMPLETE 100%" : `${pct}%`;
  el.innerHTML =
    `<span><strong>${esc(u[0])}</strong> :: ${esc(f[1])}</span>` +
    `<span class="inspector-right"><span>${hex(f[4])}</span><span>${f[2].toLocaleString()} B</span><strong>${status}</strong></span>`;
}

canvas.addEventListener("mousemove", (ev) => {
  const idx = indexAtEvent(ev);
  if (idx !== hoverIdx) {
    hoverIdx = idx;
    presentCanvas();
    if (idx >= 0) formatFnInspector(canvasInsp, idx);
  }
});
canvas.addEventListener("mouseleave", () => {
  if (hoverIdx !== -1) { hoverIdx = -1; presentCanvas(); }
});
canvas.addEventListener("click", (ev) => {
  const idx = indexAtEvent(ev);
  if (idx >= 0) openUnitDrill(DATA.fns[idx][0], idx);
});

document.querySelectorAll("#filterPills button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#filterPills button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeFilter = btn.dataset.filter;
    recomputeFilter();
    renderBaseCanvas();
    presentCanvas();
  });
});

document.querySelectorAll("#sizePills button").forEach((btn) => {
  const sz = parseInt(btn.dataset.size, 10);
  btn.classList.toggle("active", sz === selectedCellSize);
  btn.addEventListener("click", () => {
    document.querySelectorAll("#sizePills button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    selectedCellSize = sz;
    try { localStorage.setItem("ch_progress_cell_size", String(sz)); } catch (_) {}
    relayoutCanvas(true);
  });
});

let searchTimer = null;
searchInput.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    queryText = searchInput.value;
    recomputeFilter();
    renderBaseCanvas();
    presentCanvas();
  }, 80);
});

const startedBlocks = document.getElementById("startedBlocks");
const startedInsp = document.getElementById("startedInspector");
DATA.started.forEach((uidx) => {
  const u = DATA.units[uidx];
  const complete = (u[2] & 1) !== 0;
  const pct = u[7] ? (100 * u[6] / u[7]).toFixed(1) : "0.0";
  const block = document.createElement("div");
  const badge = complete
    ? `<span class="badge badge-linked">COMPLETE · 100%</span>`
    : `<span class="badge badge-wip">${u[3]}/${u[5]} fns · ${pct}% code</span>`;
  block.innerHTML = `<div class="unit-row-head"><button class="unit-link" type="button">${esc(u[0])}</button>${badge}</div>`;
  block.querySelector(".unit-link").addEventListener("click", () => openUnitDrill(uidx, -1));

  const grid = document.createElement("div");
  grid.className = "fn-grid";
  const start = u[8];
  const end = start + u[5];
  for (let i = start; i < end; i++) {
    const pct10 = DATA.fns[i][3];
    const sq = document.createElement("div");
    sq.className = "fn-sq" + (pct10 >= 1000 ? (complete ? " linked" : " matched") : pct10 > 0 ? " partial" : "");
    sq.addEventListener("mouseenter", () => formatFnInspector(startedInsp, i));
    sq.addEventListener("click", () => { formatFnInspector(startedInsp, i); openUnitDrill(uidx, i); });
    grid.appendChild(sq);
  }
  block.appendChild(grid);
  startedBlocks.appendChild(block);
});

const unitGrid = document.getElementById("unitGrid");
const unitInsp = document.getElementById("unitInspector");
const unitEls = [];
DATA.units.forEach((u, uidx) => {
  const complete = (u[2] & 1) !== 0;
  const pct = u[7] ? (100 * u[6] / u[7]) : 0;
  const c = document.createElement("div");
  let cls = "u-cell";
  if (complete || (u[5] > 0 && u[3] === u[5])) cls += " lvl-4";
  else if (pct >= 80) cls += " lvl-3";
  else if (pct >= 30) cls += " lvl-2";
  else if (pct > 0 || u[3] > 0 || u[4] > 0) cls += " lvl-1";
  c.className = cls;
  const show = () => {
    const st = complete ? "COMPLETE 100%" : `${u[3]}/${u[5]} fns (${pct.toFixed(1)}% code)`;
    unitInsp.innerHTML =
      `<span><strong>${esc(u[0])}</strong></span>` +
      `<span class="inspector-right"><span>${u[1] ? hex(u[1]) : ""}</span><span>${u[7].toLocaleString()} B</span><strong>${st}</strong></span>`;
  };
  c.addEventListener("mouseenter", show);
  c.addEventListener("click", () => { show(); openUnitDrill(uidx, -1); });
  unitGrid.appendChild(c);
  unitEls.push(c);
});

const drillPanel = document.getElementById("drillPanel");
const drillTitle = document.getElementById("drillTitle");
const drillSub = document.getElementById("drillSub");
const drillGrid = document.getElementById("drillGrid");
const drillInsp = document.getElementById("drillInspector");
const drillTable = document.getElementById("drillTable");
let selectedUnitIdx = -1;

document.getElementById("drillClose").addEventListener("click", () => {
  drillPanel.style.display = "none";
  if (selectedUnitIdx >= 0) unitEls[selectedUnitIdx].classList.remove("selected");
  selectedUnitIdx = -1;
});

function openUnitDrill(uidx, focusFnIdx) {
  if (selectedUnitIdx >= 0) unitEls[selectedUnitIdx].classList.remove("selected");
  selectedUnitIdx = uidx;
  unitEls[uidx].classList.add("selected");

  const u = DATA.units[uidx];
  const complete = (u[2] & 1) !== 0;
  const pct = u[7] ? (100 * u[6] / u[7]).toFixed(1) : "0.0";
  drillTitle.textContent = u[0];
  drillSub.textContent =
    `${u[1] ? hex(u[1]) + " · " : ""}${u[3]}/${u[5]} matched (${u[4]} partial) · ${u[6].toLocaleString()} / ${u[7].toLocaleString()} B (${pct}%)${complete ? " · COMPLETE" : ""}`;

  drillGrid.innerHTML = "";
  const rowsHtml = [];
  const start = u[8];
  const end = start + u[5];
  for (let i = start; i < end; i++) {
    const f = DATA.fns[i];
    const pct10 = f[3];
    const sq = document.createElement("div");
    sq.className = "fn-sq" + (pct10 >= 1000 ? (complete ? " linked" : " matched") : pct10 > 0 ? " partial" : "");
    if (i === focusFnIdx) sq.style.outline = "2px solid var(--accent)";
    sq.addEventListener("mouseenter", () => formatFnInspector(drillInsp, i));
    sq.addEventListener("click", () => formatFnInspector(drillInsp, i));
    drillGrid.appendChild(sq);

    const dotColor = pct10 >= 1000 ? (complete ? "var(--sq-linked)" : "var(--sq-match)") : pct10 > 0 ? "var(--sq-partial)" : "var(--sq-empty)";
    rowsHtml.push(
      `<tr><td><span class="dot" style="background:${dotColor}"></span>${esc(f[1])}</td>` +
      `<td>${hex(f[4])}</td><td class="num">${f[2].toLocaleString()} B</td>` +
      `<td class="num">${(pct10 / 10).toFixed(1)}%</td></tr>`
    );
  }
  drillTable.innerHTML = rowsHtml.join("");
  if (focusFnIdx >= 0) formatFnInspector(drillInsp, focusFnIdx);
  else drillInsp.innerHTML = `<span class="inspector-muted">Hover a square to inspect</span>`;

  drillPanel.style.display = "block";
  drillPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

let lastCanvasAvail = 0;
function relayoutCanvas(force) {
  const avail = Math.max(320, canvas.parentElement.clientWidth - 22);
  if (!force && avail === lastCanvasAvail) return;
  lastCanvasAvail = avail;
  layoutCanvas();
  renderBaseCanvas();
  presentCanvas();
}

refreshPalette();
relayoutCanvas(true);
window.addEventListener("resize", () => relayoutCanvas(false));
if (typeof ResizeObserver !== "undefined") {
  new ResizeObserver(() => relayoutCanvas(false)).observe(canvas.parentElement);
}
requestAnimationFrame(() => relayoutCanvas(false));
</script>
</body>
</html>
"""


def render_html(repo: Path = DEFAULT_REPO) -> str:
    report_path = repo / "build/534507D4/report.json"
    splits_path = repo / "config/534507D4/splits.txt"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    payload = build_payload(report, splits_path)
    data_json = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    return HTML_TEMPLATE.replace("__DATA_JSON__", data_json)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    p.add_argument("-o", "--out", type=Path, default=DEFAULT_OUT)
    args = p.parse_args()
    html = render_html(args.repo)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, args.out)
    print(f"chromehounds map: {args.out} ({len(html) // 1024} KB)")


if __name__ == "__main__":
    main()
