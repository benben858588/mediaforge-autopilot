"""告警：本地日志永远记，webhook 可选。

设计取舍：不引入邮件/短信，因为无人值守系统最怕"配置太复杂导致静默"。
一个 webhook URL（飞书/钉钉群机器人）足够，配不上就退化成日志。
"""
from __future__ import annotations

import json
import os

import requests

from .config import cfg
from . import db


def notify(event: str, message: str, payload: dict | None = None) -> None:
    level = "error" if event in ("publish_failed", "login_expired", "selector_broken") else "warn"
    db.log(level, "notify", f"[{event}] {message}", payload)

    url = os.environ.get(cfg().get("notify.webhook_env", "MEDIAFORGE_WEBHOOK"), "").strip()
    if not url:
        return
    on = cfg().get("notify.on", [])
    if on and event not in on:
        return
    text = f"MediaForge · {event}\n{message}"
    if payload:
        text += "\n" + json.dumps(payload, ensure_ascii=False)[:800]
    body = {"msg_type": "text", "content": {"text": text}}
    try:
        requests.post(url, json=body, timeout=15)
    except Exception as e:  # noqa: BLE001
        db.log("warn", "notify", "webhook 推送失败", {"err": str(e)[:200]})
