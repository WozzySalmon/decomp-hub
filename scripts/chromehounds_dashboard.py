#!/usr/bin/env python3
"""Build the Chromehounds (Xbox 360) stats dashboard (one self-contained HTML page).

Reads build/534507D4/report.json, config/534507D4/splits.txt, git commit history
(which records '(N matched)' counts), Claude Code transcripts, and ch-swarm logs.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HUB_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = Path(os.environ.get("CH_REPO", "/root/projects/chromehounds-decomp"))
SWARM_DIR = Path(os.environ.get("CH_SWARM_ROOT", "/root/projects/ch-swarm"))
TEMPLATE = HUB_ROOT / "templates/chromehounds_dashboard.html"
CACHE_DIR = HUB_ROOT / ".cache"
PACIFIC = "America/Los_Angeles"

sys.path.insert(0, str(HUB_ROOT / "scripts"))
import chromehounds_map  # noqa: E402

BANDS = [
    (0, 64),
    (65, 128),
    (129, 256),
    (257, 512),
    (513, 1024),
    (1025, 2048),
    (2049, 4096),
    (4097, 10**9),
]

GROUP_ORDER = [
    ("ch/ (hand-written)", "ch/"),
    ("ch/auto (auto-decomp)", "ch/auto/"),
    ("ch/messages (message maps)", "ch/messages/"),
    ("ch/classes (classgen)", "ch/classes/"),
    ("lib (Lua 5.0.2 / zlib)", "lib/"),
    ("unsplit (auto_*)", "auto_"),
]


def pacific_date(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, ZoneInfo(PACIFIC)).date().isoformat()


def family(model: str) -> str:
    m = (model or "").lower()
    if "claude" in m:
        return "Claude"
    if "free" in m or "iceman" in m or "flash" in m:
        return "Free models"
    return "Paid models"


def scan_claude(path: Path) -> dict:
    msgs = {}
    with path.open(errors="replace") as f:
        for line in f:
            if '"usage"' not in line or '"assistant"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            m = d.get("message") or {}
            u = m.get("usage")
            model = m.get("model") or ""
            if not u or not model or model.startswith("<"):
                continue
            ts = d.get("timestamp", "")
            msgs[m.get("id") or d.get("uuid")] = (ts[:19], model, u)
    out = {}
    for ts, model, u in msgs.values():
        try:
            t = datetime.datetime.fromisoformat(ts.replace("Z", "")).replace(
                tzinfo=datetime.timezone.utc
            ).timestamp()
        except ValueError:
            continue
        k = f"{pacific_date(t)}|{model}"
        v = out.setdefault(k, [0, 0, 0, 0, 0])
        v[0] += u.get("input_tokens", 0) or 0
        v[1] += u.get("output_tokens", 0) or 0
        v[2] += u.get("cache_read_input_tokens", 0) or 0
        v[3] += u.get("cache_creation_input_tokens", 0) or 0
        v[4] += 1
    return out


def scan_pi(path: Path) -> dict:
    out = {}
    with path.open(errors="replace") as f:
        for line in f:
            if '"usage"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            m = d.get("message") or {}
            u = m.get("usage")
            if m.get("role") != "assistant" or not u:
                continue
            if not m.get("timestamp"):
                continue
            t = m["timestamp"] / 1000.0
            k = f"{pacific_date(t)}|{m.get('model', '?')}"
            v = out.setdefault(k, [0, 0, 0, 0, 0])
            v[0] += u.get("input", 0) or 0
            v[1] += u.get("output", 0) or 0
            v[2] += u.get("cacheRead", 0) or 0
            v[3] += u.get("cacheWrite", 0) or 0
            v[4] += 1
    return out


def collect_tokens(cache_path: Path, repo: Path) -> list:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    claude_dir = Path.home() / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo))
    files = []
    if claude_dir.is_dir():
        files += [(p, scan_claude) for p in claude_dir.rglob("*.jsonl")]
    if SWARM_DIR.is_dir():
        files += [(p, scan_pi) for p in SWARM_DIR.glob("**/session*/**/*.jsonl")]
    seen = set()
    total = {}
    for p, fn in files:
        key = str(p)
        seen.add(key)
        st = p.stat()
        sig = [st.st_mtime, st.st_size]
        if key not in cache or cache[key]["sig"] != sig:
            cache[key] = {"sig": sig, "data": fn(p)}
        for k, v in cache[key]["data"].items():
            t = total.setdefault(k, [0, 0, 0, 0, 0])
            for i in range(5):
                t[i] += v[i]
    cache = {k: v for k, v in cache.items() if k in seen}
    tmp = cache_path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(cache))
    os.replace(tmp, cache_path)
    rows = []
    for k, v in total.items():
        date, model = k.split("|", 1)
        rows.append({
            "date": date,
            "model": model,
            "family": family(model),
            "input": v[0],
            "output": v[1],
            "cache_read": v[2],
            "cache_write": v[3],
            "messages": v[4],
        })
    return sorted(rows, key=lambda r: (r["date"], r["model"]))


def collect_trend_and_log(repo: Path, current_matched: int) -> tuple[list, list]:
    raw = subprocess.check_output(
        ["git", "-C", str(repo), "log", "--reverse", "--format=%H|%ct|%s"],
        text=True,
    ).splitlines()
    matched_re = re.compile(r"\(([\d,]+)\s+matched\)")
    by_day = {}
    milestones = []
    thresholds = [100, 500, 1000, 2000, 5000, 10000, 12500, 15000, 17500, 20000]
    crossed = set()

    for idx, line in enumerate(raw):
        parts = line.split("|", 2)
        if len(parts) < 3:
            continue
        h, ct, subj = parts
        day = pacific_date(float(ct))
        if idx == 0:
            milestones.append({"date": day, "text": subj})
        elif any(k in subj.lower() for k in ("game's own compiler", "identify microsoft's code", "first swarm", "classgen", "message_maps")):
            milestones.append({"date": day, "text": subj})
        m = matched_re.search(subj)
        if m:
            n = int(m.group(1).replace(",", ""))
            by_day[day] = {"date": day, "commit": h[:9], "matched_functions": max(n, by_day.get(day, {}).get("matched_functions", 0))}
            for th in thresholds:
                if n >= th and th not in crossed:
                    crossed.add(th)
                    milestones.append({"date": day, "text": f"{th:,} functions matched ({subj})."})

    # Ensure today/latest report count is represented on the latest day
    if by_day:
        last_day = sorted(by_day)[-1]
        if current_matched > by_day[last_day]["matched_functions"]:
            by_day[last_day]["matched_functions"] = current_matched

    days = [by_day[d] for d in sorted(by_day)]
    # Deduplicate milestones by (date, text)
    seen = set()
    dedup = []
    for e in reversed(milestones):
        key = (e["date"], e["text"])
        if key not in seen:
            seen.add(key)
            dedup.append(e)
    return days, sorted(dedup, key=lambda e: e["date"], reverse=True)


def unit_group(short: str, cats: list) -> str:
    if "lib" in set(cats):
        return "lib (Lua 5.0.2 / zlib)"
    if short.startswith("ch/auto/"):
        return "ch/auto (auto-decomp)"
    if short.startswith("ch/messages/"):
        return "ch/messages (message maps)"
    if short.startswith("ch/classes/"):
        return "ch/classes (classgen)"
    if short.startswith("ch/"):
        return "ch/ (hand-written)"
    return "unsplit (auto_*)"


def build_data(repo: Path = DEFAULT_REPO) -> dict:
    report_path = repo / "build/534507D4/report.json"
    splits_path = repo / "config/534507D4/splits.txt"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    _, vaddr_map, ext_map = chromehounds_map.parse_splits(splits_path)

    groups = {
        name: {"group": name, "units": 0, "complete_units": 0, "functions": 0, "matched_f": 0, "partial_f": 0,
               "code": 0, "matched_b": 0, "remaining_b": 0}
        for name, _ in GROUP_ORDER
    }

    total_code = matched_code = complete_code = 0
    total_fns = matched_fns = partial_fns = 0
    total_units = complete_units = started_units = 0
    sdk_code = sdk_fns = 0
    unmatched_items = []
    all_unmatched_funcs = []

    for u in report.get("units", []):
        fns = u.get("functions") or []
        if not fns:
            continue
        short = chromehounds_map.strip_module_prefix(u["name"])
        meta = u.get("metadata") or {}
        cats = meta.get("progress_categories") or []
        measures = u.get("measures") or {}
        u_code = int(measures.get("total_code") or 0)
        u_matched = int(measures.get("matched_code") or 0)

        if not chromehounds_map.is_in_scope(short, cats):
            sdk_code += u_code
            sdk_fns += len(fns)
            continue

        grp_name = unit_group(short, cats)
        g = groups[grp_name]
        complete = bool(meta.get("complete", False))
        source_path = meta.get("source_path") or ""
        display_unit = source_path.removeprefix("src/") if source_path else (short + ext_map.get(short, ""))
        base_addr = vaddr_map.get(short, 0)
        if not base_addr:
            m = chromehounds_map.AUTO_ADDR_RE.search(short)
            if m:
                base_addr = int(m.group(1), 16)

        total_units += 1
        g["units"] += 1
        if complete:
            complete_units += 1
            complete_code += u_code
            g["complete_units"] += 1
        if source_path or u_matched > 0:
            started_units += 1

        total_code += u_code
        matched_code += u_matched
        g["code"] += u_code
        g["matched_b"] += u_matched
        g["remaining_b"] += max(0, u_code - u_matched)

        for f in fns:
            fmeta = f.get("metadata") or {}
            name = fmeta.get("demangled_name") or f["name"]
            size = int(f.get("size") or 0)
            pct = float(f.get("fuzzy_match_percent") or 0.0)
            off = int(f.get("address") or 0)
            addr = base_addr + off if base_addr else off

            total_fns += 1
            g["functions"] += 1
            if pct >= 100.0:
                matched_fns += 1
                g["matched_f"] += 1
            else:
                if pct > 0.0:
                    partial_fns += 1
                    g["partial_f"] += 1
                if pct >= 80.0:
                    bucket = "near"
                elif pct > 0.0:
                    bucket = "partial"
                elif grp_name == "unsplit (auto_*)":
                    bucket = "unsplit"
                else:
                    bucket = "hand"
                all_unmatched_funcs.append((bucket, size, pct))
                unmatched_items.append({
                    "bucket": bucket,
                    "unit": display_unit,
                    "name": name,
                    "addr": f"0x{(addr & 0xFFFFFFFF):08X}" if addr else "",
                    "size": size,
                    "pct": round(pct, 1),
                    "group": grp_name,
                })

    # Size bands for remaining unmatched functions
    bmap = []
    for lo, hi in BANDS:
        row = {
            "band": f"{lo}-{hi} B" if hi < 10**9 else f"over {lo - 1} B",
            "functions": 0, "bytes": 0,
            "near": 0, "partial": 0, "hand": 0, "unsplit": 0,
            "near_f": 0, "partial_f": 0, "hand_f": 0, "unsplit_f": 0,
        }
        for bucket, size, _ in all_unmatched_funcs:
            if not (lo <= size <= hi):
                continue
            row["functions"] += 1
            row["bytes"] += size
            row[bucket] += size
            row[bucket + "_f"] += 1
        bmap.append(row)

    # Sort work items: near misses by highest %, then partial by highest %, then hand/unsplit by size ascending/descending
    prio = {"near": 0, "partial": 1, "hand": 2, "unsplit": 3}
    unmatched_items.sort(key=lambda it: (prio[it["bucket"]], -it["pct"], -it["size"], it["name"]))

    days, milestones = collect_trend_and_log(repo, matched_fns)
    per_day = []
    for i, d in enumerate(days):
        net = d["matched_functions"] - (days[i - 1]["matched_functions"] if i else 0)
        per_day.append({"date": d["date"], "net": net})

    tok = collect_tokens(CACHE_DIR / "ch_tokens_cache.json", repo)
    head = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%h %s"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()
    rep_mtime = datetime.datetime.fromtimestamp(
        report_path.stat().st_mtime, ZoneInfo(PACIFIC)
    ).strftime("%Y-%m-%d %H:%M %Z")

    hw = groups["ch/ (hand-written)"]
    lib = groups["lib (Lua 5.0.2 / zlib)"]
    auto_b = groups["ch/auto (auto-decomp)"]["matched_b"] + groups["ch/classes (classgen)"]["matched_b"] + groups["ch/messages (message maps)"]["matched_b"]
    auto_f = groups["ch/auto (auto-decomp)"]["matched_f"] + groups["ch/classes (classgen)"]["matched_f"] + groups["ch/messages (message maps)"]["matched_f"]
    unsplit = groups["unsplit (auto_*)"]

    return {
        "generated": rep_mtime,
        "head": head,
        "total": {
            "code": total_code,
            "matched_code": matched_code,
            "complete_code": complete_code,
            "hand_lib_matched_code": hw["matched_b"] + lib["matched_b"],
            "auto_matched_code": auto_b,
            "auto_matched_fns": auto_f,
            "hand_matched_fns": hw["matched_f"],
            "hand_total_fns": hw["functions"],
            "hand_matched_code": hw["matched_b"],
            "unsplit_fns": unsplit["functions"],
            "unsplit_code": unsplit["code"],
            "functions": total_fns,
            "matched_functions": matched_fns,
            "partial_functions": partial_fns,
            "units": total_units,
            "complete_units": complete_units,
            "started_units": started_units,
            "sdk_code": sdk_code,
            "sdk_fns": sdk_fns,
        },
        "groups": [groups[name] for name, _ in GROUP_ORDER],
        "days": days,
        "per_day": per_day,
        "map": bmap,
        "tokens": tok,
        "log": milestones,
        "items": unmatched_items,
    }


def render_html(data: dict) -> str:
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    return TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", payload)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    ap.add_argument("-o", "--out", type=Path, default=HUB_ROOT / "site/chromehounds/dashboard/index.html")
    args = ap.parse_args()
    data = build_data(args.repo)
    html = render_html(data)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, args.out)
    t = data["total"]
    print(f"chromehounds dashboard: {args.out} ({len(html) // 1024} KB, {t['matched_functions']:,}/{t['functions']:,} matched)")


if __name__ == "__main__":
    main()
