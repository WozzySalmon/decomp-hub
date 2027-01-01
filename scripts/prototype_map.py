#!/usr/bin/env python3
"""Generate a self-contained offline HTML function progress heatmap for Prototype (PC).

Reads build/pc/report.json, build/pc/candidates.csv, and config/pc/objects.json
and writes an interactive HTML page showing every decoded candidate function
(Easy / Moderate / Hard / Very hard) in binary address order across
prototypeenginef.dll.
"""
import argparse
import csv
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

HUB_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = Path(os.environ.get("PROTO_REPO", "/root/projects/decomps/prototype_one"))
DEFAULT_OUT = HUB_ROOT / "site/prototype/map/index.html"

GAME_END = 0x1059EF80
ENGINE_END = 0x10A80000
BLOCK_SIZE = 0x10000  # 64 KB binary address blocks for the DLL overview grid

LEVEL_TO_CODE = {
    "Easy": 0,
    "Moderate": 1,
    "Hard": 2,
    "Very hard": 3,
    "Review": 4,
}


def demangle_rtti(rtti: str) -> str:
    if not rtti:
        return ""
    m = re.match(r"^\.\?A[UV](.+)@@$", rtti)
    if not m:
        return rtti
    raw = m.group(1)
    if "?$" in raw:
        return rtti
    parts = [p for p in raw.split("@") if p]
    return "::".join(reversed(parts))


def region_tag(va: int) -> str:
    if va < GAME_END:
        return "gameplay"
    if va < ENGINE_END:
        return "engine"
    return "late"


def is_named_source(src: str) -> bool:
    return not ("/unk/" in src or src.endswith("_unk.cpp"))


