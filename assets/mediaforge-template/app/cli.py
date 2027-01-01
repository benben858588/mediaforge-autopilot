"""MediaForge 命令行入口 —— 一轮完整闭环在这里串起来。

    python -m app.cli doctor          # 体检：环境/发布器/登录态/模型
    python -m app.cli plan            # 只看选题，不产出
    python -m app.cli cycle           # 跑一轮：选题→文案→图集→发布
    python -m app.cli metrics         # 回采数据
    python -m app.cli learn           # 复盘并更新策略权重
    python -m app.cli report          # 看表现 + 当前策略
    python -m app.cli daemon --every 180   # 常驻，每 180 分钟跑一轮
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .config import cfg, ROOT
from . import db, llm, notify
from .stages import topic as topic_stage
from .stages import copy as copy_stage
from .stages import visual as visual_stage
from .stages import publish as publish_stage
from .stages import metrics as metrics_stage
from .stages import learn as learn_stage


def _today_count(platform: str | None = None) -> int:
    """今日已**真实发布**条数，用来卡 daily_quota。

    只算 published：dry-run 留下的 queued 记录是演练产物，不该占真实配额，
    否则调试一天之后当天就再也发不出去了。
    """
    since = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    if platform:
        row = db.one("SELECT COUNT(*) c FROM posts WHERE created_at>=? AND platform=? AND status='published'",
                     (since, platform))
    else:
        row = db.one("SELECT COUNT(*) c FROM posts WHERE created_at>=? AND status='published'", (since,))
    return int(row["c"]) if row else 0


def _title_used(platform: str, account: str, title: str, days: int = 30) -> bool:
    since = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
    row = db.one(
        "SELECT id FROM posts WHERE platform=? AND account=? AND title=? AND created_at>=? LIMIT 1",
        (platform, account, title, since),
    )
    return row is not None


def _last_post_at(platform: str, account: str) -> datetime | None:
    row = db.one("SELECT created_at FROM posts WHERE platform=? AND account=? ORDER BY id DESC LIMIT 1",
                 (platform, account))
    if not row:
        return None
    try:
        return datetime.fromisoformat(row["created_at"])
    except ValueError:
        return None


def _slot_ok(slot: str) -> bool:
    """今日该时段是否还来得及（开播时间必须晚于现在 + 10 分钟）。

    非时间格式的臂名一律算不可用：strategy.yaml 是空的时 sample_arm 会返回
    占位名 "default"，早版本在这里直接 int() 崩掉，新装实例第一轮 cycle 就挂。
    """
    start = str(slot or "").split("-")[0]
    try:
        hh, mm = (int(x) for x in start.split(":"))
    except ValueError:
        return False
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return False
    now = datetime.now()
    return now.replace(hour=hh, minute=mm, second=0, microsecond=0) > now + timedelta(minutes=10)


def cmd_doctor(args) -> int:
    db.init()
    print(f"项目根：{ROOT}")
    print(f"数据库：{cfg().db_path}  存在={cfg().db_path.exists()}")

    print("\n[模型]")
    for m in cfg().get("models.chat", []):
        import os
        key = os.environ.get(m.get("api_key_env", ""), "")
        print(f"  {m['name']:14s} {m['provider']:8s} key={'已配置' if key else '缺失'}")

    print("\n[发布器 social-auto-upload]")
    try:
        argv = publish_stage.resolve_sau()
        print(f"  可执行：{' '.join(argv)}")
    except publish_stage.PublishError as e:
        print(f"  不可用：{e}")
        print("  → 先跑：scripts\\install_sau.ps1")

    print("\n[账号与登录态]")
    for a in cfg().get("accounts", []):
        status = "启用" if a.get("enabled") else "停用"
        ok, out = publish_stage.check_login(a["platform"], a["account"]) if a.get("enabled") else (False, "未启用")
        print(f"  {a['platform']:12s}/{a['account']:8s} {status:4s} 登录={'OK' if ok else '需扫码'}")
        if not ok and out:
            print(f"       {out.splitlines()[-1][:120] if out.splitlines() else ''}")

    print("\n[字体]")
    for p in (r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc"):
        print(f"  {p} {'OK' if Path(p).exists() else '缺失'}")

    print(f"\n[今日] 已产出 {_today_count()} 条 / 上限 {cfg().get('pacing.daily_quota')}")
    return 0


def cmd_plan(args) -> int:
    db.init()
    for a in cfg().enabled_accounts(args.platform):
        print(f"\n== {a['platform']}/{a['account']} ==")
        for i, t in enumerate(topic_stage.propose(a["platform"], a["account"], args.count), 1):
            tag = f" [连载 {t['series']} 之{topic_stage.cn(t['part'])}/{t['part_total']}]" if t.get("series") else ""
            print(f"  {i}. [score {t['score']}] {t['title_hint']}{tag}  (标题套路:{t['title_form']})")
    return 0


def _run_one(account_conf: dict, run_id: str, slot: str, dry: bool,
             immediate: bool = False, mode: str = "publish") -> dict:
    platform, account = account_conf["platform"], account_conf["account"]
    cands = topic_stage.propose(platform, account, 3)
    if not cands:
        return {"platform": platform, "status": "no_topic"}
    slot_arm = topic_stage.sample_arm("slot")
    cover_arm = topic_stage.sample_arm("cover_style")
    slot_name = slot_arm["name"] if _slot_ok(slot_arm["name"]) else slot

    # 标题去重：同一账号 30 天内发过一样的标题就换角度重写
    draft, t = None, cands[0]
    for cand in cands:
        cand["cover_style"] = cover_arm["name"]
        d = copy_stage.write(cand, platform, account_conf)
        if not _title_used(platform, account, d["title"]):
            draft, t = d, cand
            break
    if draft is None:
        draft, t = d, cand
        db.log("warn", "cycle", "候选标题全部重复，沿用最后一条", {"title": draft["title"]})

    topic_id = topic_stage.persist(t)
    topic_stage.mark_used(topic_id)

    run_dir = cfg().run_dir(run_id)

    meta = {
        "topic_id": topic_id,
        "keyword": t["keyword"],
        "angle": t["angle"],
        "title_form": t["title_form"],
        "cover_style": cover_arm["name"],
        "slot": slot_name,
        "engine": draft.get("engine"),
        "run_id": run_id,
    }
    # 连载字段：series_progress 靠它判断某条线写到第几集，缺了就每次从头写
    if t.get("series"):
        meta.update(series=t["series"], part=t.get("part"), part_total=t.get("part_total"))
    # 写稿模型 + 审稿结果：learn 要按"哪个模型写得更好"调权，report 要列出待人工的稿
    engine = str(draft.get("engine") or "")
    if engine.startswith("llm:"):
        meta["writer"] = engine.split(":", 1)[1]
    rv = draft.get("review") or {}
    if rv:
        meta["review_total"] = rv.get("total")
        meta["review_pass"] = bool(rv.get("pass"))
        if rv.get("issues"):
            meta["review_issues"] = rv["issues"]
    # 先落库拿到 post_id，再用 post_id 建独立素材目录，避免多条稿子互相覆盖图片
    post_id = db.insert_post(
        platform=platform, account=account, topic_id=topic_id,
        title=draft["title"], body=draft["body"],
        tags=json.dumps(draft.get("tags", []), ensure_ascii=False),
        images="[]",
        meta=json.dumps(meta, ensure_ascii=False),
        status="draft", run_id=run_id,
    )
    images = visual_stage.build(draft, t, account_conf,
                                run_dir / f"{platform}_{account}" / f"p{post_id}")
    db.update_post(post_id, images=json.dumps(images, ensure_ascii=False))

    # 审稿没过线（重写一次仍未过）→ 压成 status='review' 等人工，绝不自动发出去。
    # 这是"批量生产没人逐条看"和"不能发烂稿"之间唯一的折中，也是宁可不发也不掉分的原则。
    manual = bool(rv) and not rv.get("pass") and str(cfg().get("review.on_fail", "manual")) == "manual"

    # stock 模式：只入库不发布，留给后续 cycle 按配额投放
    if mode == "stock":
        db.update_post(post_id, status="review" if manual else "stock")
        return {"platform": platform, "account": account, "post_id": post_id,
                "title": draft["title"], "images": len(images),
                "engine": draft.get("engine"), "slot": slot_name,
                "review": rv.get("total"), "writer": meta.get("writer"),
                "status": "review" if manual else "stock"}

    if manual:
        db.update_post(post_id, status="review")
        db.log("warn", "publish", f"#{post_id} 审稿未过，已拦下不发",
               {"title": draft["title"], "issues": rv.get("issues")})
        return {"platform": platform, "account": account, "post_id": post_id,
                "title": draft["title"], "images": len(images), "status": "review",
                "engine": draft.get("engine"), "slot": slot_name, "review": rv.get("total"),
                "writer": meta.get("writer")}

    res = publish_stage.publish(post_id, draft, images, account_conf, slot_name, run_id,
                                dry=dry, immediate=immediate)
    if res["status"] == "failed":
        notify.notify("publish_failed", f"{platform}/{account} 发布失败：{draft['title']}",
                      {"error": res.get("error")})
    return {"platform": platform, "account": account, "post_id": post_id,
            "title": draft["title"], "images": len(images), "engine": draft.get("engine"),
            "slot": slot_name, **res}


def _stock_count(platform: str | None = None) -> int:
    if platform:
        row = db.one("SELECT COUNT(*) c FROM posts WHERE status='stock' AND platform=?", (platform,))
    else:
        row = db.one("SELECT COUNT(*) c FROM posts WHERE status='stock'")
    return int(row["c"]) if row else 0


def _take_stock(platform: str, account: str):
    """取一条存货：连载优先，其余按 FIFO。

    为什么连载要插队：库存里已经躺了 30 条散点稿，如果只按入库顺序取，
    系列的第一集要等十来天才发得出去，等于永远开不了连载。
    同一批系列稿内部仍按 id 升序，所以各条线还是 之一 → 之二 正常推进。
    """
    rows = db.all_rows(
        "SELECT * FROM posts WHERE platform=? AND account=? AND status='stock' ORDER BY id",
        (platform, account),
    )
    if not rows:
        return None
    for r in rows:
        try:
            if json.loads(r["meta"] or "{}").get("series"):
                return r
        except (TypeError, ValueError):
            continue
    return rows[0]


def _publish_stock(row, a: dict, run_id: str, dry: bool, immediate: bool,
                   fallback_slot: str) -> dict | None:
    """把一条存货按配额发出去；素材丢了返回 None 让调用方现做。"""
    images = json.loads(row["images"] or "[]")
    if not images or not all(Path(p).exists() for p in images):
        db.log("warn", "cycle", "存货素材缺失，跳过并改为现做", {"post_id": row["id"]})
        return None
    meta = json.loads(row["meta"] or "{}")
    draft = {
        "title": row["title"], "body": row["body"],
        "tags": json.loads(row["tags"] or "[]"), "engine": meta.get("engine"),
    }
    res = publish_stage.publish(row["id"], draft, images, a, meta.get("slot") or fallback_slot,
                                run_id, dry=dry, immediate=immediate)
    return {"platform": a["platform"], "account": a["account"], "post_id": row["id"],
            "title": row["title"], "images": len(images), "engine": meta.get("engine"),
            "slot": meta.get("slot") or fallback_slot, "from_stock": True, **res}


def cmd_cycle(args) -> int:
    db.init()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    quota = int(args.quota or cfg().get("pacing.daily_quota", 2))
    done_today = _today_count()
    if getattr(args, "dry", False):
        dry = True                      # 显式演练，方便验证取货链路又不真发
    else:
        dry = bool(cfg().get("pacing.dry_run", True)) if not args.live else False

    print(f"轮次 {run_id}  今日已发 {done_today}/{quota}  库存 {_stock_count()} 条  "
          f"{'【DRY-RUN 不真发】' if dry else '【真实发布】'}")

    results = []
    accounts = cfg().enabled_accounts(args.platform)
    for a in accounts:
        for _ in range(args.count):
            if done_today >= quota:
                notify.notify("quota_exceeded", f"今日配额已满（{quota}），本轮停止")
                break
            gap = cfg().get("pacing.min_gap_minutes", 90)
            last = _last_post_at(a["platform"], a["account"])
            if last and not args.force and (datetime.now().astimezone() - last).total_seconds() < gap * 60:
                print(f"  {a['platform']}/{a['account']} 距上条不足 {gap} 分钟，跳过")
                continue
            try:
                # 优先消耗库存：白天批量生成，按天定量投放，比临时赶稿稳
                r = None
                if not getattr(args, "fresh", False):
                    row = _take_stock(a["platform"], a["account"])
                    if row:
                        r = _publish_stock(row, a, run_id, dry,
                                           bool(getattr(args, "now", False)), args.slot)
                if r is None:
                    r = _run_one(a, run_id, args.slot, dry, immediate=bool(getattr(args, "now", False)))
                results.append(r)
                done_today += 1
                tag = "库存" if r.get("from_stock") else "现做"
                print(f"  ✓ {r.get('platform')}/{r.get('account')} #{r.get('post_id')} "
                      f"{r.get('title','')} [{r.get('status')}] 图{r.get('images',0)}张 "
                      f"{tag} 引擎={r.get('engine')} 时段={r.get('slot')}")
            except Exception as e:  # noqa: BLE001
                notify.notify("publish_failed", f"{a['platform']}/{a['account']} 环节异常：{e}")
                print(f"  ✗ {a['platform']}/{a['account']} 失败：{e}")
                results.append({"platform": a["platform"], "status": "error", "error": str(e)})

    summary = {"run_id": run_id, "dry_run": dry, "results": results, "at": db.now()}
    (cfg().run_dir(run_id) / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n本轮完成：成功 {sum(1 for r in results if r.get('status') in ('published','queued'))} / "
          f"{len(results)}    剩余库存 {_stock_count()} 条    明细：data/runs/{run_id}/summary.json")
    return 0


def cmd_stock(args) -> int:
    """批量备货：只出选题+文案+图集，不发。投放时由 cycle 按配额消耗。"""
    db.init()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    max_stock = int(args.max_stock or cfg().get("pacing.max_stock", 60))
    made, skipped, manual = 0, 0, 0

    print(f"备货轮次 {run_id}  目标 {args.count} 条  库存上限 {max_stock}")
    accounts = cfg().enabled_accounts(args.platform)
    for _ in range(args.count):
        for a in accounts:
            if _stock_count() >= max_stock:
                print(f"  库存已达上限 {max_stock}，停止备货")
                return 0
            try:
                r = _run_one(a, run_id, args.slot, dry=True, mode="stock")
                if r.get("status") == "stock":
                    made += 1
                    print(f"  ✓ #{r['post_id']} [{r['platform']}] {r['title']} "
                          f"图{r['images']}张 引擎={r.get('engine')} 审稿={r.get('review')}/12")
                elif r.get("status") == "review":
                    manual += 1
                    print(f"  ! #{r['post_id']} [{r['platform']}] {r['title']} "
                          f"审稿 {r.get('review')}/12 未过，已压住待发人工")
                else:
                    skipped += 1
                    print(f"  · 跳过：{r}")
            except Exception as e:  # noqa: BLE001
                skipped += 1
                db.log("error", "stock", f"备货失败 {a['platform']}/{a['account']}：{e}")
                print(f"  ✗ {a['platform']}/{a['account']} 失败：{e}")
    print(f"\n备货完成：入库 {made} 条，待人工 {manual} 条，跳过 {skipped} 条，"
          f"当前库存 {_stock_count()} 条")
    return 0


def cmd_metrics(args) -> int:
    db.init()
    if args.csv:
        n = metrics_stage.import_csv(Path(args.csv))
        print(f"已导入 {n} 条")
        return 0
    total = 0
    for a in cfg().enabled_accounts(args.platform):
        r = metrics_stage.capture(a["platform"], a["account"])
        print(f"  {a['platform']}/{a['account']}: captured={r['captured']} err={r['error'] or '-'}")
        if r["error"] == "login_expired":
            notify.notify("login_expired", f"{a['platform']} 登录态失效，需要重新扫码")
        total += r["captured"]
    print(f"合计回采 {total} 条")
    return 0


def cmd_learn(args) -> int:
    db.init()
    r = learn_stage.run(dry_run=args.dry_run)
    print(f"样本 {r['samples']} 条，调整臂 {len(r['changed'])} 个" + ("（演练，未落盘）" if r["dry_run"] else ""))
    for c in r["changed"][:20]:
        print(f"  {c['arm']:22s} n={c['n']:<3d} 平均奖励={c['mean_reward']}")
    return 0


def cmd_review(args) -> int:
    """审稿闸门拦下来的稿子在这里人工过一遍。

    为什么需要它：闸门只能拦"明显不行"的，最后拍板还是要人眼；
    但这条命令让拍板变成 30 秒的事——列出来、放行或丢弃，不用开数据库。
    放行的稿子回到 stock，等下一次投放正常取走。
    """
    db.init()
    ids = [int(x) for x in str(args.ok or "").split(",") if x.strip().isdigit()]
    drops = [int(x) for x in str(args.drop or "").split(",") if x.strip().isdigit()]
    # exec_sql 返回的是 lastrowid，UPDATE 拿不到影响行数，所以先查状态再改
    for pid, new_status, label in ([(i, "stock", "放行 → stock") for i in ids]
                                   + [(i, "dropped", "丢弃") for i in drops]):
        row = db.one("SELECT status FROM posts WHERE id=?", (pid,))
        if not row:
            print(f"  #{pid} 不存在")
        elif row["status"] != "review":
            print(f"  #{pid} 当前是 {row['status']}，不在待审列表，未改动")
        else:
            db.update_post(pid, status=new_status)
            print(f"  #{pid} {label}")
    if ids or drops:
        return 0

    if args.show:
        row = db.one("SELECT * FROM posts WHERE id=?", (int(args.show),))
        if not row:
            print("没有这条")
            return 1
        m = json.loads(row["meta"] or "{}")
        print(f"#{row['id']} [{row['platform']}] {row['title']}")
        print(f"审稿 {m.get('review_total')}/12  模型={m.get('writer')}  角度={m.get('angle')}"
              f"  连载={m.get('series')}之{m.get('part')}")
        for i in (m.get("review_issues") or []):
            print(f"  问题：{i}")
        print("\n正文：\n" + (row["body"] or ""))
        print("\n图集：")
        for p in json.loads(row["images"] or "[]"):
            print("  " + p)
        return 0

    rows = db.all_rows(
        "SELECT id, platform, title, meta FROM posts WHERE status='review' ORDER BY id")
    stock = _stock_count()
    print(f"待人工审稿 {len(rows)} 条（库存 {stock} 条正常可发）")
    for r in rows:
        m = json.loads(r["meta"] or "{}")
        print(f"  #{r['id']:>3} [{r['platform']:<11}] {m.get('review_total')}/12  "
              f"{m.get('writer') or m.get('engine')}  {r['title']}")
    if rows:
        print("\n看正文：review --show 66    放行：review --ok 66    丢弃：review --drop 66")
    return 0


def cmd_redo(args) -> int:
    """原地重做某几条稿子（保留 id、平台、连载集数）。

    为什么需要：换主写模型、或者某条被挑出毛病时，正确动作是"这一集重写一遍"，
    而不是把它标成失败——失败会让连载跳号，也留下一堆没人看的图和记录。
    """
    db.init()
    ids = [int(x) for x in str(args.ids or "").split(",") if x.strip().isdigit()]
    if not ids:
        print("用法：redo --ids 72,73")
        return 1
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    print(f"重做轮次 {run_id}")
    for pid in ids:
        row = db.one("SELECT * FROM posts WHERE id=?", (pid,))
        if not row:
            print(f"  #{pid} 不存在")
            continue
        meta = json.loads(row["meta"] or "{}")
        platform, account = row["platform"], row["account"]
        acc_conf = next((a for a in cfg().get("accounts", [])
                         if a.get("platform") == platform and a.get("account") == account), {})
        topic = {
            "platform": platform, "account": account,
            "keyword": meta.get("keyword", row["title"]),
            "angle": meta.get("angle", "清单体干货"),
            "title_form": meta.get("title_form") or topic_stage.sample_arm("title_form")["name"],
            "niche": acc_conf.get("niche", ""),
        }
        if meta.get("series"):
            topic.update(topic_stage.episode_ctx(platform, account, meta["series"],
                                                 int(meta.get("part") or 1)))
        try:
            draft = copy_stage.write(topic, platform, acc_conf)
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ #{pid} 写稿失败：{e}")
            continue
        images = visual_stage.build(draft, topic, acc_conf,
                                    cfg().run_dir(run_id) / f"{platform}_{account}" / f"p{pid}")
        rv = draft.get("review") or {}
        engine = str(draft.get("engine") or "")
        meta.update({
            "keyword": topic["keyword"], "angle": topic["angle"], "title_form": topic["title_form"],
            "engine": engine, "writer": engine.split(":", 1)[1] if engine.startswith("llm:") else engine,
            "run_id": run_id, "redone_at": db.now(),
        })
        if rv:
            meta.update(review_total=rv.get("total"), review_pass=bool(rv.get("pass")),
                        review_issues=rv.get("issues"))
        if meta.get("series"):
            meta.update(series=topic["series"], part=topic.get("part"),
                        part_total=topic.get("part_total"))
        manual = bool(rv) and not rv.get("pass")
        new_status = "review" if manual else ("stock" if row["status"] in ("stock", "review", "draft") else row["status"])
        db.update_post(
            pid, title=draft["title"], body=draft["body"],
            tags=json.dumps(draft.get("tags", []), ensure_ascii=False),
            images=json.dumps(images, ensure_ascii=False),
            meta=json.dumps(meta, ensure_ascii=False),
            status=new_status, run_id=run_id,
        )
        print(f"  {'!' if manual else '✓'} #{pid} [{platform}] {draft['title']} "
              f"图{len(images)}张 引擎={engine} 审稿={rv.get('total', '-')}/12 → {new_status}")
    pend = db.one("SELECT COUNT(*) c FROM posts WHERE status='review'")
    print(f"\n当前库存 {_stock_count()} 条，待人工 "
          f"{int(pend['c']) if pend else 0} 条（明细看 report / review）")
    return 0


def _bank_summary() -> str:
    """内容银行总览：连载进度、引擎构成、审稿分。report 用。"""
    rows = db.all_rows("SELECT id, platform, meta FROM posts WHERE status='stock' ORDER BY id")
    lines: dict = {}
    eng: dict = {}
    scores: list[float] = []
    loose = 0
    for r in rows:
        m = json.loads(r["meta"] or "{}")
        e = str(m.get("engine") or "")
        key = "claude-sonnet" if "sonnet" in e else ("其他模型" if e.startswith("llm") else "模板兜底")
        eng[key] = eng.get(key, 0) + 1
        if m.get("review_total") is not None:
            scores.append(float(m["review_total"]))
        if m.get("series"):
            lines.setdefault((r["platform"], m["series"]), set()).add(int(m.get("part") or 0))
        else:
            loose += 1
    out = [f"内容银行：{_stock_count()} 条（连载 {sum(len(v) for v in lines.values())} / 散点 {loose}）",
           "  引擎构成：" + "  ".join(f"{k}={v}" for k, v in sorted(eng.items()))]
    if scores:
        out.append(f"  审稿分：n={len(scores)} 均分 {sum(scores)/len(scores):.1f}/12 最低 {min(scores):.0f}")
    if lines:
        out.append("  连载进度：")
        for (plat, name), parts in sorted(lines.items()):
            out.append(f"    {plat:<11} {name:<6} 第 {sorted(parts)} 集")
    return "\n".join(out)


def cmd_report(args) -> int:
    db.init()
    print(learn_stage.report(args.top))
    print("\n" + _bank_summary())
    pend = db.one("SELECT COUNT(*) c FROM posts WHERE status='review'")
    n = int(pend["c"]) if pend else 0
    print(f"\n待人工审稿：{n} 条" + ("" if n else "（闸门没拦下东西，正常）"))
    if n:
        print("  查看：python -m app.cli review      放行：review --ok ID      丢弃：review --drop ID")
    return 0


def cmd_daemon(args) -> int:
    db.init()
    print(f"常驻模式：每 {args.every} 分钟跑一轮闭环。Ctrl+C 退出。")
    while True:
        try:
            cmd_cycle(argparse.Namespace(platform=args.platform, count=1,
                                        slot="12:00-13:30", live=False))
            time.sleep(60)
            cmd_metrics(argparse.Namespace(platform=None, csv=None))
            cmd_learn(argparse.Namespace(dry_run=False))
        except KeyboardInterrupt:
            print("已停止")
            return 0
        except Exception as e:  # noqa: BLE001
            notify.notify("publish_failed", f"daemon 轮次异常：{e}")
            print(f"轮次异常：{e}")
        time.sleep(max(60, args.every * 60))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mediaforge", description="自媒体全自动流水线")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("doctor"); sp.set_defaults(fn=cmd_doctor)
    sp = sub.add_parser("plan")
    sp.add_argument("--platform"); sp.add_argument("--count", type=int, default=3)
    sp.set_defaults(fn=cmd_plan)

    sp = sub.add_parser("cycle")
    sp.add_argument("--platform")
    sp.add_argument("--count", type=int, default=1)
    sp.add_argument("--slot", default="12:00-13:30")
    sp.add_argument("--live", action="store_true", help="忽略 dry_run 配置，真实发布")
    sp.add_argument("--quota", type=int, default=None, help="临时覆盖今日上限")
    sp.add_argument("--force", action="store_true", help="忽略两条之间的最短间隔")
    sp.add_argument("--now", action="store_true",
                    help="立即发布，不走平台定时（--live 时默认按当前时段定时）")
    sp.add_argument("--fresh", action="store_true", help="忽略库存，现做现发")
    sp.add_argument("--dry", action="store_true", help="强制演练，验证链路但不真发")
    sp.set_defaults(fn=cmd_cycle)

    sp = sub.add_parser("stock")
    sp.add_argument("--platform")
    sp.add_argument("--count", type=int, default=10, help="本轮备货条数（多账号轮转）")
    sp.add_argument("--max-stock", type=int, default=None, help="库存上限，到了就停")
    sp.add_argument("--slot", default="12:00-13:30")
    sp.set_defaults(fn=cmd_stock)

    sp = sub.add_parser("metrics")
    sp.add_argument("--platform"); sp.add_argument("--csv")
    sp.set_defaults(fn=cmd_metrics)

    sp = sub.add_parser("learn")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(fn=cmd_learn)

    sp = sub.add_parser("report")
    sp.add_argument("--top", type=int, default=20)
    sp.set_defaults(fn=cmd_report)

    sp = sub.add_parser("review", help="审稿闸门拦下的稿子：列出 / 看正文 / 放行 / 丢弃")
    sp.add_argument("--show", type=int, default=None, help="打印某条的正文与图集")
    sp.add_argument("--ok", default=None, help="放行回库存，例：66,67")
    sp.add_argument("--drop", default=None, help="丢弃，例：68")
    sp.set_defaults(fn=cmd_review)

    sp = sub.add_parser("redo", help="原地重做指定条目（换模型或改口径后用）")
    sp.add_argument("--ids", required=True, help="例：72,73")
    sp.set_defaults(fn=cmd_redo)

    sp = sub.add_parser("daemon")
    sp.add_argument("--every", type=int, default=180)
    sp.add_argument("--platform")
    sp.set_defaults(fn=cmd_daemon)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
