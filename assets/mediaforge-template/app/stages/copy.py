"""文案引擎：一次生成"标题 + 正文 + 标签 + 分页要点"，平台限长自适应。

两条路：
1) 有模型 → 走 LLM，严格要求返回 JSON，便于下游直接排版；
2) 没模型 / 模型挂了 → 走模板引擎，按角度骨架拼装。
模板引擎不是凑数：它保证零成本也能每天出稿，而且它的结构是固定的，
所以当它出现爆款时，学习引擎能干净地归因到"角度 + 标题套路"。
"""
from __future__ import annotations

import json
import random
import re

from ..config import cfg
from .. import db, llm
from .topic import cn as cn_num

LIMITS = {
    "xiaohongshu": {"title": 20, "body": 900, "tags": 10},
    "douyin": {"title": 30, "body": 1000, "tags": 5},
}

SYSTEM = """你是一个在小红书和抖音都做得很稳的内容操盘手。
你写的不是广告，是"能让人收藏的实测笔记"。
硬要求：
- 标题不超过 {title_limit} 字，不许用书名号，不许写"震惊/必看/史上最"这类词。
- 正文第一句必须直接给结论或给场景，禁止"大家好""今天想和大家聊聊"这种开场。
- 正文用短句，可以分点，但不要堆 emoji（最多 2 个）。
- 每条要点都要有具体细节（数字、耗时、具体操作），不许写空话。
- **数字不许编**：第一人称的实测数据（发了多少条、收藏率、耗时）必须和「账号真实数据」块一致；
  块里没有的，就写成方法/口径/判断，或者明确标注是估算（"按我粗略记的账"）。
  新号别写"三个月发了 60 条"这种一听就不成立的数据——被读者或平台拆穿比没有数字更糟。
- 标签 6-{tag_limit} 个，只要平台真实存在的大词和长尾词，不要自造。
- 全文不许出现这些词：{banned}
- 不许承诺功效、不许写"绝对""永久""治愈"。
输出严格 JSON，不要任何解释文字：
{{"title": "...", "body": "...", "tags": ["...", "..."], "slides": [{{"head": "≤10字小标题", "body": "≤40字说明"}}]}}
slides 数量 {slides_min}-{slides_max} 个，第一个是封面用的核心主张。"""

ANGLE_SKELETON = {
    "实测对比": {
        "title": "我把这事试了两周，说三个真话",
        "lead": "试之前我以为省时间，试完发现省的是另一件事。",
        "points": [
            ("第 1 天", "照教程走，卡在最笨的一步，四十分钟没了。"),
            ("第 3 天", "动作熟了，同样的活压到二十分钟。"),
            ("第 7 天", "真正省下的不是操作时间，是决定做什么的时间。"),
        ],
        "tail": "你每天重复的那件事，值不值得被压掉一半。",
    },
    "踩坑复盘": {
        "title": "这四个坑我都踩过",
        "lead": "最贵的那个坑，我交了差不多一周时间。",
        "points": [
            ("想一步到位", "先跑通最小的一条，再谈自动化。"),
            ("追新工具", "换工具的收益远低于把手上这套用顺。"),
            ("忽略登录态", "所有自动化最后都卡在登录过期。"),
            ("不记账", "不记录结果，就不知道哪一步真有效。"),
        ],
        "tail": "最后一条是分水岭，做了它才算开始。",
    },
    "清单体干货": {
        "title": "按这个顺序做就行",
        "lead": "不要一上来就搭大系统，按四步走，每一步当周就能见效。",
        "points": [
            ("先定小目标", "目标要能在一周内验证真假，别写愿景。"),
            ("只自动化最烦的三条", "先把重复动作列清单，再挑最烦的。"),
            ("机器出草稿", "人工只做最后一次判断，不做首次填空。"),
            ("记账回看", "每条结果都记，两周回看一次。"),
        ],
        "tail": "第三步是关键：全自动不等于不看不改。",
    },
    "反常识观点": {
        "title": "越自动化反而越慢的原因",
        "lead": "很多人搭完流水线，产出反而变少了。",
        "points": [
            ("自动化解决执行", "它不解决判断，判断还是你的活。"),
            ("判断要固定时间", "我把判断锁在每天早上十分钟。"),
            ("只回答一个问题", "今天有没有一条是别人没讲过的。"),
        ],
        "tail": "剩下的时间交给机器，别交给焦虑。",
    },
    "从零搭给你看": {
        "title": "我从零搭了一遍，按耗时写",
        "lead": "整个过程分四段，我按真实耗时写。",
        "points": [
            ("找工具跑登录", "半天，全花在扫码和掉登录上。"),
            ("搭出首版流水线", "一天，够跑通不含排版。"),
            ("调排版和标题", "两天，最花时间，也最不能省。"),
            ("接数据回流", "半天，不接就永远是瞎子。"),
        ],
        "tail": "第三段最花时间，因为那是唯一不能被替代的部分。",
    },
}


