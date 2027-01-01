"""配置加载：主配置 / 策略库 / 选择器 / 环境变量。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    tmp.replace(path)


def load_env() -> None:
    """把 config/.env 里的键值读进 os.environ（已存在的不覆盖）。"""
    env = CONFIG_DIR / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


class Config:
    """点号取值：cfg.get("pacing.dry_run", True)"""

    def __init__(self) -> None:
        load_env()
        self.main = _read_yaml(CONFIG_DIR / "config.yaml")
        self.strategy = _read_yaml(CONFIG_DIR / "strategy.yaml")
        self.selectors = _read_yaml(CONFIG_DIR / "selectors.yaml")

    # ---- 主配置 ----
    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.main
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    # ---- 策略库 ----
    def save_strategy(self) -> None:
        _write_yaml(CONFIG_DIR / "strategy.yaml", self.strategy)

    def arms(self, kind: str) -> list[dict]:
        return list(self.strategy.get("arms", {}).get(kind, []))

    # ---- 路径 ----
    @property
    def data_dir(self) -> Path:
        p = ROOT / str(self.get("app.data_dir", "data"))
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mediaforge.db"

    def run_dir(self, run_id: str) -> Path:
        p = self.data_dir / "runs" / run_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def enabled_accounts(self, platform: str | None = None) -> list[dict]:
        rows = [a for a in self.get("accounts", []) if a.get("enabled")]
        if platform:
            rows = [a for a in rows if a.get("platform") == platform]
        return rows


_cfg: Config | None = None


def cfg() -> Config:
    global _cfg
    if _cfg is None:
        _cfg = Config()
    return _cfg