def build_payload(repo: Path) -> dict:
    report_path = repo / "build/pc/report.json"
    cands_path = repo / "build/pc/candidates.csv"
    objects_path = repo / "config/pc/objects.json"

    report = json.loads(report_path.read_text(encoding="utf-8"))
    objects = json.loads(objects_path.read_text(encoding="utf-8"))

    verified = {}
    for row in report.get("functions", []):
        if row.get("status") == "exact":
            verified[int(row["va"])] = row

    # Group matched functions by source file
    by_source = defaultdict(list)
    for va, row in verified.items():
        by_source[row["source"]].append(row)

    # Order source files: named/hand-written first, then by lowest VA
    src_list = []
    for src, rows in by_source.items():
        rows.sort(key=lambda r: int(r["va"]))
        mod = objects.get(src, {}).get("module", "proto")
        named = is_named_source(src)
        min_va = int(rows[0]["va"])
        total_b = sum(int(r["size"]) for r in rows)
        src_list.append({
            "src": src,
            "module": mod,
            "named": named,
            "min_va": min_va,
            "fns": len(rows),
            "bytes": total_b,
        })
    src_list.sort(key=lambda x: (0 if x["named"] else 1, x["min_va"], x["src"]))
    src_to_idx = {s["src"]: i for i, s in enumerate(src_list)}

    # Collect decoded candidate functions (excluding Review) in binary address order
    review_fns = 0
    review_bytes = 0
    cands = []
    with cands_path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            va = int(r["address"], 16)
            span = int(r["span"])
            lvl = r["level"]
            if lvl == "Review" and va not in verified:
                review_fns += 1
                review_bytes += span
                continue
            cands.append((va, span, lvl, r.get("export", ""), r.get("example_type", ""), r.get("evidence", "")))
    cands.sort(key=lambda x: x[0])

    # Group candidate functions into 64 KB binary address blocks
    block_buckets = defaultdict(list)
    for item in cands:
        blk_base = item[0] & ~(BLOCK_SIZE - 1)
        block_buckets[blk_base].append(item)

    units_compact = []
    fns_compact = []
    matched_fns_total = 0
    matched_code_total = 0
    total_code = 0
    gameplay_matched_fns = 0
    engine_matched_fns = 0
    started_blocks = 0

    for uidx, blk_base in enumerate(sorted(block_buckets)):
        items = block_buckets[blk_base]
        fn_start = len(fns_compact)
        blk_matched_f = 0
        blk_matched_b = 0
        blk_total_b = 0
        tag = region_tag(blk_base)
        blk_name = f"{tag} 0x{blk_base:08X}–0x{blk_base + BLOCK_SIZE - 1:08X}"

        for va, span, lvl, exp, etype, _ev in items:
            vrow = verified.get(va)
            if vrow is not None:
                size = int(vrow["size"])
                src_idx = src_to_idx[vrow["source"]]
                name = vrow["name"]
                matched = 1
                blk_matched_f += 1
                blk_matched_b += size
                matched_fns_total += 1
                matched_code_total += size
                if va < GAME_END:
                    gameplay_matched_fns += 1
                elif va < ENGINE_END:
                    engine_matched_fns += 1
            else:
                size = span
                src_idx = -1
                if exp:
                    name = exp
                elif etype:
                    name = demangle_rtti(etype)
                else:
                    name = ""  # JS renders sub_10XXXXXX on the fly to keep HTML small
                matched = 0

            blk_total_b += size
            total_code += size
            lvl_code = LEVEL_TO_CODE.get(lvl, 0)
            reg_code = 0 if va < GAME_END else (1 if va < ENGINE_END else 2)
            # flags bitfield: bit0 = matched, bits1..3 = level(0..4), bits4..5 = region(0..2)
            fflags = matched | (lvl_code << 1) | (reg_code << 4)
            fns_compact.append([uidx, src_idx, name, size, fflags, va])

        if blk_matched_f > 0:
            started_blocks += 1
        blk_reg = 0 if blk_base < GAME_END else (1 if blk_base < ENGINE_END else 2)
        units_compact.append([
            blk_name,
            blk_base,
            blk_reg,
            blk_matched_f,
            len(items),
            blk_matched_b,
            blk_total_b,
            fn_start,
        ])

    # Build source-file tuples with indices into fns_compact
    src_fn_indices = [[] for _ in src_list]
    for fidx, f in enumerate(fns_compact):
        sidx = f[1]
        if sidx >= 0:
            src_fn_indices[sidx].append(fidx)

    sources_compact = [
        [
            s["src"].removeprefix("src/"),
            s["min_va"],
            1 if s["named"] else 0,
            s["module"],
            s["fns"],
            s["bytes"],
            src_fn_indices[i],
        ]
        for i, s in enumerate(src_list)
    ]

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "steam_build": report.get("steam_build", 19788432),
        "summary": {
            "blocks": len(units_compact),
            "started_blocks": started_blocks,
            "sources": len(sources_compact),
            "named_sources": sum(1 for s in src_list if s["named"]),
            "total_fns": len(fns_compact),
            "matched_fns": matched_fns_total,
            "total_code": total_code,
            "matched_code": matched_code_total,
            "gameplay_matched_fns": gameplay_matched_fns,
            "engine_matched_fns": engine_matched_fns,
            "review_fns": review_fns,
            "review_bytes": review_bytes,
        },
        "units": units_compact,
        "sources": sources_compact,
        "fns": fns_compact,
    }


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Prototype (PC, Steam 19788432) — Function Progress Map</title>
<style>
  :root {
    --bg: #0d1117;
    --surface: #161b22;
    --surface-2: #0b0f14;
    --fg: #e6edf3;
    --muted: #8b949e;
    --border: #2a313a;
    --sq-empty: #21262d;
    --sq-easy: #262e39;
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
      --sq-easy: #dce3ec;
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
    --sq-easy: #dce3ec;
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
  button.ctrl.active { border-color: var(--accent); color: var(--accent); }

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

  .unit-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(12px, 1fr));
    gap: 3px;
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
    margin-top: 10px; max-height: 280px; overflow-y: auto;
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
      <h1>Prototype (PC, prototypeenginef.dll) — Function Progress Map</h1>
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
        <div class="panel-title">All Decoded Candidate Functions (<span id="totalFnCount"></span> Squares)</div>
        <div class="panel-sub">Every square is 1 candidate function in binary address order across prototypeenginef.dll (click any square to inspect its file or 64 KB region)</div>
      </div>
      <div class="legend">
        <span class="leg-item"><span class="sw" style="background:var(--sq-empty)"></span>Unmatched</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-match)"></span>100% Exact (swarm unit)</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-linked);box-shadow:inset 0 0 0 1.5px var(--sq-linked-ring)"></span>100% Exact (named unit)</span>
      </div>
    </div>
    <div class="toolbar">
      <input class="search" id="searchInput" type="search" placeholder="Filter by function, RTTI class, source file, or address (e.g. Vector, SaveGame, 100A)...">
      <div class="pill-group" id="filterPills">
        <button class="ctrl active" data-filter="all" type="button">All</button>
        <button class="ctrl" data-filter="matched" type="button">Matched</button>
        <button class="ctrl" data-filter="unmatched" type="button">Unmatched</button>
        <button class="ctrl" data-filter="easy" type="button">Easy left</button>
        <button class="ctrl" data-filter="gameplay" type="button">Gameplay</button>
        <button class="ctrl" data-filter="engine" type="button">Engine</button>
      </div>
      <div class="pill-group" id="sizePills" title="Square size">
        <button class="ctrl active" data-size="4" type="button">S</button>
        <button class="ctrl" data-size="6" type="button">M</button>
        <button class="ctrl" data-size="9" type="button">L</button>
        <button class="ctrl" data-size="12" type="button">XL</button>
      </div>
      <span class="search-count" id="matchCount"></span>
    </div>
    <div class="canvas-box">
      <canvas id="fnCanvas"></canvas>
    </div>
    <div class="inspector" id="canvasInspector">
      <span class="inspector-muted">Hover over any square to inspect function name, address, size, difficulty, and status. Click to open its source file or 64 KB region.</span>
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
          <tr><th>Function / RTTI Class</th><th>Address</th><th class="num">Size</th><th>Difficulty</th><th class="num">Status</th></tr>
        </thead>
        <tbody id="drillTable"></tbody>
      </table>
    </div>
  </div>

  <div class="panel">
    <div class="panel-head">
      <div>
        <div class="panel-title">Verified Source Units (<span id="sourceUnitCount"></span> Files)</div>
        <div class="panel-sub">Every compiled .cpp unit verified byte-for-byte with stock VC++ 2005 SP1 x86 (named units first, then address-ordered batches)</div>
      </div>
      <input class="search" id="srcSearch" type="search" placeholder="Filter source files (e.g. Vector, Collision, engine)...">
    </div>
    <div class="unit-blocks" id="startedBlocks"></div>
    <div class="inspector" id="startedInspector">
      <span class="inspector-muted">Hover or click any function square to inspect</span>
    </div>
  </div>

  <div class="panel">
    <div class="panel-head">
      <div>
        <div class="panel-title">DLL Address Regions (<span id="totalUnitCount"></span> × 64 KB Blocks)</div>
        <div class="panel-sub">Each square = one 64 KB block of prototypeenginef.dll in binary address order · click to drill down</div>
      </div>
      <div class="legend">
        <span class="leg-item"><span class="sw" style="background:var(--sq-empty)"></span>0%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-match-1)"></span>&gt;0–5%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-match-2)"></span>5–15%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-match-3)"></span>15–40%</span>
        <span class="leg-item"><span class="sw" style="background:var(--sq-linked);box-shadow:inset 0 0 0 1.5px var(--sq-linked-ring)"></span>40%+</span>
      </div>
    </div>
    <div class="unit-grid" id="unitGrid"></div>
    <div class="inspector" id="unitInspector">
      <span class="inspector-muted">Hover or click any 64 KB region square to inspect or open its functions</span>
    </div>
  </div>

  <footer>
    <span>Source: build/pc/report.json &amp; build/pc/candidates.csv (stock VC8 funcdiff)</span>
    <span id="scopeNote"></span>
  </footer>
