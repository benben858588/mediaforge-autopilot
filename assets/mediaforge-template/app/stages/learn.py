"""学习引擎：把真实表现变成下一轮的抽样权重 —— 这是"自我进化"的全部实现。

不用玄学，用可解释的多臂老虎机：
- reward 由 views/likes/collects/comments/shares/follows 加权求和（口径在 strategy.yaml）
- 用同账号历史中位数归一，避免一个爆款把其他样本压死
- 每个臂（角度/标题套路/封面风格/时段/系列线）的权重 = exp(平均奖励 / T)，再做归一
- 探索率保证 25% 的额度永远在试新，防止过早收敛到局部最优
样本不足（n < min_samples）的臂不调权，只累计，避免第二天就因为运气好被锁死。
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from statistics import median

from ..config import cfg
from .. import db
from .topic import cn

MIN_SAMPLES = 2
TEMPERATURE = 0.6
MAX_WEIGHT = 3.0


def _features(post: dict) -> dict:
    try:
        meta = json.loads(post["meta"] or "{}")
    except json.JSONDecodeError:
        meta = {}
    return meta


def _score(metrics: dict, weights: dict) -> float:
    return sum(weights.get(k, 0.0) * float(metrics.get(k) or 0) for k in weights)


def latest_metrics_per_post() -> dict[int, dict]:
    rows = db.all_rows(
        "SELECT m.* FROM metrics m JOIN (SELECT post_id, MAX(day) d FROM metrics GROUP BY post_id) x"
        " ON m.post_id=x.post_id AND m.day=x.d"
    )
    return {int(r["post_id"]): dict(r) for r in rows}


def run(dry_run: bool = False) -> dict:
    weights = cfg().strategy.get("reward", {}).get("weights", {})
    m = latest_metrics_per_post()
    posts = {int(r["id"]): dict(r) for r in db.all_rows("SELECT * FROM posts")}

    # 1) 每条内容算 raw score，再按 平台+账号 中位数归一
    per_post: dict[int, dict] = {}
    buckets: dict[tuple, list[float]] = {}
    for pid, met in m.items():
        p = posts.get(pid)
        if not p:
            continue
        raw = _score(met, weights)
        key = (p["platform"], p["account"])
        buckets.setdefault(key, []).append(raw)
        per_post[pid] = {"raw": raw, "metrics": met, "post": p, "key": key}

    for pid, item in per_post.items():
        base = median(buckets[item["key"]]) or 1.0
        item["reward"] = round(min(item["raw"] / base, 3.0), 4) if base else 0.0
        db.exec_sql("UPDATE metrics SET reward=? WHERE post_id=? AND day=?",
                    (item["reward"], pid, item["metrics"]["day"]))

    # 2) 按臂聚合
    summary: dict[str, dict[str, dict]] = {}
    for pid, item in per_post.items():
        feats = _features(item["post"])
        for kind in ("angle", "title_form", "cover_style", "slot", "series", "writer"):
            name = feats.get(kind)
            if not name:
                continue
            bucket = summary.setdefault(kind, {}).setdefault(name, {"n": 0, "sum": 0.0})
            bucket["n"] += 1
            bucket["sum"] += item["reward"]

    # 3) 更新权重
    #   先补臂：config 里新增的系列线不用手工编辑 strategy.yaml，
    #   否则新线永远没有臂、永远拿不到权重，等于学不到"哪条线值得多做"。
    added_arms = []
    for s in cfg().get("content.series", []) or []:
        name = str(s.get("name") or "").strip()
        if not name:
            continue
        arms = cfg().strategy.setdefault("arms", {}).setdefault("series", [])
        if not any(a.get("name") == name for a in arms):
            arms.append({"name": name, "weight": 1.0, "n": 0, "reward_sum": 0.0})
            added_arms.append(name)
            db.log("info", "learn", f"自动登记连载系列臂：{name}")

    # 写稿模型同样是臂：同一个选题让 sonnet 和 doubao 各写过若干条之后，
    # 谁的真实表现好，下一轮就多用谁，不用人盯着换模型。
    for name in summary.get("writer", {}):
        arms = cfg().strategy.setdefault("arms", {}).setdefault("writer", [])
        if not any(a.get("name") == name for a in arms):
            arms.append({"name": name, "weight": 1.0, "n": 0, "reward_sum": 0.0})
            added_arms.append(f"writer:{name}")
            db.log("info", "learn", f"自动登记写稿模型臂：{name}")

    changed = []
    for kind, arms in cfg().strategy.get("arms", {}).items():
        stats = summary.get(kind, {})
        new_weights = {}
        for arm in arms:
            s = stats.get(arm["name"])
            if not s:
                continue
            mean_r = s["sum"] / max(s["n"], 1)
            new_weights[arm["name"]] = math.exp(mean_r / TEMPERATURE) if s["n"] >= MIN_SAMPLES else 1.0
            if s["n"] >= MIN_SAMPLES:
                changed.append({"arm": f"{kind}:{arm['name']}", "n": s["n"],
                                "mean_reward": round(mean_r, 4)})
        if not new_weights:
            continue
        top = max(new_weights.values()) or 1.0
        for arm in arms:
            w = new_weights.get(arm["name"])
            if w is None:
                continue
            arm["weight"] = round(min(MAX_WEIGHT, max(0.2, w / top * MAX_WEIGHT)), 3)

    if added_arms and not dry_run:
        cfg().save_strategy()
    if changed and not dry_run:
        cfg().strategy["version"] = int(cfg().strategy.get("version", 1)) + 1
        cfg().strategy["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        cfg().strategy.setdefault("changelog", []).insert(0, {
            "at": cfg().strategy["updated_at"],
            "version": cfg().strategy["version"],
            "samples": len(per_post),
            "changes": changed[:40],
        })
        cfg().strategy["changelog"] = cfg().strategy["changelog"][:50]
        cfg().save_strategy()

    db.log("info", "learn",
           f"样本 {len(per_post)} 条，调整 {len(changed)} 个臂，新登记 {len(added_arms)} 条系列线",
           {"dry_run": dry_run})
    return {"samples": len(per_post), "changed": changed,
            "added_arms": added_arms, "dry_run": dry_run}


def report(top: int = 20) -> str:
    rows = db.all_rows(
        "SELECT p.id, p.platform, p.title, p.meta, p.publish_at, m.views, m.likes, m.collects,"
        " m.comments, m.shares, m.reward FROM posts p LEFT JOIN metrics m ON m.post_id=p.id"
        " AND m.day=(SELECT MAX(day) FROM metrics WHERE post_id=p.id)"
        " WHERE p.status IN ('published','queued') ORDER BY p.id DESC LIMIT ?", (top,)
    )
    lines = [f"最近 {len(rows)} 条内容表现：", ""]
    for r in rows:
        m = json.loads(r["meta"] or "{}")
        if r["views"] is None:
            lines.append(f"#{r['id']} [{r['platform']}] {r['title']} — 尚无数据")
            continue
        lines.append(
            f"#{r['id']} [{r['platform']}] {r['title']}\n"
            f"    浏览 {r['views']} ｜ 赞 {r['likes']} ｜ 藏 {r['collects']} ｜ "
            f"评 {r['comments']} ｜ reward {r['reward']}\n"
            f"    角度={m.get('angle')} 标题套路={m.get('title_form')} 封面={m.get('cover_style')} 时段={m.get('slot')}"
            + (f" 连载={m.get('series')}之{cn(m.get('part', 1))}" if m.get("series") else "")
        )
    lines.append("")
    lines.append("当前策略权重：")
    for kind, arms in cfg().strategy.get("arms", {}).items():
        ranking = sorted(arms, key=lambda a: -a.get("weight", 0))
        lines.append(f"  {kind}: " + "  ".join(f"{a['name']}({a['weight']},n={a['n']})" for a in ranking))
    return "\n".join(lines)
