"""选题引擎：策略臂加权抽样 + 去重 + 热度加权 + 连载推进。

不做"让模型随便想 20 个"这种抽卡式选题，因为那样无法积累。
每次选题都记下抽中了哪些臂，发布后有了数据，就能反过来给这些臂调权。

连载（series）是另一种积累：一条线拆成若干集按顺序发，
读者为了下一集才会点关注，账号也才会在某个关键词上被搜到。
"""
from __future__ import annotations

import json
import random
import re
from datetime import datetime, timedelta

from ..config import cfg
from .. import db

_CN = "零一二三四五六七八九十"


def cn(n: int) -> str:
    """集数中文化：1 → 一。用于封面/标题上的「之一」标记。"""
    try:
        i = int(n)
    except (TypeError, ValueError):
        return str(n)
    return _CN[i] if 0 <= i <= 10 else str(i)


def series_conf() -> list[dict]:
    return list(cfg().get("content.series", []) or [])


def series_progress(platform: str, account: str) -> dict[str, dict[int, str]]:
    """每条系列线已经出过哪些集：{系列名: {集数: 标题}}。

    失败稿不算写过，下一轮还能补；其余状态（stock/queued/published）都算，
    否则同一条线会反复生成同样的集数。
    """
    rows = db.all_rows(
        "SELECT title, meta FROM posts WHERE platform=? AND account=? AND status!='failed'",
        (platform, account),
    )
    out: dict[str, dict[int, str]] = {}
    for r in rows:
        try:
            m = json.loads(r["meta"] or "{}")
        except (TypeError, ValueError):
            continue
        name, part = m.get("series"), m.get("part")
        if name and part:
            try:
                out.setdefault(str(name), {})[int(part)] = r["title"] or ""
            except (TypeError, ValueError):
                continue
    return out


def next_episode(platform: str, account: str, skip: set | None = None) -> dict | None:
    """挑下一集：每条线只推进它自己的下一集，线之间按学习权重轮盘赌。

    为什么线权重要带"集数惩罚"：某条线数据好，就会连续被抽中，
    十条库存全压在一条线上，读者刷到的是一条线的连发而不是五条线轮播。
    惩罚项（每往后一集权重打 8 折）让各线基本齐头，但强线仍然推进更快。

    skip：同一批候选里已选过的 (系列名, 集数)，不传就是没跳过。
    """
    lines = series_conf()
    if not lines:
        return None
    done = series_progress(platform, account)
    skip = skip or set()
    weights = {str(a.get("name")): float(a.get("weight", 1.0) or 1.0) for a in cfg().arms("series")}
    cands: list[dict] = []
    for s in lines:
        name = str(s.get("name") or "").strip()
        parts = list(s.get("parts") or [])
        if not name or not parts:
            continue
        written = done.get(name, {})
        for i, text in enumerate(parts, 1):
            if i in written or (name, i) in skip:
                continue
            eff = weights.get(name, 1.0) * (0.8 ** (i - 1))
            cands.append({
                "series": name,
                "part": i,
                "part_total": len(parts),
                "keyword": str(text),
                "angle": str(s.get("angle") or "") or sample_arm("angle")["name"],
                "prev_part_title": written.get(i - 1, ""),
                "next_part_text": str(parts[i]) if i < len(parts) else "",
                "_w": max(eff, 0.05),
            })
            break        # 一条线一次只推进一集
    if not cands:
        return None
    total = sum(c["_w"] for c in cands)
    x = random.uniform(0, total)
    acc = 0.0
    for c in cands:
        acc += c["_w"]
        if x <= acc:
            c.pop("_w", None)
            return c
    last = cands[-1]
    last.pop("_w", None)
    return last


def episode_ctx(platform: str, account: str, series: str, part: int) -> dict:
    """按指定的（系列, 集数）取上下文，供 redo 重做某一集时复用。

    next_episode 只会给"下一条没写的"，重做旧集时不能用它，否则会跳集。
    """
    for s in series_conf():
        if str(s.get("name")) != series:
            continue
        parts = list(s.get("parts") or [])
        written = series_progress(platform, account).get(series, {})
        idx = int(part) - 1
        if not 0 <= idx < len(parts):
            return {}
        return {
            "series": series,
            "part": int(part),
            "part_total": len(parts),
            "keyword": str(parts[idx]),
            "angle": str(s.get("angle") or "") or sample_arm("angle")["name"],
            "prev_part_title": written.get(int(part) - 1, ""),
            "next_part_text": str(parts[idx + 1]) if idx + 1 < len(parts) else "",
        }
    return {}


def _title_form() -> str:
    return sample_arm("title_form")["name"]