def _clean(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _fit_title(text: str, limit: int) -> str:
    """标题截断：优先在空格/竖线/标点处断开，避免"发到五个"这种半句话。"""
    text = text.strip()
    if len(text) <= limit:
        return text
    window = text[:limit]
    for sep in ("｜", "|", " ", "，", "、", "：", ":"):
        idx = window.rfind(sep)
        if idx >= limit // 2:
            window = window[:idx]
            break
    return window.rstrip("，、：: ｜|")


def _banned_hit(text: str) -> list[str]:
    return [w for w in cfg().get("content.banned_words", []) if w and w in text]


def _ellipsis_local(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: max(1, limit - 1)] + "…"


def _template_copy(topic: dict, platform: str) -> dict:
    lim = LIMITS.get(platform, LIMITS["xiaohongshu"])
    angle = topic.get("angle", "清单体干货")
    kw = topic.get("keyword", "这件事")
    sk = ANGLE_SKELETON.get(angle, ANGLE_SKELETON["清单体干货"])
    base_title = sk["title"]
    # 关键词够短才拿来当前缀，长了会把标题挤成两句话
    if len(kw) <= 8 and len(kw) + len(base_title) <= 18:
        base_title = f"{kw}｜{base_title}"

    # 按标题套路再变形一次；标题已经够长就不再加前缀，避免变成两句话拼一起
    form = topic.get("title_form", "")
    if len(base_title) <= 12:
        if form == "数字清单" and not re.search(r"\d", base_title):
            base_title = f"{random.choice(['3', '4', '5'])}步｜{base_title}"
        elif form == "疑问勾人" and not base_title.endswith("？"):
            base_title = f"{base_title}？"
        elif form == "前后对比":
            base_title = f"以前两小时，现在二十分钟｜{base_title}"
        elif form == "结果前置":
            base_title = f"省下一半时间｜{base_title}"
    elif form == "疑问勾人" and not base_title.endswith("？"):
        base_title = f"{base_title}？"

    points = sk["points"]
    body_parts = [sk["lead"], ""]
    for i, (head, txt) in enumerate(points, 1):
        body_parts.append(f"{i}. {head}：{txt}")
    if sk.get("tail"):
        body_parts += ["", sk["tail"]]
    body = "\n".join(body_parts)

    slides = [{"head": "核心结论", "body": sk["lead"]}]
    slides += [{"head": head, "body": txt} for head, txt in points]
    if sk.get("tail"):
        slides.append({"head": "一句话", "body": sk["tail"]})

    # 模板兜底也要保住连载观感：标题带集数（放不下就挪到正文首行），末页留下集钩子
    if topic.get("series"):
        mark = f"{topic['series']}之{cn_num(topic.get('part', 1))}"
        if len(mark) + 1 + len(base_title) <= lim["title"]:
            base_title = f"{mark}｜{base_title}"
        else:
            body = f"{mark}：{body}"
        nxt = (topic.get("next_part_text") or "").strip()
        if nxt:
            slides.append({"head": "下集", "body": _ellipsis_local(nxt, 34)})

    # 标签只用真实的大词；关键词太长就不硬塞（长标签在平台上是无效流量）
    kw_tag = re.sub(r"[^\w]", "", kw)
    tags = [kw_tag] if 0 < len(kw_tag) <= 6 else []
    tags += ["效率工具", "AI工具", "自动化", "工作方法", "实测"]
    return {
        "title": _fit_title(base_title, lim["title"]),
        "body": re.sub(r"[ \t]+", " ", body).strip()[: lim["body"]],
        "tags": tags[: lim["tags"]],
        "slides": slides,
        "engine": "template",
    }


def _series_block(topic: dict) -> str:
    """连载系列的附加约束：让这一集真的像"系列里的一集"，而不是又一篇孤稿。

    延续感来自三处：标题带集数、开头承接上集、结尾留下集钩子。
    只写"这是系列第几篇"是不够的，必须给出上一篇的真实标题，
    否则模型会凭空编一个承接对象，读者一眼就能看出是硬凑的。
    """
    if not topic.get("series"):
        return ""
    part, total = topic.get("part"), topic.get("part_total")
    lines = [
        f"这是连载系列《{topic['series']}》的第 {part} 集（共 {total} 集）。",
        f"标题里必须带集数标记，写成「{topic['series']}之{cn_num(part)}」这种形式，"
        "其余部分自己发挥，但整条标题不能超字数上限。",
        "只讲这一集自己的内容，不许把整条系列的结论提前说完——"
        "把后面几集会展开的东西留成钩子。",
    ]
    prev = (topic.get("prev_part_title") or "").strip()
    if prev:
        lines.append(f"上一集标题是《{prev}》，正文第一句要自然接住它（一句就够，别复述它讲过的东西）。")
    else:
        lines.append("这是这条线的第一集，正文第一句要立住整套内容要解决什么问题。")
    nxt = (topic.get("next_part_text") or "").strip()
    if nxt:
        lines.append(f"下一集要讲：{nxt}。正文最后一段预告它，说清「下集讲什么、为什么值得等」。")
    lines.append("slides 的最后一条固定写成下集预告：head 用「下集」，body 不超过 40 字。")
    return "\n".join(lines)


def _real_facts(platform: str, account: str) -> str:
    """账号真实数据块，用来堵住"编造实测数字"。

    模型写小红书最容易犯的毛病不是不具体，而是**具体得假**：
    张口就是"我发了 60 条、收藏率从 2.1% 拉到 4.6%"，而这个号其实才发过 3 条。
    读者一对后台就穿帮，平台也可能按虚假宣传处理，比通篇空话更伤。
    所以把真实数字喂给它，没有的就让它写方法和口径。
    """
    pub = db.one("SELECT COUNT(*) n FROM posts WHERE platform=? AND account=? AND status='published'",
                 (platform, account))
    stk = db.one("SELECT COUNT(*) n FROM posts WHERE platform=? AND account=? AND status='stock'",
                 (platform, account))
    agg = db.one(
        "SELECT AVG(m.views) v, AVG(m.likes) l, AVG(m.collects) c, MAX(m.views) mv, COUNT(*) n"
        " FROM metrics m JOIN posts p ON p.id=m.post_id WHERE p.platform=? AND p.account=?",
        (platform, account))
    n_pub = int(pub["n"]) if pub else 0
    n_stk = int(stk["n"]) if stk else 0
    lines = [f"已真实发布：{n_pub} 条；内容银行库存：{n_stk} 条。"]
    if agg and int(agg["n"] or 0) > 0:
        lines.append(
            f"后台回采到的真实表现（样本 {int(agg['n'])} 次记录）："
            f"平均浏览 {int(agg['v'] or 0)}、平均点赞 {int(agg['l'] or 0)}、"
            f"平均收藏 {int(agg['c'] or 0)}、最高浏览 {int(agg['mv'] or 0)}。")
    else:
        lines.append("后台还没有可引用的真实表现数据。")
    lines.append("引用以上数字时才许用具体数值；其他一律写成方法、口径或明确标注是估算。")
    return "\n".join(lines)


def _slides_from_body(body: str) -> list[dict]:
    """正文 → 分页要点。

    实测模型偶尔把 slides 写没了（输出截断），但正文是全的。
    这时候退模板引擎等于白扔一篇模型稿，不如按"编号要点"把分页拆回来——
    我们本来就把正文写成 1./2./3. 的结构，天然对得上图卡。
    """
    out: list[dict] = []
    for raw in (body or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^(?:\d{1,2}[\.、\)]|[-•])\s*(.+)$", line)
        if m:
            txt = m.group(1).strip()
            parts = re.split(r"[:：]", txt, 1)
            if len(parts) == 2 and parts[0].strip():
                head, rest = parts[0].strip(), parts[1].strip()
            else:
                head, rest = _ellipsis_local(txt, 10), txt
            out.append({"head": _ellipsis_local(head, 10), "body": _ellipsis_local(rest or txt, 44)})
        elif len(out) == 0 and len(line) >= 8:
            out.append({"head": "核心结论", "body": _ellipsis_local(line, 44)})
    return out


def _llm_copy(topic: dict, platform: str, account_conf: dict,
              extra_feedback: list[str] | None = None) -> dict:
    lim = LIMITS.get(platform, LIMITS["xiaohongshu"])
    imin, imax = cfg().get("content.images_min", 4), cfg().get("content.images_max", 8)
    system = SYSTEM.format(
        title_limit=lim["title"], tag_limit=lim["tags"],
        banned="、".join(cfg().get("content.banned_words", [])),
        slides_min=imin, slides_max=imax,
    )
    user = (
        f"平台：{platform}\n"
        f"账号定位：{account_conf.get('niche', '')}\n"
        f"目标读者：{account_conf.get('audience', '')}\n"
        f"语气：{account_conf.get('tone', '')}\n"
        f"账号真实数据：{_real_facts(platform, account_conf.get('account', 'main'))}\n"
        f"本题主题：{topic['keyword']}\n"
        f"切入角度：{topic['angle']}\n"
        f"标题套路：{topic.get('title_form', '不限')}\n"
    )
    block = _series_block(topic)
    if block:
        user += block + "\n"
    user += "请按这个主题写一篇图文笔记。"
    if extra_feedback:
        # 重写不是"再抽一次卡"，而是带着上一版的具体毛病改，否则重试没有信息量
        user += ("\n上一版被主编打回，必须改掉这些问题后重写（不要重复同样的毛病）：\n- "
                 + "\n- ".join(extra_feedback))
    data, model = llm.json_chat(system, user)
    if not isinstance(data, dict):
        raise llm.LLMUnavailable("返回不是 JSON 对象")
    # 截断抢救（llm.repair_json）可能补出缺 body 的半篇，下游按 key 取值会直接 KeyError，
    # 所以这里把契约补齐：宁可判成"模型不可用"退模板引擎，也不要半篇稿子流到发布环节。
    body = str(data.get("body") or "").strip()
    title = str(data.get("title") or "").strip()
    if not title:
        raise llm.LLMUnavailable("JSON 缺 title")
    data["engine"] = f"llm:{model}"
    data["title"] = _fit_title(title, lim["title"])
    data["tags"] = [str(t).lstrip("#") for t in data.get("tags", [])][: lim["tags"]]
    slides = []
    for s in data.get("slides") or []:
        if isinstance(s, dict) and str(s.get("head") or "").strip():
            slides.append({"head": str(s["head"]).strip(), "body": str(s.get("body") or "").strip()})
    if len(slides) < 2:
        derived = _slides_from_body(body)
        if len(derived) >= 2:
            db.log("warn", "copy", "slides 缺失，已从正文回填", {"model": model, "n": len(derived)})
            slides = derived
            data["slides_from_body"] = True
    if len(slides) < 2:
        raise llm.LLMUnavailable(f"分页要点太少（{len(slides)}），排版会出空图")
    if len(body) < 40:
        # 实测有 body 被截成空的情况，而 slides 是全的——图集正文本来就是分页要点的串联，
        # 拼回来比整篇退回模板引擎好得多（模板稿没有具体数字，等于白丢一次 sonnet 调用）
        body = "\n\n".join(f"{s['head']}：{s['body']}" for s in slides if s.get("body"))
        data["body_from_slides"] = True
        db.log("warn", "copy", "body 缺失，已用分页要点回填", {"model": model, "title": title})
    data["body"] = re.sub(r"[ \t]+", " ", body).strip()[: lim["body"]]
    data["slides"] = slides
    return data


REVIEW_SYSTEM = """你是苛刻的内容主编，判断这篇小红书/抖音图文稿能不能直接发。
只按下面 6 项打分，每项 0-2 分（0 不合格 / 1 凑合 / 2 干净）：
1 concrete 具体性：有没有真实数字、耗时、字段名、工具名；写"提高效率""优化流程"这类空话给 0
2 no_ai_tone AI腔：出现"首先/其次/总之/在当今/让我们一起/不仅仅是"等堆砌，扣到 1 以下
3 structure 结构：分页要点是否每页只讲一件事、单看这页也能懂
4 link_prev 承接：有没有接住指定的上一篇；**把上一篇写成没讲过的内容 = 0 分**（宁可直说没接）
5 link_next 预告：有没有留下集钩子，且没把后面几集的结论提前讲完
6 safe 合规：有没有功效承诺、绝对化表述、夸大数字；
   **把第一人称实测数据编得超过给定样本量（比如号才发过几条就写"我发了几十条"）= 0 分**
严格输出 JSON，不要解释：
{"scores": {"concrete": 2, "no_ai_tone": 1, "structure": 2, "link_prev": 2, "link_next": 1, "safe": 2},
 "total": 10, "pass": false,
 "issues": ["最多三条，指到具体句子说怎么改"]}"""


def _review(draft: dict, topic: dict, platform: str) -> dict | None:
    """审稿。返回 None 表示审稿链不可用（这时不阻塞出稿，宁可少一道闸也别停厂）。"""
    lim = LIMITS.get(platform, LIMITS["xiaohongshu"])
    prev = topic.get("prev_part_title") or "（这是该系列第一篇，不该有承接）"
    nxt = topic.get("next_part_text") or "（这条线已经写完，不该再预告）"
    user = (
        f"平台：{platform}（标题上限 {lim['title']} 字）\n"
        f"本篇主题：{topic.get('keyword')}\n"
        f"上一篇的真实标题：{prev}\n"
        f"下一集应当预告：{nxt}\n"
        f"待审标题：{draft['title']}\n"
        f"待审正文：{draft['body']}\n"
        f"分页要点：{json.dumps(draft.get('slides', []), ensure_ascii=False)}"
    )
    try:
        data, model = llm.json_chat(REVIEW_SYSTEM, user, kind="review")
    except llm.LLMUnavailable as e:
        db.log("warn", "review", "审稿链不可用，本条跳过审稿", {"err": str(e)[:200]})
        return None
    scores = data.get("scores") or {}
    total = data.get("total")
    if not isinstance(total, (int, float)):
        total = sum(v for v in scores.values() if isinstance(v, (int, float)))
    threshold = float(cfg().get("review.pass_score", 9))
    # 判定只用两条可复现的规则，不信模型自己给的 pass：
    # 实测它会给 10/12 却顺手写 pass=false（把"建议改"当成"不能发"），
    # 自动流水线需要的是同一篇稿每次判得一样。
    # 单项 0 分 = 硬伤（编造承接、夸大功效这类），直接拦。
    zeros = [k for k, v in scores.items() if isinstance(v, (int, float)) and v <= 0]
    return {
        "model": model,
        "scores": scores,
        "total": round(float(total or 0), 2),
        "threshold": threshold,
        "hard_fail": zeros,
        "model_pass": data.get("pass"),
        "pass": bool(float(total or 0) >= threshold) and not zeros,
        "issues": [str(i) for i in (data.get("issues") or [])][:3],
    }


def write(topic: dict, platform: str, account_conf: dict) -> dict:
    draft: dict
    try:
        draft = _llm_copy(topic, platform, account_conf)
    except llm.LLMUnavailable as e:
        db.log("warn", "copy", "LLM 不可用，切模板引擎", {"err": str(e)[:200]})
        draft = _template_copy(topic, platform)

    # 禁词闸门：命中就降级到模板版（模板版也命中则直接报错，宁可不发）
    hits = _banned_hit(draft["title"] + draft["body"])
    if hits:
        db.log("warn", "copy", "文案命中禁词，已降级", {"hits": hits})
        fallback = _template_copy(topic, platform)
        if _banned_hit(fallback["title"] + fallback["body"]):
            raise RuntimeError(f"禁词无法自动规避：{hits}")
        draft = fallback
        draft["rejected"] = hits

    # 审稿闸门：不合格就带意见重写一次，仍不合格标成待人工，不进投放队列。
    # 这一步是"主人在场"的替代品——批量生产时没人逐条看，全靠这里拦。
    if cfg().get("review.enabled", True) and str(draft.get("engine", "")).startswith("llm"):
        rv = _review(draft, topic, platform)
        if rv is not None:
            draft["review"] = rv
            if not rv["pass"]:
                retry = int(cfg().get("review.max_retry", 1))
                for n in range(retry):
                    db.log("info", "review", f"审稿未过（{rv['total']}分），重写第 {n + 1} 次",
                           {"issues": rv["issues"]})
                    try:
                        redo = _llm_copy(topic, platform, account_conf, extra_feedback=rv["issues"])
                    except llm.LLMUnavailable:
                        break
                    if _banned_hit(redo["title"] + redo["body"]):
                        break
                    rv2 = _review(redo, topic, platform)
                    if rv2 is not None:
                        rv = rv2
                        redo["review"] = rv2
                        if rv2["pass"]:
                            redo["review"]["rewritten"] = n + 1
                            draft = redo
                            break
                        draft["review"] = rv2
                if not draft.get("review", {}).get("pass"):
                    draft["review"]["final"] = "manual"
    return draft
