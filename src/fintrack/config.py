"""Project configuration (config.toml) and the locations of every data file."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

CONFIG_NAME = "config.toml"


@dataclass
class LLMConfig:
    enabled: bool = True
    host: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:3b"
    timeout_seconds: int = 600
    keep_alive: str = "5m"
    batch_size: int = 12
    num_ctx: int = 4096
    auto_start: bool = True


@dataclass
class ReportConfig:
    layout: str = "phone"  # phone | a4
    fy_start_month: int = 4
    latest_copy: bool = True


@dataclass
class InsightConfig:
    spike_ratio: float = 1.5
    spike_min_amount: float = 1000.0
    large_txn_count: int = 8


@dataclass
class Config:
    root: Path
    data_dir: Path
    inbox_dir: Path
    archive_dir: Path
    reports_dir: Path
    self_names: list[str] = field(default_factory=list)
    default_bank: str = "KOTAK"
    default_account: str = ""
    llm: LLMConfig = field(default_factory=LLMConfig)
    report: ReportConfig = field(default_factory=ReportConfig)
    insights: InsightConfig = field(default_factory=InsightConfig)

    # ---- data files (all plain CSV, safe to open in Excel - close before running fin)
    @property
    def transactions_csv(self) -> Path:
        return self.data_dir / "transactions.csv"

    @property
    def imports_csv(self) -> Path:
        return self.data_dir / "imports.csv"

    @property
    def categories_csv(self) -> Path:
        return self.data_dir / "categories.csv"

    @property
    def rules_csv(self) -> Path:
        return self.data_dir / "rules.csv"

    @property
    def merchants_csv(self) -> Path:
        return self.data_dir / "merchants.csv"

    @property
    def overrides_csv(self) -> Path:
        return self.data_dir / "overrides.csv"

    @property
    def budgets_csv(self) -> Path:
        return self.data_dir / "budgets.csv"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"


def find_root(explicit: str | os.PathLike | None = None) -> Path:
    """Project folder: --project, then FINTRACK_HOME, then nearest config.toml upward."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("FINTRACK_HOME")
    if env:
        return Path(env).expanduser().resolve()
    cwd = Path.cwd().resolve()
    for p in (cwd, *cwd.parents):
        if (p / CONFIG_NAME).is_file():
            return p
    return Path(__file__).resolve().parents[2]


def _section(raw: dict, name: str, cls):
    data = raw.get(name, {}) or {}
    known = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in known})


def load_config(root: Path) -> Config:
    raw: dict = {}
    cfg_path = root / CONFIG_NAME
    if cfg_path.is_file():
        # utf-8-sig: Notepad / PowerShell often save with a byte-order mark, which tomllib rejects
        text = cfg_path.read_bytes().decode("utf-8-sig")
        try:
            raw = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"{cfg_path.name} has a syntax error: {exc}") from exc
    paths = raw.get("paths", {}) or {}

    def resolve(key: str, default: str) -> Path:
        raw_value = str(paths.get(key, default))
        expanded = os.path.expandvars(raw_value)  # allows e.g. "%OneDrive%/Money Reports"
        if "%" in expanded or "$" in expanded:
            raise ValueError(f"config.toml [paths] {key} = {raw_value!r}: an environment variable in it is not set.")
        p = Path(expanded).expanduser()
        return p if p.is_absolute() else root / p

    owner = raw.get("owner", {}) or {}
    accounts = raw.get("accounts", {}) or {}
    return Config(
        root=root,
        data_dir=resolve("data_dir", "data"),
        inbox_dir=resolve("inbox_dir", "inbox"),
        archive_dir=resolve("archive_dir", "statements"),
        reports_dir=resolve("reports_dir", "reports"),
        self_names=[str(n) for n in owner.get("self_names", []) if str(n).strip()],
        default_bank=str(accounts.get("default_bank", "KOTAK")).upper(),
        default_account=str(accounts.get("default_account", "")).upper(),
        llm=_section(raw, "llm", LLMConfig),
        report=_section(raw, "report", ReportConfig),
        insights=_section(raw, "insights", InsightConfig),
    )
