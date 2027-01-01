"""数据回流：从创作者中心把每条内容的真实表现抓回来。

抓取策略刻意"笨"：
- 不依赖精确 DOM 结构，而是 把整张卡片的文字抓下来，用正则找数字。
  平台改版换 class 名不会挂，只有把数字文案改了才会挂 —— 概率低得多。
- 选择器全部放 config/selectors.yaml，改版时改配置不改代码。
- 连续失败 N 次 → 告警 + 该平台暂停，避免静默烂掉。
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from ..config import ROOT, cfg
from .. import db


def _norm(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", s or "").lower()


def _parse_numbers(text: str, patterns: dict) -> dict:
    out = {}
    for key, pats in (patterns or {}).items():
        for p in pats:
            m = re.search(p, text)
            if m:
                raw = m.group(1)
                try:
                    out[key] = int(raw.replace(",", ""))
                except ValueError:
                    out[key] = 0
                break
    return out


_NUM_LINE = re.compile(r"^(\d+(?:\.\d+)?)([万千wW])?$")
_TIME_LINE = re.compile(r"^\d{4}-\d{2}-\d{2}(\s+\d{1,2}:\d{2})?$")


def _to_int(raw: str, unit: str | None) -> int:
    v = float(raw)
    if unit in ("万", "w", "W"):
        v *= 10000
    elif unit == "千":
        v *= 1000
    return int(round(v))


def _ordered_numbers(text: str, order: list[str]) -> dict:
    """按"时间行之后的纯数字行"依次对位指标。

    为什么不用带标签的正则：小红书笔记管理页只给图标+数字，没有中文标签，
    按位置对位比猜标签稳。顺序写在 selectors.yaml 的 number_order 里，
    平台调换顺序时改配置即可。
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    start = 0
    for i, ln in enumerate(lines):
        if _TIME_LINE.match(ln):
            start = i + 1
            break
    nums = []
    for ln in lines[start:]:
        m = _NUM_LINE.match(ln.replace(",", ""))
        if m:
            nums.append(_to_int(m.group(1), m.group(2)))
    return {k: (nums[i] if i < len(nums) else 0) for i, k in enumerate(order)}


def _storage_state(platform: str, account: str) -> Path | None:
    tmpl = cfg().get("metrics.storage_state_pattern",
                     "tools/social-auto-upload/cookies/{platform}_{account}.json")
    p = ROOT / tmpl.format(platform=platform, account=account)
    return p if p.exists() else None


