#!/usr/bin/env python3
"""Build the Run Like Hell (PS2) stats dashboard (one self-contained HTML page).

Reads /root/projects/rlh/rlh-decomp/build/status.tsv, git history of
research/status.md, HANDOFF.md milestones, and Claude Code transcripts for RLH.
"""
import argparse
import collections
import csv
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HUB_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RLH_REPO = Path(os.environ.get("RLH_REPO", "/root/projects/rlh/rlh-decomp"))
TEMPLATE = HUB_ROOT / "templates/rlh_dashboard.html"
CACHE_DIR = HUB_ROOT / ".cache"
PACIFIC = "America/Los_Angeles"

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


def pacific_date(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, ZoneInfo(PACIFIC)).date().isoformat()


def family(model: str) -> str:
    m = (model or "").lower()
    if "claude" in m:
        return "Claude"
    if "free" in m:
        return "Free models"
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


def collect_tokens(cache_path: Path) -> list:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    claude_root = Path.home() / ".claude/projects"
    dirs = [
        claude_root / "-root-projects-rlh-decomp",
        claude_root / "-root-projects-rlh-rlh-decomp",
    ]
    files = []
    for d in dirs:
        if d.is_dir():
            files.extend(d.rglob("*.jsonl"))
    seen = set()
    total = {}
    for p in files:
        key = str(p)
        seen.add(key)
        st = p.stat()
        sig = [st.st_mtime, st.st_size]
        if key not in cache or cache[key]["sig"] != sig:
            cache[key] = {"sig": sig, "data": scan_claude(p)}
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


def parse_status_md(text: str) -> dict | None:
    """Parse summary counts from a historical research/status.md table."""
    rec = {
        "match_f": 0, "match_b": 0,
        "forced_f": 0, "forced_b": 0,
        "proven_f": 0, "proven_b": 0,
        "inside_f": 0, "inside_b": 0,
        "total_f": 0, "total_b": 0,
    }
    found_total = False
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        parts = [c.strip().strip("*") for c in line.strip().strip("|").split("|")]
        if len(parts) < 5:
            continue
        label = parts[0].lower()
        try:
            fns = int(parts[1].replace(",", ""))
            b = int(parts[3].replace(",", ""))
        except ValueError:
            continue
        if label.startswith("matches the original byte for byte"):
            rec["match_f"], rec["match_b"] = fns, b
        elif label.startswith("matches byte for byte only with a compiler trick"):
            rec["forced_f"], rec["forced_b"] = fns, b
        elif label.startswith("proven on every path"):
            rec["proven_f"], rec["proven_b"] = fns, b
        elif label.startswith("no file of its own"):
            rec["inside_f"], rec["inside_b"] = fns, b
        elif label.startswith("all the game's functions"):
            rec["total_f"], rec["total_b"] = fns, b
            found_total = True
    if not found_total:
        return None
    rec["matched_f"] = rec["match_f"] + rec["forced_f"]
    rec["matched_b"] = rec["match_b"] + rec["forced_b"]
    rec["code_f"] = rec["total_f"] - rec["inside_f"]
    rec["code_b"] = rec["total_b"] - rec["inside_b"]
    return rec