</div>

<script>
const DATA = __DATA_JSON__;
// Unit (64 KB block): [name, baseAddr, regCode(0=gameplay,1=engine,2=late), matchedFns, totalFns, matchedCode, totalCode, fnStart]
// Source file:        [relPath, minVa, isNamed(0|1), module, fnsCount, bytes, [fnIdx...]]
// Fn tuple:           [unitIdx, srcIdx(-1 if unmatched), nameOrEmpty, size, flags(bit0=matched, bits1..3=lvl, bits4..5=reg), vaddr]

const S = DATA.summary;
const LVL_NAMES = ["Easy", "Moderate", "Hard", "Very hard", "Review"];
const hex = (n) => "0x" + (n >>> 0).toString(16).toUpperCase().padStart(8, "0");
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fnDisplayName = (f) => f[2] || ("sub_" + (f[5] >>> 0).toString(16).toUpperCase().padStart(8, "0"));
const fnMatched = (f) => (f[4] & 1) !== 0;
const fnLevel = (f) => (f[4] >> 1) & 7;
const fnRegion = (f) => (f[4] >> 4) & 3;

document.getElementById("subtitle").textContent =
  `Generated ${DATA.generated_at} · Steam build ${DATA.steam_build} · ${S.total_fns.toLocaleString()} decoded candidate functions across ${S.blocks} 64 KB regions`;
