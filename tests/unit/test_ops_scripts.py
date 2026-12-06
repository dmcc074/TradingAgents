"""Ops scripts under deploy/ubuntu/ (stdlib only, run by systemd with the system python).

- ta_retention deletes data, so it must be opt-in, refuse short periods, and touch only sealed event files.
- ta_backup must produce a consistent, integrity-checked copy of a WAL journal and prune only its own copies.
- ta_alert must be a silent no-op without a webhook and must never send to a non-https URL.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "ubuntu"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, DEPLOY / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _touch(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")
    return p


# ---------------------------------------------------------------- retention
def _event_tree(root: Path) -> dict[str, Path]:
    old, new = root / "hyperliquid" / "BTC" / "2026-09-01", root / "hyperliquid" / "BTC" / "2026-12-01"
    return {
        "old_gz": _touch(old / "00-1.jsonl.gz"),
        "old_sha": _touch(old / "00-1.jsonl.gz.sha256"),
        "old_open": _touch(old / "01-2.jsonl"),               # unsealed: never deleted
        "old_other": _touch(old / "notes.txt"),
        "new_gz": _touch(new / "00-3.jsonl.gz"),
        "odd_dir": _touch(root / "hyperliquid" / "BTC" / "not-a-date" / "00-4.jsonl.gz"),
    }


def test_retention_deletes_only_old_sealed_files(tmp_path: Path) -> None:
    ret = _load("ta_retention")
    f = _event_tree(tmp_path)
    doomed = ret.prune(tmp_path, days=30, today=date(2026, 12, 6))
    assert sorted(doomed) == sorted([f["old_gz"], f["old_sha"]])
    assert not f["old_gz"].exists() and not f["old_sha"].exists()
    for k in ("old_open", "old_other", "new_gz", "odd_dir"):
        assert f[k].exists(), k


def test_retention_dry_run_and_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ret = _load("ta_retention")
    f = _event_tree(tmp_path)
    assert ret.prune(tmp_path, days=30, today=date(2026, 12, 6), dry_run=True)
    assert f["old_gz"].exists()
    with pytest.raises(ValueError):
        ret.prune(tmp_path, days=ret.MIN_DAYS - 1, today=date(2026, 12, 6))
    monkeypatch.delenv("TA_EVENT_RETENTION_DAYS", raising=False)
    assert ret.main(["--events", str(tmp_path)]) == 0           # unset → nothing deleted
    assert f["old_gz"].exists()
    assert ret.main(["--events", str(tmp_path), "--days", "7"]) == 2
    assert f["old_gz"].exists()


# ---------------------------------------------------------------- backup
def _wal_journal(path: Path, rows: int) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS t (i INTEGER)")
    db.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    db.commit()
    return db


def test_backup_copies_a_live_wal_journal(tmp_path: Path) -> None:
    bk = _load("ta_backup")
    live = _wal_journal(tmp_path / "journal.sqlite3", 50)       # left open: a writer is still attached
    try:
        out = bk.backup(tmp_path / "journal.sqlite3", tmp_path / "backups", day="2026-12-06")
    finally:
        live.close()
    assert out.name == "journal-2026-12-06.sqlite3"
    copy = sqlite3.connect(out)
    try:
        assert copy.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 50
    finally:
        copy.close()
    assert not list((tmp_path / "backups").glob("*.tmp"))


def test_backup_prunes_only_its_own_copies(tmp_path: Path) -> None:
    bk = _load("ta_backup")
    d = tmp_path / "b"
    for day in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"):
        _touch(d / f"journal-{day}.sqlite3")
    other = _touch(d / "keep-me.sqlite3")
    removed = bk.prune(d, keep=2)
    assert sorted(p.name for p in removed) == ["journal-2026-12-01.sqlite3", "journal-2026-12-02.sqlite3"]
    assert other.exists() and len(list(d.glob("journal-*.sqlite3"))) == 2
    with pytest.raises(ValueError):
        bk.prune(d, keep=0)


def test_backup_missing_journal_fails_loudly(tmp_path: Path) -> None:
    bk = _load("ta_backup")
    assert bk.main(["--journal", str(tmp_path / "absent.sqlite3"), "--dest", str(tmp_path / "b")]) == 1


# ---------------------------------------------------------------- alert
def test_alert_noop_without_url_and_https_only(monkeypatch: pytest.MonkeyPatch) -> None:
    al = _load("ta_alert")
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(al, "post", lambda url, msg, fmt: sent.append((url, fmt)) or 200)
    monkeypatch.setattr(al, "_run", lambda cmd: "log line")
    assert al.main(["ta-trader.service"], env={}) == 0
    assert al.main(["ta-trader.service"], env={"ALERT_WEBHOOK_URL": "http://insecure.example/x"}) == 2
    assert sent == []
    assert al.main(["ta-trader.service"], env={"ALERT_WEBHOOK_URL": "https://ntfy.example/topic",
                                               "ALERT_FORMAT": "json"}) == 0
    assert sent == [("https://ntfy.example/topic", "json")]


def test_alert_message_is_bounded() -> None:
    al = _load("ta_alert")
    msg = al.build_message("ta-trader.service", "Result=exit-code ExecMainStatus=1", "x" * 10_000, "host")
    assert msg.startswith("[TradingAgents] ta-trader.service failed on host (Result=exit-code ExecMainStatus=1)")
    assert len(msg) <= al.MAX_BODY


# ---------------------------------------------------------------- unit files
def test_units_wire_alerts_and_point_at_real_scripts() -> None:
    for unit in ("ta-trader.service", "ta-recorder.service", "ta-nightly.service", "ta-backup.service",
                 "ta-retention.service"):
        assert "OnFailure=ta-alert@%n.service" in (DEPLOY / unit).read_text(encoding="utf-8"), unit
    for unit in ("ta-alert@.service", "ta-backup.service", "ta-retention.service"):
        text = (DEPLOY / unit).read_text(encoding="utf-8")
        script = next(line.split()[1] for line in text.splitlines() if line.startswith("ExecStart="))
        assert (DEPLOY / Path(script).name).is_file(), script
        assert "EnvironmentFile=-/etc/tradingagents/ops.env" in text, unit
    # retention deletes data: it must not be part of the standard install/enable line
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    install = [line for line in readme.splitlines() if "systemctl enable --now" in line and "ta-recorder" in line]
    assert install and not any("ta-retention" in line for line in install)
