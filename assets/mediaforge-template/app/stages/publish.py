"""发布执行器：把稿子交给 social-auto-upload 的 sau CLI 真发出去。

为什么不自研发布：
抖音/小红书的登录态、上传控件、反爬判定一直在变，自己维护一套 Playwright
选择器是持续负债。social-auto-upload 把这件事做成了可复用的 CLI（扫码登录
+ cookie 复用 + 定时发布），我们只做"上层调度"，平台改版由上游跟进。
出问题时的兜底：dry_run 产出发布计划 + 失败即告警 + 登录态自检。
"""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from ..config import ROOT, cfg
from .. import db


class PublishError(RuntimeError):
    pass


def resolve_sau() -> list[str]:
    """返回调用 sau 的前缀 argv；找不到就抛错，让 doctor 明确报出来。"""
    for cand in cfg().get("publish.sau_exe_candidates", []):
        p = ROOT / cand
        if p.exists():
            return [str(p)]
    py = ROOT / str(cfg().get("publish.sau_python", ""))
    if py.exists():
        # 上游 pyproject 注册的是 console script；退化路线用模块入口
        return [str(py), "-m", "sau"]
    raise PublishError(
        "找不到 sau 可执行文件。先跑 scripts/install_sau.ps1 安装发布器。"
    )


def check_login(platform: str, account: str) -> tuple[bool, str]:
    """调 sau <platform> check --account <name>，返回 (是否有效, 输出摘录)。"""
    try:
        argv = resolve_sau() + [platform, "check", "--account", account]
    except PublishError as e:
        return False, str(e)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=180,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return False, "登录检查超时"
    out = (r.stdout or "") + (r.stderr or "")
    return r.returncode == 0, out.strip()[-500:]


def _slot_to_datetime(slot: str, base: datetime | None = None) -> datetime:
    base = base or datetime.now().astimezone()
    start = str(slot or "").split("-")[0]
    try:
        hh, mm = (int(x) for x in start.split(":"))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError
    except ValueError:
        # 非法/占位时段（例如空 strategy 时采样出的 "default"）退到中午档，
        # 而不是让整个 cycle 崩掉
        hh, mm = 12, 0
    target = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= base:
        target += timedelta(days=1)
    return target


def plan_command(platform: str, account: str, draft: dict, images: list[str],
                 schedule_at: datetime | None) -> list[str]:
    argv = resolve_sau() + [
        platform, "upload-note",
        "--account", account,
        "--title", draft["title"],
        "--note", draft["body"],
        "--tags", ",".join(draft.get("tags", [])),
        "--images", *images,
    ]
    if schedule_at:
        argv += ["--schedule", schedule_at.strftime("%Y-%m-%d %H:%M")]
    return argv


def publish(post_id: int, draft: dict, images: list[str], account_conf: dict,
            slot: str, run_id: str, dry: bool | None = None,
            immediate: bool = False) -> dict:
    """返回 {status, remote_url, error, plan_path}

    dry 显式传入时以它为准（CLI 的 --live 走这条），否则读 pacing.dry_run。
    早先这里无条件读配置，导致 --live 打不穿、永远停在 queued。
    """
    platform = account_conf["platform"]
    account = account_conf["account"]
    if dry is None:
        dry = bool(cfg().get("pacing.dry_run", True))
    dry = bool(dry)
    schedule_at = None if immediate else _slot_to_datetime(slot)

    try:
        argv = plan_command(platform, account, draft, images, schedule_at)
    except PublishError as e:
        if not dry:
            db.update_post(post_id, status="failed", error=str(e))
            raise
        # 演练模式下没有发布器也要能产出计划，方便先看排版和文案
        argv = [f"<sau 未安装：{e}>"]

    run_dir = cfg().run_dir(run_id)
    plan_path = run_dir / f"publish_plan_{platform}_{post_id}.json"
    schedule_iso = schedule_at.isoformat() if schedule_at else None
    plan_path.write_text(json.dumps({
        "argv": argv, "platform": platform, "account": account,
        "title": draft.get("title"), "tags": draft.get("tags"),
        "images": images, "schedule_at": schedule_iso,
        "generated_at": db.now(),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    if dry:
        db.update_post(post_id, status="queued", publish_at=schedule_iso)
        db.log("info", "publish", "dry_run：已生成发布计划，未实际提交",
               {"plan": str(plan_path)})
        return {"status": "queued", "remote_url": None, "plan_path": str(plan_path)}

    # 真发之前确认登录态，掉了就别浪费一次失败
    if cfg().get("publish.require_login_check", True):
        ok, out = check_login(platform, account)
        if not ok:
            db.update_post(post_id, status="failed", error=f"登录态失效：{out}")
            db.log("error", "publish", "登录态失效，需要重新扫码", {"platform": platform, "out": out})
            return {"status": "failed", "error": "login_expired", "plan_path": str(plan_path)}

    db.update_post(post_id, status="publishing", publish_at=schedule_iso)
    timeout = int(cfg().get("publish.timeout_seconds", 900))
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        r = None

    log_file = run_dir / f"publish_log_{platform}_{post_id}.txt"
    if r is not None:
        log_file.write_text((r.stdout or "") + "\n---- stderr ----\n" + (r.stderr or ""), encoding="utf-8")

    if r is None:
        db.update_post(post_id, status="failed", error="发布超时")
        db.log("error", "publish", "发布超时", {"post_id": post_id})
        return {"status": "failed", "error": "timeout", "plan_path": str(plan_path)}

    if r.returncode == 0:
        db.update_post(post_id, status="published")
        db.log("info", "publish", "发布成功", {"post_id": post_id, "platform": platform})
        return {"status": "published", "remote_url": None, "plan_path": str(plan_path)}

    err = ((r.stdout or "") + (r.stderr or "")).strip()[-800:]
    db.update_post(post_id, status="failed", error=err)
    db.log("error", "publish", "发布失败", {"post_id": post_id, "err": err})
    return {"status": "failed", "error": err, "plan_path": str(plan_path)}