document.getElementById("totalFnCount").textContent = S.total_fns.toLocaleString();
document.getElementById("totalUnitCount").textContent = S.blocks.toLocaleString();
document.getElementById("sourceUnitCount").textContent = S.sources.toLocaleString();
document.getElementById("scopeNote").textContent =
  `Excludes ${S.review_fns.toLocaleString()} Review entries (uncertain spans, bare thunks, and the 1.96 MB .text padding gap)`;

const pctFn = S.total_fns ? (100 * S.matched_fns / S.total_fns).toFixed(2) : "0.00";
const pctCode = S.total_code ? (100 * S.matched_code / S.total_code).toFixed(2) : "0.00";
document.getElementById("stats").innerHTML = [
  ["Exact Functions", `${S.matched_fns.toLocaleString()} / ${S.total_fns.toLocaleString()}`, `${pctFn}% of decoded candidates`],
  ["Matched Code", `${(S.matched_code / 1024).toFixed(1)} KB`, `${pctCode}% of ${(S.total_code / 1024 / 1024).toFixed(2)} MB`],
  ["Verified Source Files", `${S.sources.toLocaleString()} files`, `${S.named_sources} named · ${S.sources - S.named_sources} address batches`],
  ["Gameplay / Engine", `${S.gameplay_matched_fns.toLocaleString()} / ${S.engine_matched_fns.toLocaleString()}`, `${S.started_blocks} of ${S.blocks} DLL regions touched`],
].map(([l, v, sub]) =>
  `<div class="stat"><div class="stat-label">${l}</div><div class="stat-val">${v}</div><div class="stat-sub">${sub}</div></div>`
).join("");

