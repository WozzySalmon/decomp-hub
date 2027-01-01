#!/usr/bin/env python3
"""Build and publish the WozzySalmon Decomp Hub to GitHub Pages (gh-pages branch).

Usage:
  scripts/publish.py                 # Build and push to gh-pages if inputs changed
  scripts/publish.py --force         # Build and push even if inputs haven't changed
  scripts/publish.py --no-push       # Build site/ locally without touching git/remote
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HUB_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB_ROOT / "scripts"))
import chromehounds_dashboard  # noqa: E402
import chromehounds_map  # noqa: E402
import prototype_dashboard  # noqa: E402
import prototype_map  # noqa: E402
import rlh_dashboard  # noqa: E402

PACIFIC = "America/Los_Angeles"
CACHE_DIR = HUB_ROOT / ".cache"
FINGERPRINT_FILE = CACHE_DIR / "last_published.json"
LOCK_FILE = CACHE_DIR / "publish.lock"
SITE_DIR = HUB_ROOT / "site"
WORKTREE_DIR = HUB_ROOT / ".gh-pages"
HUB_TEMPLATE = HUB_ROOT / "templates/hub.html"

PROJECTS = [
    {
        "slug": "nicktoons-unite",
        "name": "Nicktoons Unite!",
        "platform": "GameCube",
        "serial": "GNOE78",
        "compiler": "SN ProDG (GCC 2.95)",
        "description": "Matching C++ decompilation of Nicktoons Unite! (game + Toshi engine).",
        "repo_slug": "WozzySalmon/Nicktoons-Unite-Decomp",
        "repo_url": "https://github.com/WozzySalmon/Nicktoons-Unite-Decomp",
        "repo_dir": Path("/root/projects/Nicktoons_Unite_Decomp"),
        "dashboard_html": Path("/root/projects/nu-dashboard/site/index.html"),
        "map_html": Path("/root/projects/Nicktoons_Unite_Decomp/build/GNOE78/progress.html"),
        "kind": "objdiff",
    },
    {
        "slug": "nicktoons-bfvi",
        "name": "Nicktoons: Battle for Volcano Island",
        "platform": "GameCube",
        "serial": "GU6E78",
        "compiler": "SN ProDG (GCC 2.95)",
        "description": "Matching C++ decompilation of Nicktoons: Battle for Volcano Island (game + Toshi engine).",
        "repo_slug": "WozzySalmon/Nicktoons-BFVI-Decomp",
        "repo_url": "https://github.com/WozzySalmon/Nicktoons-BFVI-Decomp",
        "repo_dir": Path("/root/projects/Nicktoons_BFVI_Decomp"),
        "dashboard_html": Path("/root/projects/bfvi-dashboard/site/index.html"),
        "map_html": Path("/root/projects/Nicktoons_BFVI_Decomp/build/GU6E78/progress.html"),
        "kind": "objdiff",
    },
    {
        "slug": "rlh",
        "name": "Run Like Hell",
        "platform": "PlayStation 2",
        "serial": "SLUS-20037",
        "compiler": "SN EE GCC 2.9",
        "description": "Matching C/C++ decompilation of Run Like Hell (retail SLUS_200.37 SHA-1 verified).",
        "repo_slug": "WozzySalmon/rlh-decomp",
        "repo_url": "https://github.com/WozzySalmon/rlh-decomp",
        "repo_dir": Path("/root/projects/rlh/rlh-decomp"),
        "status_tsv": Path("/root/projects/rlh/rlh-decomp/build/status.tsv"),
        "map_html": Path("/root/projects/rlh/rlh-decomp/build/progress.html"),
        "kind": "rlh",
    },
    {
        "slug": "chromehounds",
        "name": "Chromehounds",
        "platform": "Xbox 360",
        "serial": "534507D4",
        "compiler": "MSVC 14.00.2558 (XDK 2638)",
        "description": "Matching C/C++ decompilation of Chromehounds (FromSoftware / Sega; game code + Lua 5.0.2 + zlib).",
        "repo_slug": "",
        "repo_url": "",
        "repo_dir": Path("/root/projects/chromehounds-decomp"),
        "report_json": Path("/root/projects/chromehounds-decomp/build/534507D4/report.json"),
        "splits_txt": Path("/root/projects/chromehounds-decomp/config/534507D4/splits.txt"),
        "kind": "chromehounds",
    },
    {
        "slug": "prototype",
        "name": "Prototype",
        "platform": "PC (Win32)",
        "serial": "Steam 19788432",
        "compiler": "MSVC 14.00.50727.762 (VC++ 2005 SP1)",
        "description": "Matching C++03 decompilation of Prototype (Radical Entertainment; prototypeenginef.dll gameplay, Pure3D & Scaleform).",
        "repo_slug": "",
        "repo_url": "",
        "repo_dir": Path("/root/projects/decomps/prototype_one"),
        "report_json": Path("/root/projects/decomps/prototype_one/build/pc/report.json"),
        "candidates_csv": Path("/root/projects/decomps/prototype_one/build/pc/candidates.csv"),
        "objects_json": Path("/root/projects/decomps/prototype_one/config/pc/objects.json"),
        "kind": "prototype",
    },
]

HUB_BAR_CSS = """<style id="hub-bar-style">
.hub-bar {
  display: flex; align-items: center; justify-content: space-between;
  flex-wrap: wrap; gap: 10px;
  padding: 8px 18px;
  background: #ffffff; color: #191919;
  border-bottom: 1px solid rgba(11,11,11,0.12);
  font: 13px/1.3 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
}
.hub-bar.hub-bar--map { margin: -20px -16px 20px -16px; }
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) .hub-bar {
    background: #14171d; color: #e6edf3;
    border-bottom-color: rgba(255,255,255,0.12);
  }
}
:root[data-theme="dark"] .hub-bar {
  background: #14171d; color: #e6edf3;
  border-bottom-color: rgba(255,255,255,0.12);
}
:root[data-theme="light"] .hub-bar {
  background: #ffffff; color: #191919;
  border-bottom-color: rgba(11,11,11,0.12);
}
.hub-bar-left, .hub-bar-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.hub-bar a {
  color: inherit; text-decoration: none; opacity: 0.82;
  padding: 3px 8px; border-radius: 6px; font-weight: 500;
}
.hub-bar a:hover { opacity: 1; background: rgba(128,128,128,0.14); }
.hub-bar a.hub-active {
  opacity: 1; font-weight: 600;
  background: rgba(51,140,237,0.16); color: #257de0;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) .hub-bar a.hub-active { color: #58a6ff; }
}
:root[data-theme="dark"] .hub-bar a.hub-active { color: #58a6ff; }
.hub-bar .hub-sep { opacity: 0.35; }
.hub-bar .hub-title { font-weight: 650; }
:root.embedded .hub-bar { display: none; }
</style>"""


def make_hub_bar(proj: dict, active: str) -> str:
    cls = "hub-bar hub-bar--map" if active == "map" else "hub-bar"
    dash_cls = ' class="hub-active"' if active == "dashboard" else ""
    map_cls = ' class="hub-active"' if active == "map" else ""
    repo_link = (
        f'<a href="{proj["repo_url"]}" target="_blank" rel="noopener">GitHub Repo ↗</a>'
        if proj.get("repo_url")
        else ""
    )
    return (
        f'<div class="{cls}">'
        f'<div class="hub-bar-left">'
        f'<a href="../../">← Decomp Hub</a>'
        f'<span class="hub-sep">/</span>'
        f'<span class="hub-title">{proj["name"]}</span>'
        f'</div>'
        f'<div class="hub-bar-right">'
        f'<a href="../dashboard/"{dash_cls}>Stats Dashboard</a>'
        f'<a href="../map/"{map_cls}>Function Map</a>'
        f'{repo_link}'
        f'</div>'
        f'</div>'
    )


def inject_hub_bar(html: str, proj: dict, active: str) -> str:
    bar = make_hub_bar(proj, active)
    if "</head>" in html:
        html = html.replace("</head>", HUB_BAR_CSS + "\n</head>", 1)
    if "<body>" in html:
        html = html.replace("<body>", "<body>\n" + bar, 1)
    else:
        html = re.sub(r"(<body\b[^>]*>)", r"\1\n" + bar, html, count=1)
    return html


def extract_dashboard_json(html: str) -> dict:
    m = re.search(r"const D = (\{.*?\});\n", html)
    if not m:
        raise ValueError("Could not find embedded dashboard JSON")
    return json.loads(m.group(1).replace("<\\/", "</"))


def file_sig(path: Path) -> str:
    if not path.is_file():
        return "missing"
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def git_head(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()


def compute_fingerprint() -> str:
    parts = {}
    for p in PROJECTS:
        parts[f"{p['slug']}:head"] = git_head(p["repo_dir"])
        if p["kind"] == "objdiff":
            parts[f"{p['slug']}:map"] = file_sig(p["map_html"])
            parts[f"{p['slug']}:dash"] = file_sig(p["dashboard_html"])
        elif p["kind"] == "rlh":
            parts[f"{p['slug']}:map"] = file_sig(p["map_html"])
            parts[f"{p['slug']}:tsv"] = file_sig(p["status_tsv"])
        elif p["kind"] == "chromehounds":
            parts[f"{p['slug']}:report"] = file_sig(p["report_json"])
            parts[f"{p['slug']}:splits"] = file_sig(p["splits_txt"])
        elif p["kind"] == "prototype":
            parts[f"{p['slug']}:report"] = file_sig(p["report_json"])
            parts[f"{p['slug']}:candidates"] = file_sig(p["candidates_csv"])
            parts[f"{p['slug']}:objects"] = file_sig(p["objects_json"])
    for local in [
        HUB_TEMPLATE,
        HUB_ROOT / "templates/rlh_dashboard.html",
        HUB_ROOT / "templates/chromehounds_dashboard.html",
        HUB_ROOT / "templates/prototype_dashboard.html",
        HUB_ROOT / "scripts/publish.py",
        HUB_ROOT / "scripts/rlh_dashboard.py",
        HUB_ROOT / "scripts/chromehounds_dashboard.py",
        HUB_ROOT / "scripts/chromehounds_map.py",
        HUB_ROOT / "scripts/prototype_dashboard.py",
        HUB_ROOT / "scripts/prototype_map.py",
    ]:
        parts[f"hub:{local.name}"] = file_sig(local)
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def build_site(out_dir: Path) -> list[dict]:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    cards = []
    for p in PROJECTS:
        slug_dir = out_dir / p["slug"]
        dash_dir = slug_dir / "dashboard"
        map_dir = slug_dir / "map"
        dash_dir.mkdir(parents=True, exist_ok=True)
        map_dir.mkdir(parents=True, exist_ok=True)

        # Function map
        if p["kind"] == "chromehounds":
            map_html = chromehounds_map.render_html(p["repo_dir"])
        elif p["kind"] == "prototype":
            map_html = prototype_map.render_html(p["repo_dir"])
        else:
            map_html = p["map_html"].read_text(encoding="utf-8")
        (map_dir / "index.html").write_text(inject_hub_bar(map_html, p, "map"), encoding="utf-8")

        if p["kind"] == "objdiff":
            raw_dash = p["dashboard_html"].read_text(encoding="utf-8")
            d = extract_dashboard_json(raw_dash)
            (dash_dir / "index.html").write_text(inject_hub_bar(raw_dash, p, "dashboard"), encoding="utf-8")
            t = d["total"]
            pct_code = (100.0 * t["matched_code"] / t["code"]) if t["code"] else 0.0
            badge = "100% matched" if t["matched_functions"] == t["functions"] else (
                "99.9%+ matched" if pct_code >= 99.9 else ""
            )
            gen = d.get("generated", "")
            cards.append({
                "slug": p["slug"],
                "name": p["name"],
                "platform": p["platform"],
                "serial": p["serial"],
                "compiler": p["compiler"],
                "description": p["description"],
                "repo_slug": p["repo_slug"],
                "repo_url": p["repo_url"],
                "badge": badge,
                "matched_code": int(t["matched_code"]),
                "primary_code": int(t["complete_code"]),
                "total_code": int(t["code"]),
                "matched_functions": int(t["matched_functions"]),
                "total_functions": int(t["functions"]),
                "meter_title": "Blue: finished linked files. Teal: matched functions in unfinished files.",
                "extra_label": "Files linked",
                "extra_value": f"{t['complete_units']:,} / {t['units']:,}",
                "extra_sub": f"{100.0 * t['complete_code'] / max(1, t['code']):.1f}% code linked",
                "generated": gen,
                "generated_short": gen.split(" ")[0] if gen else "",
                "head": d.get("head", ""),
            })
        elif p["kind"] == "rlh":
            d = rlh_dashboard.build_data(p["repo_dir"])
            raw_dash = rlh_dashboard.render_html(d)
            (dash_dir / "index.html").write_text(inject_hub_bar(raw_dash, p, "dashboard"), encoding="utf-8")
            t = d["total"]
            gen = d.get("generated", "")
            cards.append({
                "slug": p["slug"],
                "name": p["name"],
                "platform": p["platform"],
                "serial": p["serial"],
                "compiler": p["compiler"],
                "description": p["description"],
                "repo_slug": p["repo_slug"],
                "repo_url": p["repo_url"],
                "badge": "Retail SHA-1 verified",
                "matched_code": int(t["matched_b"]),
                "primary_code": int(t["match_b"]),
                "total_code": int(t["code_b"]),
                "matched_functions": int(t["matched_f"]),
                "total_functions": int(t["code_f"]),
                "meter_title": "Blue: plain C matches. Teal: forced matches.",
                "extra_label": "Remaining",
                "extra_value": f"{t['unchecked_f']} functions",
                "extra_sub": f"{t['remaining_words']} instructions off · {t['forced_f']} forced",
                "generated": gen,
                "generated_short": gen.split(" ")[0] if gen else "",
                "head": d.get("head", ""),
            })
        elif p["kind"] == "chromehounds":
            d = chromehounds_dashboard.build_data(p["repo_dir"])
            raw_dash = chromehounds_dashboard.render_html(d)
            (dash_dir / "index.html").write_text(inject_hub_bar(raw_dash, p, "dashboard"), encoding="utf-8")
            t = d["total"]
            gen = d.get("generated", "")
            cards.append({
                "slug": p["slug"],
                "name": p["name"],
                "platform": p["platform"],
                "serial": p["serial"],
                "compiler": p["compiler"],
                "description": p["description"],
                "repo_slug": p["repo_slug"],
                "repo_url": p["repo_url"],
                "badge": "Active WIP",
                "matched_code": int(t["matched_code"]),
                "primary_code": int(t["hand_lib_matched_code"]),
                "total_code": int(t["code"]),
                "matched_functions": int(t["matched_functions"]),
                "total_functions": int(t["functions"]),
                "meter_title": "Blue: hand-written ch/ + Lua/zlib. Teal: auto-decomp, classgen & message maps.",
                "extra_label": "Hand-written (ch/)",
                "extra_value": f"{t['hand_matched_fns']:,} / {t['hand_total_fns']:,}",
                "extra_sub": f"{t['unsplit_fns']:,} unsplit functions left",
                "generated": gen,
                "generated_short": gen.split(" ")[0] if gen else "",
                "head": d.get("head", ""),
            })
        elif p["kind"] == "prototype":
            d = prototype_dashboard.build_data(p["repo_dir"])
            raw_dash = prototype_dashboard.render_html(d)
            (dash_dir / "index.html").write_text(inject_hub_bar(raw_dash, p, "dashboard"), encoding="utf-8")
            t = d["total"]
            gen = d.get("generated", "")
            cards.append({
                "slug": p["slug"],
                "name": p["name"],
                "platform": p["platform"],
                "serial": p["serial"],
                "compiler": p["compiler"],
                "description": p["description"],
                "repo_slug": p["repo_slug"],
                "repo_url": p["repo_url"],
                "badge": "Active WIP",
                "matched_code": int(t["matched_code"]),
                "primary_code": int(t["gameplay_matched_code"]),
                "total_code": int(t["code"]),
                "matched_functions": int(t["matched_functions"]),
                "total_functions": int(t["functions"]),
                "meter_title": "Blue: gameplay (proto/ + math/). Teal: Engine / Pure3D / Scaleform.",
                "extra_label": "Source files",
                "extra_value": f"{t['source_files']:,} files",
                "extra_sub": f"{t['gameplay_matched_fns']:,} gameplay · {t['engine_matched_fns']:,} engine",
                "generated": gen,
                "generated_short": gen.split(" ")[0] if gen else "",
                "head": d.get("head", ""),
            })

    now = datetime.datetime.now(ZoneInfo(PACIFIC))
    hub_data = {
        "published": now.strftime("%Y-%m-%d %H:%M %Z"),
        "published_short": now.strftime("%Y-%m-%d"),
        "published_tz": now.strftime("%H:%M %Z"),
        "projects": cards,
    }
    hub_html = HUB_TEMPLATE.read_text(encoding="utf-8").replace(
        "/*DATA*/null", json.dumps(hub_data, default=str).replace("</", "<\\/")
    )
    (out_dir / "index.html").write_text(hub_html, encoding="utf-8")
    return cards


def ensure_gh_pages_worktree() -> None:
    if (WORKTREE_DIR / ".git").exists():
        return
    # Check if gh-pages branch already exists locally or on origin
    has_local = subprocess.run(
        ["git", "-C", str(HUB_ROOT), "show-ref", "--verify", "--quiet", "refs/heads/gh-pages"]
    ).returncode == 0
    has_remote = subprocess.run(
        ["git", "-C", str(HUB_ROOT), "show-ref", "--verify", "--quiet", "refs/remotes/origin/gh-pages"]
    ).returncode == 0
    if has_local:
        subprocess.run(["git", "-C", str(HUB_ROOT), "worktree", "add", str(WORKTREE_DIR), "gh-pages"], check=True)
    elif has_remote:
        subprocess.run(
            ["git", "-C", str(HUB_ROOT), "worktree", "add", "-b", "gh-pages", str(WORKTREE_DIR), "origin/gh-pages"],
            check=True,
        )
    else:
        subprocess.run(
            ["git", "-C", str(HUB_ROOT), "worktree", "add", "--orphan", "-b", "gh-pages", str(WORKTREE_DIR)],
            check=True,
        )


def sync_and_push(cards: list[dict]) -> bool:
    ensure_gh_pages_worktree()
    # Clean old files in worktree except .git
    for item in WORKTREE_DIR.iterdir():
        if item.name == ".git":
            continue
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()
    # Copy new site files into worktree
    for item in SITE_DIR.iterdir():
        dst = WORKTREE_DIR / item.name
        if item.is_dir():
            shutil.copytree(item, dst)
        else:
            shutil.copy2(item, dst)

    subprocess.run(["git", "-C", str(WORKTREE_DIR), "add", "-A"], check=True)
    status = subprocess.run(
        ["git", "-C", str(WORKTREE_DIR), "status", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    if not status:
        print("gh-pages worktree already up to date.")
        return False

    summary = ", ".join(
        f"{c['slug']} {100.0 * c['matched_code'] / max(1, c['total_code']):.2f}%"
        for c in cards
    )
    subprocess.run(
        ["git", "-C", str(WORKTREE_DIR), "commit", "-m", f"Publish hub ({summary})"],
        check=True,
    )
    subprocess.run(["git", "-C", str(WORKTREE_DIR), "push", "-u", "origin", "gh-pages"], check=True)
    print(f"Published to gh-pages: {summary}")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true", help="Rebuild and push even if inputs did not change")
    ap.add_argument("--no-push", action="store_true", help="Only build site/ locally without pushing to gh-pages")
    args = ap.parse_args()

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(LOCK_FILE, "w")
    fcntl.flock(lock, fcntl.LOCK_EX)

    fp = compute_fingerprint()
    prev = json.loads(FINGERPRINT_FILE.read_text()).get("fingerprint") if FINGERPRINT_FILE.exists() else None
    if not args.force and not args.no_push and fp == prev:
        print("No input changes since last publish.")
        return

    cards = build_site(SITE_DIR)
    for c in cards:
        p = 100.0 * c["matched_code"] / max(1, c["total_code"])
        print(f"  {c['name']}: {p:.2f}% ({c['matched_functions']:,}/{c['total_functions']:,} fns)")

    if args.no_push:
        print(f"Built locally at {SITE_DIR}")
        return

    sync_and_push(cards)
    FINGERPRINT_FILE.write_text(json.dumps({"fingerprint": fp}))


if __name__ == "__main__":
    main()
