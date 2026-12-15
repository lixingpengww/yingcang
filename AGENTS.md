# AGENTS.md — AI Agent Guide for YingCang (映仓)

This repository is **YingCang (`movie-web`)**, a lightweight self-hosted home cinema search, watchlist, and NAS download workbench built with Python 3.13 / Flask + Vanilla JS, paired with OpenList, PanSou, and optional qBittorrent.

## When a user asks you to deploy this project
Read **[`AI_DEPLOY.md`](./AI_DEPLOY.md)** in full before running any commands. It contains:
1. A non-destructive **hardware & environment probe** (CPU arch, RAM, disk, Docker/Compose, OpenList/qBittorrent detection, proxy check).
2. A **hardware profile matrix** (1 GB ARM router vs 2–4 GB NAS vs ≥8 GB host) for auto-tuning `mem_limit`, `GOMEMLIMIT`, `CONCURRENCY`, and `CHANNELS`.
3. The exact **configuration schemas** (`data/config.json`, `pansou.env`, `compose.yaml`) and **post-deploy verification checks**.

## Hard Safety Rules for AI Agents
- **Never** modify host default routes, firewall WAN exposure, or existing OpenList/qBittorrent configs without explicit user confirmation and a timestamped backup.
- **Never** commit, echo, or log real `password_hash`, `session_secret`, `openlist_token`, `pansou_password`, `AUTH_JWT_SECRET`, cloud cookies (`__puus`, `BDUSS`, `STOKEN`, `UID`/`CID`/`SEID`), or proxy subscription URLs.
- Always enforce `chmod 600` on `data/config.json`, `pansou.env`, and `secrets/*`.
- Before restarting/rebuilding an existing deployment, check `data/jobs.json` for jobs in `preparing`, `saving`, or `export_preparing` without a `task_id` so active transfers are never interrupted.

## Development & Testing
```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
node --check static/app.js
```
All backend logic lives in root-level `.py` modules (`app.py`, `services.py`, `media.py`, `studio.py`, `p115.py`, `baidu.py`, `torrents.py`, `indexers.py`, `extra_sources.py`, `scheduling.py`); frontend is zero-build (`templates/index.html`, `static/app.js`, `static/style.css`).
