#!/usr/bin/env python3
"""secret_scan.py —— 打包/分享前必跑的脱敏自检。

为什么需要它：凭泄露的方式五花八门，靠人眼翻文件一定会漏。
这个脚本把"绝对不能进包"的东西写成规则，跑一遍出报告，
并且**报告里对命中值打码**——否则扫描日志本身就把密钥印出来了。

用法：
    python secret_scan.py <目录> [<目录> ...]        # 扫描
    python secret_scan.py <目录> --strict             # 有高危项就非零退出（CI 用）
    python secret_scan.py <目录> --allow 测试         # 追加白名单关键词

退出码：0 = 干净；1 = 有高危命中；2 = 只有低危/提示级。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


def _j(*parts: str) -> str:
    """把敏感关键词拆开写。扫描器会扫自己的源码，规则字面量必须打散，
    否则它一边查漏一边把自己标成泄露源。"""
    return "".join(parts)


# 平台 cookie 里等价于登录态的字段名
COOKIE_KEYS = [_j("sessi", "onid"), _j("si", "d_tt"), _j("si", "d_guard"), _j("web", "_id"),
               _j("web", "_session"), _j("xsec", "_token"), _j("a1", "="), _j("gid", "="),
               _j("passport_csrf", "_token")]

# ---------------------------------------------------------------- 规则
RULES: list[tuple[str, str, str, re.Pattern]] = [
    ("HIGH", _j("火山", "方舟") + " API Key", "ark-",
     re.compile(r"\bark-[0-9a-f]{4,}(-[0-9a-f]{2,}){2,}\b")),
    ("HIGH", "方舟资源 ID", "apikey-",
     re.compile(r"\bapikey-\d{14}-[0-9a-z]{5}\b")),
    ("HIGH", "OpenAI/网关风格 key", "sk-",
     re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")),
    ("HIGH", "Bearer 令牌", "Bearer",
     re.compile(_j("Bearer\\s+[A-Za-z0-9\\-._~+/]{20,}=*"))),
    ("HIGH", "JWT", "eyJ",
     re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}\b")),
    ("HIGH", "私钥块", "PRIVATE KEY",
     re.compile(_j("-----BEGIN [A-Z ]*", "PRIVATE KEY", "-----"))),
    ("HIGH", "平台 Cookie 会话字段", "cookie",
     re.compile(r"\b(?:" + "|".join(re.escape(k) for k in COOKIE_KEYS) + r")\b")),
    ("HIGH", "Cookie 文件", ".json",
     re.compile(r"(^|[/\\])(cookies?[/\\].*\.json$|.*_cookies?\.json$)"), "path"),
    ("HIGH", "数据库文件", ".db", re.compile(r"\.(db|sqlite3?)$"), "path"),
    ("HIGH", "明文密码赋值", "password",
     re.compile(r"(?i)\b(pass(word|wd)?|secret|token|access_key|api_?key)\b\s*[:=]\s*['\"][^'\"\s]{6,}['\"]")),
    ("MED", "中国手机号", "1[3-9]x", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("MED", "邮箱", "@", re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}")),
    ("MED", "Windows 用户目录", "C:\\Users\\",
     re.compile(r"[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/](?!\$|<|%)[\w.\-]+")),
    ("MED", "Unix 家目录用户名", "/home/",
     re.compile(r"/home/(?!user\b|\$|~)[a-z0-9._-]{3,}")),
    ("MED", "本机用户名残留", "host",
     re.compile(r"(?i)\b(?:LAPTOP|DESKTOP)-[A-Z0-9]{6,}\b")),
    ("MED", "飞书/开放平台 ID", "id",
     re.compile(r"\b(?:ou_|on_|oc_|cli_)[0-9a-f]{12,}\b")),
    ("INFO", "虚拟环境目录", ".venv", re.compile(r"(^|[/\\])\.venv([/\\]|$)"), "path"),
    ("INFO", "运行产物目录", "runs", re.compile(r"(^|[/\\])(data[/\\](runs|logs|cookies)|node_modules)([/\\]|$)"), "path"),
    ("INFO", "二维码截图", "qr", re.compile(r"(?i)qr?code.*\.(png|jpg|jpeg)$"), "path"),
]

# 白名单：示例/占位值不算泄露
ALLOW_PATTERNS = [
    re.compile(r"(?i)(your[-_]|example|placeholder|replace[-_]?me|xxxx|<[^>]+>|\.\.\.|REDACTED|sk-\*|ark-x)"),
    re.compile(r"(?i)(localhost|127\.0\.0\.1|0\.0\.0\.0|test@|user@example)"),
]

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "runs", "logs", "cookies", "dist", "build"}
TEXT_EXT = {".py", ".ps1", ".bat", ".cmd", ".md", ".yaml", ".yml", ".json", ".txt", ".cfg", ".ini",
            ".toml", ".env", ".example", ".html", ".js", ".ts", ".sh", ".pem", ".key", ".pfx",
            ".csv", ".log"}
BINARY_HINT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".mov", ".zip", ".7z", ".gz",
               ".db", ".sqlite", ".sqlite3", ".pyc", ".exe", ".dll", ".so", ".woff", ".woff2")


def mask(text: str) -> str:
    """命中值打码：保留头 4 尾 2，中间星号。宁可看不清也别看清。"""
    t = text.strip().replace("\n", " ")
    if len(t) <= 8:
        return t[:2] + "*" * max(1, len(t) - 2)
    return f"{t[:4]}{'*' * min(12, len(t) - 6)}{t[-2:]}"


def is_allowed(line: str) -> bool:
    return any(p.search(line) for p in ALLOW_PATTERNS)


def dynamic_rules() -> list[tuple[str, str, str, re.Pattern]]:
    """把"当前这台机器的用户名"变成规则，而不是写死在源码里。

    写死自己的用户名，等于让扫描器本身带着个人隐私到处分发。
    """
    import getpass
    import os
    names = set()
    for n in (getpass.getuser(), os.path.basename(os.path.expanduser("~")), os.environ.get("USERNAME", "")):
        n = (n or "").strip()
        if len(n) >= 3 and n.lower() not in {"user", "admin", "root", "users", "default", "public"}:
            names.add(re.escape(n))
    if not names:
        return []
    return [("MED", "本机用户名/账号名残留", "user", re.compile(r"\b(?:" + "|".join(sorted(names)) + r")\b"))]


def scan(root: Path, allow_words: list[str]) -> list[dict]:
    findings: list[dict] = []
    rules = RULES + dynamic_rules()
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        words = [w for w in allow_words if w and w.strip()]
        if any(w.lower() in rel.lower() for w in words):
            continue

        # 路径类规则先跑：cookie/db/日志文件即使不打开内容，光在包里就是泄露
        for level, label, tag, pat, *mode in rules:
            if mode and mode[0] == "path" and pat.search(rel):
                findings.append({"level": level, "label": label, "file": rel,
                                 "line": "-", "sample": rel})
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() in BINARY_HINT:
            findings.append({"level": "INFO", "label": "二进制文件（内容未检）",
                             "file": rel, "line": "-", "sample": f"{path.name} {path.stat().st_size}B"})
            continue
        if path.suffix.lower() not in TEXT_EXT and path.suffix != "" and path.name != ".env":
            continue
        if path.stat().st_size > 4_000_000:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            if len(line) > 2000 or is_allowed(line):
                continue
            for level, label, tag, pat, *mode in rules:
                if mode and mode[0] == "path":
                    continue
                m = pat.search(line)
                if m:
                    findings.append({"level": level, "label": label, "file": rel,
                                     "line": lineno, "sample": mask(m.group(0))})
    return findings


# ---------------------------------------------------------------- 自测
# 没有自测的扫描器等于假安心：正则写错时它只会安静地返回"干净"。
# 这里在临时目录里埋一批已知样本，逐条断言被抓到，并确认占位值不误报。
#
# 样本值一律**分段拼装**：直接写字面假密钥，扫描器会扫到自己
# （它分不清测试样本和真凭据，这种情况下宁可它误报），
# 本文件也会让分享包被判定为高危。
def _whoami() -> str:
    import getpass
    import os
    for n in (getpass.getuser(), os.path.basename(os.path.expanduser("~")), os.environ.get("USERNAME", "")):
        n = (n or "").strip()
        if len(n) >= 3 and n.lower() not in {"user", "admin", "root", "users", "default", "public"}:
            return n
    return ""


def _seed_files() -> tuple[dict, dict]:
    me = _whoami() or "someone"
    bad = {
        "config/.env": _j("ARK_API_KEY=ark-", "61b802e1-4a18-4654-bbce-8f8f0fb51bca-930b2",
                          "\nOPENAI_API_KEY=", "sk-", "abcdefghijklmnopqrstuvwxyz123456\n"),
        "app/x.yaml": _j('user: "C:\\Users\\', me, '\\proj\\a.yaml"\n',
                         'mail: "zhang', "@", 'wired-mail.com"\n',
                         'phone: ', "138", "12345678\n",
                         'pass', 'word: "hunter2secret"\n',
                         'res: ', "apikey-", "20261123092755-mzvzn\n",
                         'fid: ', "ou_", "0123456789ab\n"),
        "tools/cookies/xiaohongshu_main.json": _j('{"', COOKIE_KEYS[0], '": "abc", "', COOKIE_KEYS[1], '": "def"}'),
        "app/publisher.py": _j('headers = {"Cookie": "', COOKIE_KEYS[0], '=abc123def456; ',
                               COOKIE_KEYS[1], '=xyz789"}\n'),
        "data/mediaforge.db": "binary-ish",
        "notes.md": _j("Bearer ", "abcdefghijklmnopqrstuvwxyz1234567890\n"),
        "tokens.txt": _j("eyJ", "hbGciOiJIUzI1NiJ9", ".", "eyJzdWIiOiIxMjM0NTY3ODkw", ".",
                         "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c\n"),
        "id.pem": _j("-----BEGIN RSA ", "PRIVATE", " KEY-----\nMIIBOgIBAAJBAKj\n"),
    }
    ok = {
        "config/.env.example": _j("ARK_API_KEY=ark-", "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx\n",
                                 "OPENAI_API_KEY=\n"),
        "docs/README.md": "把路径换成你自己的：C:\\Users\\<你的用户名>\\mediaforge\n邮箱示例 user@example.com\n",
    }
    return bad, ok


SEED_BAD, SEED_OK = _seed_files()

EXPECT_LABELS = {"火山方舟 API Key", "方舟资源 ID", "OpenAI/网关风格 key", "明文密码赋值",
                 "中国手机号", "邮箱", "Windows 用户目录", "平台 Cookie 会话字段",
                 "数据库文件", "Cookie 文件", "Bearer 令牌", "JWT", "私钥块",
                 "本机用户名/账号名残留"}


def selftest() -> int:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for rel, content in {**SEED_BAD, **SEED_OK}.items():
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(content, encoding="utf-8")
        findings = scan(root, [])
        got = {f["label"] for f in findings}
        missing = EXPECT_LABELS - got
        bad_zone = {f["file"] for f in findings if f["level"] in ("HIGH", "MED")}
        false_positive = [p for p in SEED_OK if p in bad_zone]
    print(f"自测：埋入 {len(EXPECT_LABELS)} 类已知敏感样本 + {len(SEED_OK)} 个应当不误报的占位文件")
    if missing:
        print("  ✗ 漏检：" + "、".join(sorted(missing)))
    if false_positive:
        print("  ✗ 误报：" + "、".join(false_positive))
    if not missing and not false_positive:
        print("  ✓ 全部命中，占位值未误报 —— 扫描器可用")
        return 0
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="打包前脱敏自检")
    ap.add_argument("targets", nargs="*")
    ap.add_argument("--strict", action="store_true", help="中危也算失败")
    ap.add_argument("--allow", action="append", default=[], help="路径关键词白名单，可重复")
    ap.add_argument("--selftest", action="store_true", help="只跑内置样本，验证扫描器本身")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if not args.targets:
        ap.print_help()
        return 2

    total_high = total_med = 0
    for t in args.targets:
        root = Path(t)
        if not root.exists():
            print(f"!! 路径不存在：{root}")
            continue
        findings = scan(root, args.allow)
        high = [f for f in findings if f["level"] == "HIGH"]
        med = [f for f in findings if f["level"] == "MED"]
        info = [f for f in findings if f["level"] == "INFO"]
        total_high += len(high)
        total_med += len(med)
        print(f"\n=== {root} ===")
        print(f"高危 {len(high)} ｜ 中危 {len(med)} ｜ 提示 {len(info)}")
        for f in (high + med)[:80]:
            print(f"  [{f['level']}] {f['label']:<22} {f['file']}:{f['line']}  {f['sample']}")
        if len(high) + len(med) > 80:
            print(f"  ...还有 {len(high) + len(med) - 80} 条")
        for f in info[:12]:
            print(f"  [INFO] {f['label']:<20} {f['file']}")

    print(f"\n汇总：高危 {total_high}，中危 {total_med}")
    if total_high:
        print("判定：不能打包。先删掉/替换高危项再重跑。")
        return 1
    if total_med:
        print("判定：有个人路径/联系方式残留，建议清完再发。")
        return 1 if args.strict else 2
    print("判定：干净，可以分享。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