const rootEl = document.documentElement;
let palette = null;
function refreshPalette() {
  const cs = getComputedStyle(rootEl);
  palette = {
    empty: cs.getPropertyValue("--sq-empty").trim(),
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
let selectedCellSize = 4;
try {
  const savedSize = parseInt(localStorage.getItem("proto_progress_cell_size") || "", 10);
  if ([4, 6, 9, 12].includes(savedSize)) selectedCellSize = savedSize;
} catch (_) {}
let cellSize = selectedCellSize;
let cellGap = 1;
let cols = 220;
let rows = 400;
let canvasDpr = 1;
let filteredMask = null;

function recomputeFilter() {
  const q = queryText.trim().toLowerCase();
  const fns = DATA.fns;
  const units = DATA.units;
  const sources = DATA.sources;
  if (activeFilter === "all" && !q) {
    filteredMask = null;
    matchCountEl.textContent = "";
    return;
  }
  const qHex = q.replace(/^0x/, "");
  filteredMask = new Uint8Array(fns.length);
  let hits = 0;
  for (let i = 0; i < fns.length; i++) {
    const f = fns[i];
    const matched = fnMatched(f);
    const lvl = fnLevel(f);
    const reg = fnRegion(f);
    if (activeFilter === "matched" && !matched) continue;
    if (activeFilter === "unmatched" && matched) continue;
    if (activeFilter === "easy" && (matched || lvl !== 0)) continue;
    if (activeFilter === "gameplay" && reg !== 0) continue;
    if (activeFilter === "engine" && reg !== 1) continue;
    if (q) {
      const addrHex = (f[5] >>> 0).toString(16);
      const srcName = f[1] >= 0 ? sources[f[1]][0] : "";
      const unitName = units[f[0]][0];
      const disp = fnDisplayName(f);
      if (
        !disp.toLowerCase().includes(q) &&
        !srcName.toLowerCase().includes(q) &&
        !unitName.toLowerCase().includes(q) &&
        !addrHex.includes(qHex)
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
  cellGap = cellSize >= 6 ? 2 : 1;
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
  const sources = DATA.sources;
  const mask = filteredMask;
  const hasQuery = queryText.trim().length > 0;

  for (let i = 0; i < fns.length; i++) {
    const f = fns[i];
    const matched = fnMatched(f);
    const named = matched && f[1] >= 0 && sources[f[1]][2] === 1;
    const x = (i % cols) * step;
    const y = Math.floor(i / cols) * step;
    const dimmed = mask && !mask[i];
    baseCtx.globalAlpha = dimmed ? 0.14 : 1.0;

    if (matched) {
      baseCtx.fillStyle = named ? palette.linked : palette.match;
    } else {
      baseCtx.fillStyle = (mask && mask[i] && hasQuery) ? palette.accent : palette.empty;
    }
    baseCtx.fillRect(x, y, cellSize, cellSize);

    if (named && !dimmed && cellSize >= 5) {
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
  const matched = fnMatched(f);
  const owner = f[1] >= 0 ? DATA.sources[f[1]][0] : DATA.units[f[0]][0];
  const lvl = LVL_NAMES[fnLevel(f)] || "";
  const status = matched ? "EXACT 100%" : `Unmatched (${lvl})`;
  el.innerHTML =
    `<span><strong>${esc(owner)}</strong> :: ${esc(fnDisplayName(f))}</span>` +
    `<span class="inspector-right"><span>${hex(f[5])}</span><span>${f[3].toLocaleString()} B</span><strong>${status}</strong></span>`;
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
  if (idx >= 0) {
    const f = DATA.fns[idx];
    if (f[1] >= 0) openSourceDrill(f[1], idx);
    else openBlockDrill(f[0], idx);
  }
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
    try { localStorage.setItem("proto_progress_cell_size", String(sz)); } catch (_) {}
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
const srcSearch = document.getElementById("srcSearch");

function renderSourceList(filterStr) {
  const q = (filterStr || "").trim().toLowerCase();
  startedBlocks.innerHTML = "";
  let shown = 0;
  for (let sidx = 0; sidx < DATA.sources.length; sidx++) {
    const s = DATA.sources[sidx];
    if (q && !s[0].toLowerCase().includes(q) && !s[3].toLowerCase().includes(q)) continue;
    const named = s[2] === 1;
    const block = document.createElement("div");
    const badge = named
      ? `<span class="badge badge-linked">NAMED · ${s[4]} fns · ${s[5].toLocaleString()} B</span>`
      : `<span class="badge badge-wip">${s[4]} fns · ${s[5].toLocaleString()} B</span>`;
    block.innerHTML = `<div class="unit-row-head"><button class="unit-link" type="button">${esc(s[0])}</button>${badge}</div>`;
    block.querySelector(".unit-link").addEventListener("click", () => openSourceDrill(sidx, -1));

    const grid = document.createElement("div");
    grid.className = "fn-grid";
    for (const fidx of s[6]) {
      const sq = document.createElement("div");
      sq.className = "fn-sq " + (named ? "linked" : "matched");
      sq.addEventListener("mouseenter", () => formatFnInspector(startedInsp, fidx));
      sq.addEventListener("click", () => { formatFnInspector(startedInsp, fidx); openSourceDrill(sidx, fidx); });
      grid.appendChild(sq);
    }
    block.appendChild(grid);
    startedBlocks.appendChild(block);
    shown++;
    if (!q && shown >= 80) {
      const more = document.createElement("div");
      more.className = "panel-sub";
      more.textContent = `Showing first ${shown} of ${DATA.sources.length} verified source files — use the filter box above to search all ${DATA.sources.length} files.`;
      startedBlocks.appendChild(more);
      break;
    }
  }
}
srcSearch.addEventListener("input", () => renderSourceList(srcSearch.value));
renderSourceList("");

const unitGrid = document.getElementById("unitGrid");
const unitInsp = document.getElementById("unitInspector");
const unitEls = [];
DATA.units.forEach((u, uidx) => {
  const pct = u[6] ? (100 * u[5] / u[6]) : 0;
  const c = document.createElement("div");
  let cls = "u-cell";
  if (pct >= 40) cls += " lvl-4";
  else if (pct >= 15) cls += " lvl-3";
  else if (pct >= 5) cls += " lvl-2";
  else if (u[3] > 0) cls += " lvl-1";
  c.className = cls;
  const show = () => {
    unitInsp.innerHTML =
      `<span><strong>${esc(u[0])}</strong></span>` +
      `<span class="inspector-right"><span>${u[6].toLocaleString()} B</span><strong>${u[3]}/${u[4]} exact (${pct.toFixed(1)}% code)</strong></span>`;
  };
  c.addEventListener("mouseenter", show);
  c.addEventListener("click", () => { show(); openBlockDrill(uidx, -1); });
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

function renderDrill(title, subtitle, fnIndices, focusFnIdx) {
  drillTitle.textContent = title;
  drillSub.textContent = subtitle;
  drillGrid.innerHTML = "";
  const rowsHtml = [];
  for (const i of fnIndices) {
    const f = DATA.fns[i];
    const matched = fnMatched(f);
    const named = matched && f[1] >= 0 && DATA.sources[f[1]][2] === 1;
    const sq = document.createElement("div");
    sq.className = "fn-sq" + (matched ? (named ? " linked" : " matched") : "");
    if (i === focusFnIdx) sq.style.outline = "2px solid var(--accent)";
    sq.addEventListener("mouseenter", () => formatFnInspector(drillInsp, i));
    sq.addEventListener("click", () => formatFnInspector(drillInsp, i));
    drillGrid.appendChild(sq);

    const dotColor = matched ? (named ? "var(--sq-linked)" : "var(--sq-match)") : "var(--sq-empty)";
    const lvl = LVL_NAMES[fnLevel(f)] || "";
    rowsHtml.push(
      `<tr><td><span class="dot" style="background:${dotColor}"></span>${esc(fnDisplayName(f))}</td>` +
      `<td>${hex(f[5])}</td><td class="num">${f[3].toLocaleString()} B</td>` +
      `<td>${esc(lvl)}</td><td class="num">${matched ? "EXACT" : "—"}</td></tr>`
    );
  }
  drillTable.innerHTML = rowsHtml.join("");
  if (focusFnIdx >= 0) formatFnInspector(drillInsp, focusFnIdx);
  else drillInsp.innerHTML = `<span class="inspector-muted">Hover a square to inspect</span>`;
  drillPanel.style.display = "block";
  drillPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function openSourceDrill(sidx, focusFnIdx) {
  if (selectedUnitIdx >= 0) { unitEls[selectedUnitIdx].classList.remove("selected"); selectedUnitIdx = -1; }
  const s = DATA.sources[sidx];
  renderDrill(
    "src/" + s[0],
    `module: ${s[3]} · ${s[4]} exact matched functions · ${s[5].toLocaleString()} bytes · first VA ${hex(s[1])}`,
    s[6],
    focusFnIdx
  );
}

function openBlockDrill(uidx, focusFnIdx) {
  if (selectedUnitIdx >= 0) unitEls[selectedUnitIdx].classList.remove("selected");
  selectedUnitIdx = uidx;
  unitEls[uidx].classList.add("selected");
  const u = DATA.units[uidx];
  const pct = u[6] ? (100 * u[5] / u[6]).toFixed(1) : "0.0";
  const indices = [];
  for (let i = u[7]; i < u[7] + u[4]; i++) indices.push(i);
  renderDrill(
    u[0],
    `${u[3]}/${u[4]} exact matched · ${u[5].toLocaleString()} / ${u[6].toLocaleString()} B (${pct}%)`,
    indices,
    focusFnIdx
  );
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
    payload = build_payload(repo)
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
    print(f"prototype map: {args.out} ({len(html) // 1024} KB)")


if __name__ == "__main__":
    main()
