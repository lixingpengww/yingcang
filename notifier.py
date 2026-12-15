"""Lightweight multi-channel notification dispatcher (Bark, Home Assistant, Telegram, Webhook)."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

from services import ServiceError

DEFAULTS = {
    "enabled": False,
    "on_complete": True,
    "on_fail": True,
    "on_cookie_expired": True,
    "bark_url": "",
    "webhook_url": "",
    "ha_url": "",
    "ha_token": "",
    "ha_service": "notify/notify",
    "tg_bot_token": "",
    "tg_chat_id": "",
}


def _validate_http_url(raw: str, label: str) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    if len(val) > 400 or any(ord(c) < 32 for c in val):
        raise ServiceError(f"{label}格式无效")
    p = urlparse(val)
    if p.scheme not in {"http", "https"} or not p.hostname:
        raise ServiceError(f"{label}必须为 http 或 https 地址")
    return val.rstrip("/")


class Notifier:
    """Thread-safe, non-blocking notification manager with masked public view."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self._cfg = self._load()
        self._last_sent = {}

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {**DEFAULTS, **data}
        except (OSError, ValueError):
            pass
        return dict(DEFAULTS)

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def public_config(self):
        with self.lock:
            c = self._cfg
            return {
                "enabled": bool(c.get("enabled")),
                "on_complete": bool(c.get("on_complete", True)),
                "on_fail": bool(c.get("on_fail", True)),
                "on_cookie_expired": bool(c.get("on_cookie_expired", True)),
                "bark_configured": bool(c.get("bark_url")),
                "webhook_configured": bool(c.get("webhook_url")),
                "ha_configured": bool(c.get("ha_url") and c.get("ha_token")),
                "ha_url": c.get("ha_url", ""),
                "ha_service": c.get("ha_service", "notify/notify"),
                "tg_configured": bool(c.get("tg_bot_token") and c.get("tg_chat_id")),
                "tg_chat_id": c.get("tg_chat_id", ""),
            }

    def update(self, body: dict):
        if not isinstance(body, dict):
            raise ServiceError("通知设置格式无效")
        with self.lock:
            next_cfg = dict(self._cfg)
            for key in ("enabled", "on_complete", "on_fail", "on_cookie_expired"):
                if key in body:
                    next_cfg[key] = bool(body[key])
            if "bark_url" in body:
                raw = str(body["bark_url"] or "").strip()
                if raw != "__KEEP__":
                    next_cfg["bark_url"] = _validate_http_url(raw, "Bark 地址")
            if "webhook_url" in body:
                raw = str(body["webhook_url"] or "").strip()
                if raw != "__KEEP__":
                    next_cfg["webhook_url"] = _validate_http_url(raw, "Webhook 地址")
            if "ha_url" in body:
                next_cfg["ha_url"] = _validate_http_url(str(body["ha_url"] or ""), "Home Assistant 地址")
            if "ha_token" in body:
                raw = str(body["ha_token"] or "").strip()
                if raw != "__KEEP__":
                    if len(raw) > 512 or any(ord(c) < 32 for c in raw):
                        raise ServiceError("Home Assistant 令牌格式无效")
                    next_cfg["ha_token"] = raw
            if "ha_service" in body:
                svc = str(body["ha_service"] or "notify/notify").strip().lstrip("/")
                if svc and not (svc.startswith("notify/") and len(svc) <= 80 and all(ch.isalnum() or ch in "/_-" for ch in svc)):
                    raise ServiceError("Home Assistant 服务名格式应如 notify/mobile_app_xxx")
                next_cfg["ha_service"] = svc or "notify/notify"
            if "tg_bot_token" in body:
                raw = str(body["tg_bot_token"] or "").strip()
                if raw != "__KEEP__":
                    if len(raw) > 120 or any(ord(c) < 32 for c in raw):
                        raise ServiceError("Telegram Bot Token 格式无效")
                    next_cfg["tg_bot_token"] = raw
            if "tg_chat_id" in body:
                cid = str(body["tg_chat_id"] or "").strip()
                if cid and (len(cid) > 40 or not all(ch.isdigit() or ch == "-" for ch in cid)):
                    raise ServiceError("Telegram Chat ID 应为数字")
                next_cfg["tg_chat_id"] = cid
            self._cfg = next_cfg
            self._save()
        return self.public_config()

    def _deliver(self, cfg: dict, title: str, message: str):
        session = requests.Session()
        session.trust_env = False
        sent, errors = [], []

        if cfg.get("bark_url"):
            try:
                url = f"{cfg['bark_url']}/{quote(title, safe='')}/{quote(message, safe='')}"
                r = session.get(url, timeout=(4, 8))
                if r.status_code < 400:
                    sent.append("Bark")
                else:
                    errors.append(f"Bark HTTP {r.status_code}")
            except requests.RequestException:
                errors.append("Bark 连接超时")

        if cfg.get("ha_url") and cfg.get("ha_token"):
            try:
                svc = cfg.get("ha_service") or "notify/notify"
                r = session.post(
                    f"{cfg['ha_url']}/api/services/{svc}",
                    headers={"Authorization": f"Bearer {cfg['ha_token']}", "Content-Type": "application/json"},
                    json={"title": title, "message": message},
                    timeout=(4, 8),
                )
                if r.status_code < 400:
                    sent.append("Home Assistant")
                else:
                    errors.append(f"HA HTTP {r.status_code}")
            except requests.RequestException:
                errors.append("Home Assistant 连接超时")

        if cfg.get("tg_bot_token") and cfg.get("tg_chat_id"):
            try:
                r = session.post(
                    f"https://api.telegram.org/bot{cfg['tg_bot_token']}/sendMessage",
                    json={"chat_id": cfg["tg_chat_id"], "text": f"{title}\n{message}"},
                    timeout=(4, 10),
                )
                if r.status_code < 400:
                    sent.append("Telegram")
                else:
                    errors.append(f"Telegram HTTP {r.status_code}")
            except requests.RequestException:
                errors.append("Telegram 连接超时")

        if cfg.get("webhook_url"):
            try:
                r = session.post(
                    cfg["webhook_url"],
                    json={
                        "title": title,
                        "message": message,
                        "msgtype": "text",
                        "text": {"content": f"{title}\n{message}"},
                        "content": {"text": f"{title}\n{message}"},
                    },
                    timeout=(4, 8),
                )
                if r.status_code < 400:
                    sent.append("Webhook")
                else:
                    errors.append(f"Webhook HTTP {r.status_code}")
            except requests.RequestException:
                errors.append("Webhook 连接超时")

        return sent, errors

    def send_test(self):
        with self.lock:
            cfg = dict(self._cfg)
        if not any((cfg.get("bark_url"), cfg.get("webhook_url"), cfg.get("ha_url") and cfg.get("ha_token"), cfg.get("tg_bot_token") and cfg.get("tg_chat_id"))):
            raise ServiceError("请先至少配置一个通知渠道（Bark / Home Assistant / Telegram / Webhook）")
        sent, errors = self._deliver(cfg, "映仓 · 通知测试", "测试消息发送成功！后续影片入库、失败或网盘过期将自动提醒。")
        if not sent:
            raise ServiceError("通知发送失败：" + "；".join(errors))
        return {"ok": True, "sent": sent, "errors": errors}

    def notify(self, kind: str, title: str, message: str, dedup_key: str = ""):
        with self.lock:
            cfg = dict(self._cfg)
            if not cfg.get("enabled"):
                return False
            if kind == "complete" and not cfg.get("on_complete", True):
                return False
            if kind == "fail" and not cfg.get("on_fail", True):
                return False
            if kind == "cookie_expired" and not cfg.get("on_cookie_expired", True):
                return False
            now = time.time()
            if dedup_key and now - self._last_sent.get(dedup_key, 0) < 300:
                return False
            if dedup_key:
                self._last_sent[dedup_key] = now
        threading.Thread(target=self._deliver, args=(cfg, title, message), daemon=True).start()
        return True
