#!/usr/bin/env python3
"""Build the Prototype (PC) stats dashboard (one self-contained HTML page).

Reads build/pc/report.json, build/pc/candidates.csv, config/pc/objects.json,
git commit history of config/pc/symbols.csv, Claude Code transcripts, and
proto-swarm pi session logs.
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HUB_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = Path(os.environ.get("PROTO_REPO", "/root/projects/decomps/prototype_one"))
SWARM_DIR = Path(os.environ.get("PROTO_SWARM_DATA", "/root/projects/decomps/proto-swarm"))
TEMPLATE = HUB_ROOT / "templates/prototype_dashboard.html"
CACHE_DIR = HUB_ROOT / ".cache"
PACIFIC = "America/Los_Angeles"

sys.path.insert(0, str(HUB_ROOT / "scripts"))
import prototype_map  # noqa: E402

GAME_END = prototype_map.GAME_END
ENGINE_END = prototype_map.ENGINE_END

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

REGION_ORDER = [
    "Gameplay (<0x1059EF80)",
    "Engine / Pure3D (1059EF80–10A80000)",
    "Late libs / CRT (>=0x10A80000)",
]

WORK_LIMIT_PER_LEVEL = {
    "Easy": 900,
    "Moderate": 700,
    "Hard": 500,
    "Very hard": 400,
    "Review": 300,
}


def pacific_date(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, ZoneInfo(PACIFIC)).date().isoformat()


def family(model: str) -> str:
    m = (model or "").lower()
    if "claude" in m:
        return "Claude"
    if "deepseek" in m:
        return "DeepSeek (OpenCode Go)"
    return "Other models"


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


def count_symbols_at_commit(repo: Path, commit_hash: str) -> tuple[int, int]:
    r = subprocess.run(
        ["git", "-C", str(repo), "show", f"{commit_hash}:config/pc/symbols.csv"],
        capture_output=True, text=True, check=False,
    )
    if r.returncode != 0 or not r.stdout.strip():
        return 0, 0
    seen = {}
    for row in csv.DictReader(io.StringIO(r.stdout)):
        try:
            va = int(row["address"], 0)
            sz = int(row["size"])
        except (KeyError, ValueError):
            continue
        seen[va] = sz
    return len(seen), sum(seen.values())


def collect_trend_and_log(repo: Path, current_fns: int, current_bytes: int) -> tuple[list, list, list]:
    raw = subprocess.check_output(
        ["git", "-C", str(repo), "log", "--reverse", "--format=%H|%ct|%s"],
        text=True,
    ).splitlines()
    by_day = {}
    checkpoints = []
    milestones = []
    thresholds_f = [100, 500, 1000, 2000, 3000, 4000, 5000, 7500, 10000]
    thresholds_b = [10000, 50000, 100000, 150000, 250000, 500000]
    crossed_f = set()
    crossed_b = set()

    for idx, line in enumerate(raw):
        parts = line.split("|", 2)
        if len(parts) < 3:
            continue
        h, ct, subj = parts
        day = pacific_date(float(ct))
        fns, nbytes = count_symbols_at_commit(repo, h)
        if fns > 0:
            checkpoints.append({
                "idx": len(checkpoints) + 1,
                "date": day,
                "commit": h[:7],
                "subject": subj,
                "matched_functions": fns,
                "matched_bytes": nbytes,
            })
            prev = by_day.get(day)
            if prev is None or fns >= prev["matched_functions"]:
                by_day[day] = {
                    "date": day,
                    "commit": h[:7],
                    "matched_functions": fns,
                    "matched_bytes": nbytes,
                }
        if idx == 0 or any(k in subj.lower() for k in (
            "vc8 toolchain", "verified vector unit", "swarm tooling", ".rdata float"
        )):
            milestones.append({"date": day, "text": subj})
        for th in thresholds_f:
            if fns >= th and th not in crossed_f:
                crossed_f.add(th)
                milestones.append({"date": day, "text": f"{th:,} functions matched ({subj})."})
        for th in thresholds_b:
            if nbytes >= th and th not in crossed_b:
                crossed_b.add(th)
                milestones.append({"date": day, "text": f"{th // 1000:,} KB matched ({subj})."})

    if by_day:
        last_day = sorted(by_day)[-1]
        if current_fns > by_day[last_day]["matched_functions"]:
            by_day[last_day]["matched_functions"] = current_fns
            by_day[last_day]["matched_bytes"] = current_bytes

    days = [by_day[d] for d in sorted(by_day)]
    seen = set()
    dedup = []
    for e in reversed(milestones):
        key = (e["date"], e["text"])
        if key not in seen:
            seen.add(key)
            dedup.append(e)
    return days, checkpoints, sorted(dedup, key=lambda e: e["date"], reverse=True)


def region_name(va: int) -> str:
    if va < GAME_END:
        return REGION_ORDER[0]
    if va < ENGINE_END:
        return REGION_ORDER[1]
    return REGION_ORDER[2]


def build_data(repo: Path = DEFAULT_REPO) -> dict:
    report_path = repo / "build/pc/report.json"
    cands_path = repo / "build/pc/candidates.csv"
    objects_path = repo / "config/pc/objects.json"

    report = json.loads(report_path.read_text(encoding="utf-8"))
    objects = json.loads(objects_path.read_text(encoding="utf-8"))

    verified = {}
    for row in report.get("functions", []):
        if row.get("status") == "exact":
            verified[int(row["va"])] = row

    regions = {
        name: {
            "group": name, "functions": 0, "matched_f": 0,
            "code": 0, "matched_b": 0, "remaining_b": 0,
        }
        for name in REGION_ORDER
    }

    total_code = matched_code = 0
    total_fns = matched_fns = 0
    review_fns = review_code = 0
    gameplay_matched_b = gameplay_matched_f = 0
    engine_matched_b = engine_matched_f = 0
    named_matched_b = named_matched_f = 0
    difficulty_left = {k: {"functions": 0, "bytes": 0} for k in ("Easy", "Moderate", "Hard", "Very hard", "Review")}

    unmatched_for_bands = []
    work_buckets = {k: [] for k in ("Easy", "Moderate", "Hard", "Very hard", "Review")}

    with cands_path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            va = int(r["address"], 16)
            span = int(r["span"])
            lvl = r["level"]
            vrow = verified.get(va)

            if lvl == "Review" and vrow is None:
                review_fns += 1
                review_code += span
                difficulty_left["Review"]["functions"] += 1
                difficulty_left["Review"]["bytes"] += span
                work_buckets["Review"].append((
                    int(r["score"]), span, va, lvl, int(r["instructions"]),
                    r["evidence"], r["export"] or prototype_map.demangle_rtti(r["example_type"]),
                    r["review"],
                ))
                continue

            reg = regions[region_name(va)]
            if vrow is not None:
                size = int(vrow["size"])
                total_fns += 1
                total_code += size
                matched_fns += 1
                matched_code += size
                reg["functions"] += 1
                reg["matched_f"] += 1
                reg["code"] += size
                reg["matched_b"] += size
                if va < GAME_END:
                    gameplay_matched_f += 1
                    gameplay_matched_b += size
                elif va < ENGINE_END:
                    engine_matched_f += 1
                    engine_matched_b += size
                if prototype_map.is_named_source(vrow["source"]):
                    named_matched_f += 1
                    named_matched_b += size
            else:
                total_fns += 1
                total_code += span
                reg["functions"] += 1
                reg["code"] += span
                reg["remaining_b"] += span
                difficulty_left[lvl]["functions"] += 1
                difficulty_left[lvl]["bytes"] += span
                unmatched_for_bands.append((lvl, span))
                work_buckets[lvl].append((
                    int(r["score"]), span, va, lvl, int(r["instructions"]),
                    r["evidence"], r["export"] or prototype_map.demangle_rtti(r["example_type"]),
                    "",
                ))

    # Size bands for remaining decoded unmatched functions (Easy/Moderate/Hard/Very hard)
    lvl_keys = [("Easy", "easy"), ("Moderate", "moderate"), ("Hard", "hard"), ("Very hard", "very_hard")]
    bmap = []
    for lo, hi in BANDS:
        row = {
            "band": f"{lo}-{hi} B" if hi < 10**9 else f"over {lo - 1} B",
            "functions": 0, "bytes": 0,
            "easy": 0, "moderate": 0, "hard": 0, "very_hard": 0,
            "easy_f": 0, "moderate_f": 0, "hard_f": 0, "very_hard_f": 0,
        }
        for lvl, size in unmatched_for_bands:
            if not (lo <= size <= hi):
                continue
            row["functions"] += 1
            row["bytes"] += size
            k = dict(lvl_keys)[lvl]
            row[k] += size
            row[k + "_f"] += 1
        bmap.append(row)

    # Top prioritized work items per level (keeps dashboard HTML lean & fast)
    work_items = []
    for lvl in ("Easy", "Moderate", "Hard", "Very hard", "Review"):
        items = work_buckets[lvl]
        items.sort(key=lambda x: (x[0], not bool(x[6]), x[1], x[2]))
        cap = WORK_LIMIT_PER_LEVEL[lvl]
        for score, span, va, lv, insns, ev, hint, rev in items[:cap]:
            work_items.append({
                "level": lv,
                "addr": f"0x{va:08X}",
                "size": span,
                "insns": insns,
                "score": score,
                "ev": ev,
                "hint": hint or f"sub_{va:08X}",
                "review": rev,
            })

    days, checkpoints, milestones = collect_trend_and_log(repo, matched_fns, matched_code)
    per_day = []
    for i, d in enumerate(days):
        net_f = d["matched_functions"] - (days[i - 1]["matched_functions"] if i else 0)
        net_b = d["matched_bytes"] - (days[i - 1]["matched_bytes"] if i else 0)
        per_day.append({"date": d["date"], "net": net_f, "net_bytes": net_b})

    tok = collect_tokens(CACHE_DIR / "proto_tokens_cache.json", repo)
    head = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%h %s"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()
    rep_mtime = datetime.datetime.fromtimestamp(
        report_path.stat().st_mtime, ZoneInfo(PACIFIC)
    ).strftime("%Y-%m-%d %H:%M %Z")

    named_files = sum(1 for src in objects if prototype_map.is_named_source(src))

    return {
        "generated": rep_mtime,
        "head": head,
        "steam_build": report.get("steam_build", 19788432),
        "total": {
            "code": total_code,
            "matched_code": matched_code,
            "gameplay_matched_code": gameplay_matched_b,
            "gameplay_matched_fns": gameplay_matched_f,
            "engine_matched_code": engine_matched_b,
            "engine_matched_fns": engine_matched_f,
            "named_matched_code": named_matched_b,
            "named_matched_fns": named_matched_f,
            "functions": total_fns,
            "matched_functions": matched_fns,
            "source_files": len(objects),
            "named_files": named_files,
            "easy_left_fns": difficulty_left["Easy"]["functions"],
            "easy_left_bytes": difficulty_left["Easy"]["bytes"],
            "review_fns": review_fns,
            "review_code": review_code,
        },
        "difficulty_left": difficulty_left,
        "groups": [regions[name] for name in REGION_ORDER],
        "days": days,
        "checkpoints": checkpoints,
        "per_day": per_day,
        "map": bmap,
        "tokens": tok,
        "log": milestones,
        "items": work_items,
    }


def render_html(data: dict) -> str:
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    return TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", payload)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    ap.add_argument("-o", "--out", type=Path, default=HUB_ROOT / "site/prototype/dashboard/index.html")
    args = ap.parse_args()
    data = build_data(args.repo)
    html = render_html(data)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, args.out)
    t = data["total"]
    print(f"prototype dashboard: {args.out} ({len(html) // 1024} KB, {t['matched_functions']:,}/{t['functions']:,} matched)")


if __name__ == "__main__":
    main()
