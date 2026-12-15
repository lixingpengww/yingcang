#!/usr/bin/env python3
"""Automated public-repository privacy & secret leak gate (runs in CI and locally)."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", "data", "secrets", "search-cache", "torrent-cache", ".venv", "venv"}
SKIP_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".ico", ".svg", ".sqlite3", ".db", ".zip", ".pyc"}
ALLOWED_EMAIL_DOMAINS = {"users.noreply.github.com", "example.com", "example.org", "pan.baidu.com", "115cdn.com", "img9.doubanio.com", "tracker.example", "tracker.invalid"}

RULES = [
    ("private_tailscale_ip", re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+\b")),
    ("windows_user_path", re.compile(r"[A-Za-z]:\\Users\\(?!yourname|example)[A-Za-z0-9._-]+", re.I)),
    ("cloud_cookie", re.compile(r"(?:BDUSS|STOKEN|__puus)=[A-Za-z0-9%_-]{20,}")),
    ("openlist_token", re.compile(r"\bopenlist-[A-Za-z0-9]{20,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("gh_pat", re.compile(r"\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("mcp_live_token", re.compile(r"\byc_mcp_[A-Za-z0-9_-]{20,}\b")),
]
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


def scan(root: Path = ROOT):
    findings = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.suffix.lower() in SKIP_EXTS:
                continue
            rel = p.relative_to(root).as_posix()
            if rel == "scripts/privacy_check.py":
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for label, rx in RULES:
                for m in rx.finditer(text):
                    findings.append((rel, label, m.group(0)[:48]))
            for m in EMAIL_RE.finditer(text):
                domain = m.group(1).lower()
                if domain not in ALLOWED_EMAIL_DOMAINS:
                    findings.append((rel, "unexpected_email", m.group(0)[:48]))
    return findings


def main() -> int:
    findings = scan()
    if findings:
        print(f"PRIVACY CHECK FAILED: {len(findings)} finding(s):")
        for rel, label, sample in findings:
            print(f"  - [{label}] {rel}: {sample}")
        return 1
    print("PRIVACY CHECK PASSED: 0 findings.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