def _angle_weight(angle: str) -> float:
    return next((a.get("weight", 1.0) for a in cfg().arms("angle") if a["name"] == angle), 1.0)



def sample_arm(kind: str, explore: float | None = None) -> dict:
    """按 weight 轮盘抽一个臂；explore 概率下均匀随机（保证始终在试新）。"""
    arms = cfg().arms(kind)
    if not arms:
        return {"name": "default", "weight": 1.0, "n": 0, "reward_sum": 0.0}
    e = cfg().strategy.get("exploration", 0.25) if explore is None else explore
    if random.random() < e:
        return random.choice(arms)
    total = sum(max(a.get("weight", 1.0), 0.01) for a in arms)
    x = random.uniform(0, total)
    acc = 0.0
    for a in arms:
        acc += max(a.get("weight", 1.0), 0.01)
        if x <= acc:
            return a
    return arms[-1]


def _recent_keywords(platform: str, account: str, days: int = 14) -> set[str]:
    since = (datetime.now() - timedelta(days=days)).isoformat()
    rows = db.all_rows(
        "SELECT meta FROM posts WHERE platform=? AND account=? AND created_at>=?",
        (platform, account, since),
    )
    out = set()
    for r in rows:
        meta = r["meta"] or "{}"
        m = re.search(r'"keyword"\s*:\s*"([^"]+)"', meta)
        if m:
            out.add(m.group(1))
    return out


def propose(platform: str, account: str, n: int = 3) -> list[dict]:
    """为某个账号产出 n 个候选选题（已去重、已打分、已排序）。

    连载优先占 series_share 的比例，剩下的用散点种子补位；
    散点里 14 天内用过的关键词会被压分而不是直接排除，避免卡死。
    """
    acc_conf = next(
        (a for a in cfg().get("accounts", [])
         if a.get("platform") == platform and a.get("account") == account),
        {},
    )
    seeds: list[str] = list(cfg().get("content.seeds", []))
    used = _recent_keywords(platform, account)
    fresh = [s for s in seeds if s not in used] or seeds
    niche = acc_conf.get("niche", "")
    share = max(0.0, min(1.0, float(cfg().get("content.series_share", 0.75))))

    out: list[dict] = []
    picked_ep: set = set()
    for _ in range(max(n * 3, 6)):
        ep = next_episode(platform, account, picked_ep) if random.random() < share else None
        if ep:
            picked_ep.add((ep["series"], ep["part"]))
            angle = ep["angle"]
            title_form = _title_form()
            hint = f"[{ep['series']} 之{cn(ep['part'])}] {ep['keyword']}"
            # 连载的分：推进到第几集不影响权重，但系列线之间轮换，避免一条线独大
            score = round(_angle_weight(angle) * 1.15, 3)
            out.append({
                "platform": platform, "account": account, "niche": niche,
                "angle": angle, "title_form": title_form,
                "keyword": ep["keyword"], "title_hint": hint, "score": score,
                "series": ep["series"], "part": ep["part"],
                "part_total": ep["part_total"],
                "prev_part_title": ep["prev_part_title"],
                "next_part_text": ep["next_part_text"],
            })
            continue

        if not fresh:
            continue
        keyword = random.choice(fresh)
        angle = sample_arm("angle")["name"]
        title_form = _title_form()
        hint = f"[{angle}] {keyword}"
        score = round(_angle_weight(angle) * (1.0 if keyword not in used else 0.3), 3)
        out.append({
            "platform": platform, "account": account, "niche": niche,
            "angle": angle, "title_form": title_form,
            "keyword": keyword, "title_hint": hint, "score": score,
        })

    # 同一批内按 title_hint 去重
    seen, uniq = set(), []
    for t in sorted(out, key=lambda x: -x["score"]):
        key = t["title_hint"]
        if key in seen:
            continue
        seen.add(key)
        uniq.append(t)
    return uniq[:n]


def persist(topic: dict) -> int:
    """写库；已存在则返回已有 id（UNIQUE 约束兜底）。"""
    existing = db.one(
        "SELECT id FROM topics WHERE platform=? AND account=? AND title_hint=?",
        (topic["platform"], topic["account"], topic["title_hint"]),
    )
    if existing:
        return int(existing["id"])
    return db.exec_sql(
        "INSERT INTO topics(created_at, platform, account, angle, keyword, title_hint, score, status)"
        " VALUES (?,?,?,?,?,?,?, 'new')",
        (db.now(), topic["platform"], topic["account"], topic["angle"],
         topic["keyword"], topic["title_hint"], topic["score"]),
    )


def mark_used(topic_id: int) -> None:
    db.exec_sql("UPDATE topics SET status='used' WHERE id=?", (topic_id,))
