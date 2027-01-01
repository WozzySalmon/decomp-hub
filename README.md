# WozzySalmon Decompilation Hub

Static GitHub Pages hub hosting live stats dashboards and interactive function progress maps for WozzySalmon's matching decompilation projects:

- **Nicktoons Unite!** (`GameCube · GNOE78`) — [WozzySalmon/Nicktoons-Unite-Decomp](https://github.com/WozzySalmon/Nicktoons-Unite-Decomp)
- **Nicktoons: Battle for Volcano Island** (`GameCube · GU6E78`) — [WozzySalmon/Nicktoons-BFVI-Decomp](https://github.com/WozzySalmon/Nicktoons-BFVI-Decomp)
- **Run Like Hell** (`PlayStation 2 · SLUS-20037`) — [WozzySalmon/rlh-decomp](https://github.com/WozzySalmon/rlh-decomp)
- **Chromehounds** (`Xbox 360 · 534507D4`) — private repo (progress dashboard & function map published without repo link)
- **Prototype** (`PC (Win32) · Steam 19788432`) — private repo (progress dashboard & function map published without repo link)

**Live site:** https://wozzysalmon.github.io/decomp-hub/

## How it works

Because generating match reports requires original disc binaries and proprietary console compilers, the HTML maps and dashboards are built locally on `pi` and published to the `gh-pages` branch:

- `scripts/rlh_dashboard.py` — builds the Run Like Hell stats dashboard from `build/status.tsv`, git history of `research/status.md`, `HANDOFF.md` milestones, and local Claude Code transcripts.
- `scripts/publish.py` — gathers the dashboards and function maps for all three projects, adds a shared top navigation bar, generates the hub landing page (`index.html`), and pushes to `gh-pages` when inputs change.
- `scripts/install_timer.sh` — installs a 15-minute systemd timer on `pi` (`decomp-hub-publish.timer`) so updates publish automatically without exceeding GitHub Pages deploy rate limits.
