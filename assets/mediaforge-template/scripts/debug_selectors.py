"""选择器体检：把创作者中心列表页的真实结构打印出来，用来校 config/selectors.yaml。

为什么需要它：平台改版只体现在 DOM 上，肉眼看日志看不出所以然。
跑法：.venv\\Scripts\\python.exe scripts\\debug_selectors.py xiaohongshu
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import cfg  # noqa: E402

CANDIDATES = [
    ".note-item", ".note-card", ".data-item", ".content-card",
    ".note-list .item", "div[class*='note']", "div[class*='card']",
    ".post-item", ".video-card", "li[class*='item']",
    "tr",  # 表格型列表
]


def main(platform: str = "xiaohongshu", account: str = "main") -> None:
    from patchright.sync_api import sync_playwright

    conf = cfg().selectors.get(platform) or {}
    state = ROOT / "tools/social-auto-upload/cookies" / f"{platform}_{account}.json"
    assert state.exists(), f"登录态文件不存在：{state}"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(storage_state=str(state),
                                  viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.goto(conf["list_url"], wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        print("URL:", page.url)
        body = page.inner_text("body")
        print("BODY(前 600 字):")
        print(body[:600])
        print("\n--- 候选选择器命中数 ---")
        for sel in CANDIDATES:
            try:
                n = len(page.query_selector_all(sel))
            except Exception as e:  # noqa: BLE001
                n = f"ERR {e}"
            print(f"{sel:32s} {n}")
        print("\n--- 前 3 个 div[class*='card'] 的文本 ---")
        for i, n in enumerate(page.query_selector_all("div[class*='card']")[:3]):
            try:
                print(f"[{i}] {n.inner_text()[:200]!r}")
            except Exception as e:  # noqa: BLE001
                print(f"[{i}] ERR {e}")
        ctx.close()
        browser.close()


if __name__ == "__main__":
    plat = sys.argv[1] if len(sys.argv) > 1 else "xiaohongshu"
    main(plat)