def collect_trend(repo: Path) -> list:
    """Build day-by-day progress from git history of research/status.md."""
    raw = subprocess.check_output(
        ["git", "-C", str(repo), "log", "--reverse", "--format=%H|%ct", "--", "research/status.md"],
        text=True,
    ).splitlines()
    by_day = {}
    for line in raw:
        if "|" not in line:
            continue
        h, ct = line.split("|", 1)
        day = pacific_date(float(ct))
        try:
            txt = subprocess.check_output(
                ["git", "-C", str(repo), "show", f"{h}:research/status.md"],
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError:
            continue
        parsed = parse_status_md(txt)
        if parsed:
            by_day[day] = {"date": day, "commit": h[:9], **parsed}
    return [by_day[d] for d in sorted(by_day)]


def collect_milestones(repo: Path, days: list) -> list:
    out = []
    handoff = repo / "HANDOFF.md"
    if handoff.is_file():
        for line in handoff.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*(.+?)\s*\|$", line)
            if m:
                out.append({"date": m.group(1), "text": m.group(2)})
    prev = None
    for d in days:
        pct = 100.0 * d["matched_b"] / d["code_b"] if d["code_b"] else 0.0
        if prev is not None:
            ppct = 100.0 * prev["matched_b"] / prev["code_b"] if prev["code_b"] else 0.0
            for step in range(20, 100, 10):
                if ppct < step <= pct:
                    out.append({"date": d["date"], "text": f"{step}% of game code bytes match byte for byte."})
        prev = d
    return sorted(out, key=lambda e: e["date"], reverse=True)


def scan_src_flags(repo: Path) -> tuple[int, int]:
    """Count plain-C matches built as C++ (BUILT_AS_CXX) and soft nudges."""
    cxx_count = 0
    soft_count = 0
    src_dir = repo / "src"
    if not src_dir.is_dir():
        return 0, 0
    cxx_re = re.compile(r"^#define BUILT_AS_CXX\b", re.M)
    soft_re = re.compile(r"\bnudge\b", re.I)
    for p in src_dir.glob("*.c"):
        try:
            txt = p.read_text(errors="replace")
        except OSError:
            continue
        if cxx_re.search(txt):
            cxx_count += 1
        if soft_re.search(txt):
            soft_count += 1
    return cxx_count, soft_count


def build_data(repo: Path = DEFAULT_RLH_REPO) -> dict:
    tsv_path = repo / "build/status.tsv"
    if not tsv_path.is_file():
        raise FileNotFoundError(f"Missing {tsv_path}")

    rows = []
    with tsv_path.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            rows.append({
                "address": r["address"],
                "name": r["name"],
                "bytes": int(r["bytes"] or 0),
                "state": r["state"],
                "file": r.get("file") or "",
                "words_differ": int(r["words_differ"]) if (r.get("words_differ") or "").strip() != "" else None,
                "instructions": int(r.get("instructions") or 0),
                "ran": int(r.get("ran") or 0),
                "branches": int(r.get("branches") or 0),
                "both_ways": int(r.get("both_ways") or 0),
                "cited": bool((r.get("cited") or "").strip()),
                "part": r.get("part") or "(not in the notes)",
            })

    by_state = collections.defaultdict(list)
    for r in rows:
        by_state[r["state"]].append(r)

    def cnt(states):
        items = [r for s in states for r in by_state[s]]
        return len(items), sum(r["bytes"] for r in items)

    match_f, match_b = cnt(["match"])
    forced_f, forced_b = cnt(["match-forced"])
    rep_all_f, rep_all_b = cnt(["replays-all"])
    rep_part_f, rep_part_b = cnt(["replays-part"])
    unch_f, unch_b = cnt(["unchecked"])
    inside_f, inside_b = cnt(["inside"])
    miss_f, miss_b = cnt(["missing"])

    total_all_f = len(rows)
    total_all_b = sum(r["bytes"] for r in rows)
    # In-scope C/C++ functions (excluding the 6 'inside' entries like jump-table cases and crt0 entry)
    code_f = total_all_f - inside_f
    code_b = total_all_b - inside_b
    matched_f = match_f + forced_f
    matched_b = match_b + forced_b
    proven_f = matched_f + rep_all_f
    proven_b = matched_b + rep_all_b
    remaining_words = sum(r["words_differ"] or 0 for r in by_state["unchecked"])

    cxx_count, soft_count = scan_src_flags(repo)

    # Breakdown by part
    parts_map = collections.defaultdict(list)
    for r in rows:
        parts_map[r["part"]].append(r)
    parts = []
    for pname in sorted(parts_map.keys(), key=lambda k: -sum(x["bytes"] for x in parts_map[k])):
        some = parts_map[pname]
        pm = sum(x["bytes"] for x in some if x["state"] == "match")
        pf = sum(x["bytes"] for x in some if x["state"] == "match-forced")
        pr = sum(x["bytes"] for x in some if x["state"] in ("replays-all", "replays-part", "unchecked", "missing"))
        pi = sum(x["bytes"] for x in some if x["state"] == "inside")
        parts.append({
            "part": pname,
            "functions": len(some),
            "bytes": sum(x["bytes"] for x in some),
            "match_b": pm,
            "forced_b": pf,
            "remaining_b": pr,
            "inside_b": pi,
            "match_f": sum(1 for x in some if x["state"] == "match"),
            "forced_f": sum(1 for x in some if x["state"] == "match-forced"),
            "remaining_f": sum(1 for x in some if x["state"] in ("replays-all", "replays-part", "unchecked", "missing")),
            "inside_f": sum(1 for x in some if x["state"] == "inside"),
        })

    # Size bands across all functions
    bmap = []
    for lo, hi in BANDS:
        row = {
            "band": f"{lo}-{hi} B" if hi < 10**9 else f"over {lo - 1} B",
            "functions": 0, "bytes": 0,
            "match": 0, "forced": 0, "remaining": 0, "inside": 0,
            "match_f": 0, "forced_f": 0, "remaining_f": 0, "inside_f": 0,
        }
        for r in rows:
            sz = r["bytes"]
            if not (lo <= sz <= hi):
                continue
            row["functions"] += 1
            row["bytes"] += sz
            st = r["state"]
            if st == "match":
                k = "match"
            elif st == "match-forced":
                k = "forced"
            elif st == "inside":
                k = "inside"
            else:
                k = "remaining"
            row[k] += sz
            row[k + "_f"] += 1
        bmap.append(row)

    days = collect_trend(repo)
    per_day = []
    for i, d in enumerate(days):
        net_b = d["matched_b"] - (days[i - 1]["matched_b"] if i else 0)
        net_f = d["matched_f"] - (days[i - 1]["matched_f"] if i else 0)
        per_day.append({"date": d["date"], "net_b": net_b, "net_f": net_f})

    tok = collect_tokens(CACHE_DIR / "rlh_tokens_cache.json")
    head = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%h %s"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()
    tsv_mtime = datetime.datetime.fromtimestamp(
        tsv_path.stat().st_mtime, ZoneInfo(PACIFIC)
    ).strftime("%Y-%m-%d %H:%M %Z")

    # Compact function rows for the explorer/work table
    # Sort so non-match functions appear first, then by size descending
    state_prio = {"unchecked": 0, "replays-part": 1, "missing": 2, "match-forced": 3, "inside": 4, "replays-all": 5, "match": 6}
    work_rows = sorted(
        rows,
        key=lambda r: (state_prio.get(r["state"], 9), -(r["words_differ"] or 0), -r["bytes"], r["name"]),
    )

    return {
        "generated": tsv_mtime,
        "head": head,
        "total": {
            "code_f": code_f,
            "code_b": code_b,
            "all_f": total_all_f,
            "all_b": total_all_b,
            "matched_f": matched_f,
            "matched_b": matched_b,
            "match_f": match_f,
            "match_b": match_b,
            "forced_f": forced_f,
            "forced_b": forced_b,
            "proven_f": proven_f,
            "proven_b": proven_b,
            "unchecked_f": unch_f,
            "unchecked_b": unch_b,
            "replays_part_f": rep_part_f,
            "replays_part_b": rep_part_b,
            "inside_f": inside_f,
            "inside_b": inside_b,
            "missing_f": miss_f,
            "missing_b": miss_b,
            "remaining_words": remaining_words,
            "cxx_count": cxx_count,
            "soft_count": soft_count,
        },
        "days": days,
        "per_day": per_day,
        "parts": parts,
        "map": bmap,
        "tokens": tok,
        "log": collect_milestones(repo, days),
        "items": [
            {
                "addr": r["address"],
                "name": r["name"],
                "bytes": r["bytes"],
                "state": r["state"],
                "part": r["part"],
                "file": r["file"],
                "wd": r["words_differ"],
                "cited": r["cited"],
            }
            for r in work_rows
        ],
    }


def render_html(data: dict) -> str:
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    return TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", payload)


def generate(out_path: Path, repo: Path = DEFAULT_RLH_REPO) -> dict:
    data = build_data(repo)
    html = render_html(data)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, out_path)
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=DEFAULT_RLH_REPO)
    ap.add_argument("-o", "--out", type=Path, default=HUB_ROOT / "site/rlh/dashboard/index.html")
    args = ap.parse_args()
    data = generate(args.out, args.repo)
    print(f"rlh dashboard: {args.out} ({args.out.stat().st_size // 1024} KB, {data['total']['matched_f']}/{data['total']['code_f']} matched)")


if __name__ == "__main__":
    main()