def capture(platform: str, account: str) -> dict:
    """返回 {ok, captured, error}"""
    mode = cfg().get("metrics.mode", "capture")
    if mode == "off":
        return {"ok": True, "captured": 0, "error": "metrics disabled"}

    try:
        # 发布器和本模块共用同一套内核，所以优先 patchright（API 与 playwright 一致）
        from patchright.sync_api import sync_playwright
    except ImportError:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            db.log("warn", "metrics", "patchright/playwright 均未安装，跳过抓取")
            return {"ok": False, "captured": 0, "error": "browser engine missing"}

    conf = cfg().selectors.get(platform) or {}
    if not conf:
        return {"ok": False, "captured": 0, "error": f"no selector config for {platform}"}

    state = _storage_state(platform, account)
    if state is None:
        db.log("warn", "metrics", "没有登录态文件，跳过抓取", {"platform": platform})
        return {"ok": False, "captured": 0, "error": "login_expired"}

    headless = bool(cfg().get("metrics.headless", True))
    captured = 0
    error = ""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        ctx = browser.new_context(storage_state=str(state) if state else None,
                                  viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        try:
            page.goto(conf["list_url"], wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            body_text = page.inner_text("body")[:4000]
            if any(w in body_text for w in conf.get("login_wall", [])):
                db.log("error", "metrics", "登录态失效", {"platform": platform})
                return {"ok": False, "captured": 0, "error": "login_expired"}

            cards: list[dict] = []
            for sel in conf.get("item_selectors", []):
                nodes = page.query_selector_all(sel)
                if len(nodes) >= 1:
                    for n in nodes:
                        try:
                            cards.append({"text": n.inner_text()})
                        except Exception:  # noqa: BLE001
                            continue
                    break

            if conf.get("need_scroll"):
                for _ in range(int(conf.get("scroll_rounds", 4))):
                    page.mouse.wheel(0, 1600)
                    page.wait_for_timeout(900)
                # 滚到底后再收一次（累积更多卡片）
                for sel in conf.get("item_selectors", []):
                    nodes = page.query_selector_all(sel)
                    if nodes:
                        cards = []
                        for n in nodes:
                            try:
                                cards.append({"text": n.inner_text()})
                            except Exception:  # noqa: BLE001
                                continue
                        break

            if not cards:
                # 没卡片也可能是被踢回登录页，先判一下再报"改版"
                if "login" in page.url.lower() or any(w in body_text for w in ("扫码", "登录")):
                    db.log("error", "metrics", "登录态失效", {"platform": platform})
                    return {"ok": False, "captured": 0, "error": "login_expired"}
                db.log("warn", "metrics", "列表页没抓到卡片，可能改版", {"platform": platform})
                error = "no_cards"
            else:
                captured = _match_and_store(platform, account, cards, conf)
        except Exception as e:  # noqa: BLE001
            error = str(e)[:300]
            db.log("error", "metrics", "抓取异常", {"platform": platform, "err": error})
        finally:
            ctx.close()
            browser.close()

    return {"ok": not error, "captured": captured, "error": error}


def _labelled_numbers(text: str, label_map: dict) -> dict:
    """按"标签行 + 下一行数值"对位，适用于抖音内容管理这种表格式列表。

    抖音一行形如：播放 / 0 / 点赞 / 0 / 收藏 / 0 ...，标签是中文，
    比按位置对位稳；标签改了只需改 selectors.yaml 的 label_map。
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    out = {}
    for i, ln in enumerate(lines):
        key = label_map.get(ln)
        if not key or i + 1 >= len(lines):
            continue
        m = _NUM_LINE.match(lines[i + 1].replace(",", ""))
        if m:
            out[key] = _to_int(m.group(1), m.group(2))
    return out


def _match_and_store(platform: str, account: str, cards: list[dict], conf: dict) -> int:
    posts = db.all_rows(
        "SELECT id, title, publish_at FROM posts "
        "WHERE platform=? AND account=? AND status='published' "
        "ORDER BY id DESC LIMIT 60",
        (platform, account),
    )
    today = datetime.now().date()
    n = 0
    for post in posts:
        title_key = _norm(post["title"])[:12]
        if len(title_key) < 4:
            continue
        for card in cards:
            if title_key and title_key in _norm(card["text"]):
                order = conf.get("number_order")
                labels = conf.get("label_map")
                if labels:
                    nums = _labelled_numbers(card["text"], labels)
                elif order:
                    nums = _ordered_numbers(card["text"], order)
                else:
                    nums = _parse_numbers(card["text"], conf.get("number_patterns", {}))
                day = 1
                try:
                    if post["publish_at"]:
                        pub = datetime.fromisoformat(post["publish_at"]).date()
                        day = max(1, (today - pub).days)
                except Exception:  # noqa: BLE001
                    pass
                db.exec_sql(
                    "INSERT INTO metrics(post_id, platform, captured_at, day, views, likes,"
                    " collects, comments, shares, follows, reward, raw)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,NULL,?)"
                    " ON CONFLICT(post_id, day) DO UPDATE SET"
                    " captured_at=excluded.captured_at, views=excluded.views, likes=excluded.likes,"
                    " collects=excluded.collects, comments=excluded.comments,"
                    " shares=excluded.shares, raw=excluded.raw",
                    (post["id"], platform, db.now(), day,
                     nums.get("views", 0), nums.get("likes", 0), nums.get("collects", 0),
                     nums.get("comments", 0), nums.get("shares", 0), nums.get("follows", 0),
                     card["text"][:1500]),
                )
                n += 1
                break
    db.log("info", "metrics", f"回采 {n} 条", {"platform": platform})
    return n


def import_csv(path: Path) -> int:
    """手动兜底：从创作者中心导出/手抄的 CSV 导入。
    列：title,day,views,likes,collects,comments,shares,follows（表头必须存在）"""
    import csv

    n = 0
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            key = _norm(row.get("title", ""))[:12]
            if not key:
                continue
            posts = db.all_rows("SELECT id FROM posts WHERE title LIKE ? LIMIT 5", (f"%{row['title'][:10]}%",))
            if not posts:
                continue
            pid = posts[0]["id"]
            day = int(row.get("day", 1) or 1)
            db.exec_sql(
                "INSERT INTO metrics(post_id, platform, captured_at, day, views, likes, collects,"
                " comments, shares, follows, reward, raw) VALUES (?,?,?,?,?,?,?,?,?,?,NULL,?)"
                " ON CONFLICT(post_id, day) DO UPDATE SET views=excluded.views, likes=excluded.likes,"
                " collects=excluded.collects, comments=excluded.comments, shares=excluded.shares",
                (pid, "import", db.now(), day,
                 int(row.get("views", 0) or 0), int(row.get("likes", 0) or 0),
                 int(row.get("collects", 0) or 0), int(row.get("comments", 0) or 0),
                 int(row.get("shares", 0) or 0), int(row.get("follows", 0) or 0), str(row)),
            )
            n += 1
    return n
