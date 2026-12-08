"""Ops scripts under deploy/ubuntu/ (stdlib only, run by systemd with the system python).

- ta_retention deletes data, so it must be opt-in, refuse short periods, and touch only sealed event files.
- ta_backup must produce a consistent, integrity-checked copy of a WAL journal and prune only its own copies.
- ta_alert must be a silent no-op without a webhook and must never send to a non-https URL.
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "ubuntu"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, DEPLOY / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod                     # dataclasses resolve annotations through sys.modules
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


# ---------------------------------------------------------------- specs/18 C (T3): failure alerts to the local ntfy
TOKEN = "tk_alert_secret_do_not_print"
HOOK = "https://hooks.example/secret-path-token"


def _alert_with_fakes(monkeypatch: pytest.MonkeyPatch, *, ntfy_fails: bool = False):
    al = _load("ta_alert")
    calls: list[tuple] = []

    def fake_post(url, msg, fmt):
        calls.append(("webhook", url, fmt))
        return 200

    def fake_ntfy(base, topic, token, title, msg):
        calls.append(("ntfy", base, topic, token, title))
        if ntfy_fails:
            raise OSError("connection refused")
        return 200

    monkeypatch.setattr(al, "post", fake_post)
    monkeypatch.setattr(al, "post_ntfy", fake_ntfy)
    monkeypatch.setattr(al, "_run", lambda cmd: "log line")
    return al, calls


def test_alert_token_sends_to_local_ntfy_ops_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    al, calls = _alert_with_fakes(monkeypatch)
    assert al.main(["ta-trader.service"], env={"TA_ALERT_TOKEN": TOKEN}) == 0
    assert calls == [("ntfy", "http://127.0.0.1:8090", "ta-ops", TOKEN, "ta-trader.service FAILED")]


def test_alert_ntfy_request_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    al = _load("ta_alert")
    seen: list = []

    class FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class FakeOpener:
        def open(self, req, timeout=None):
            seen.append((req, timeout))
            return FakeResp()

    monkeypatch.setattr(al, "_OPENER", FakeOpener())
    assert al.post_ntfy("http://127.0.0.1:8090", "ta-ops", TOKEN, "ta-trader.service FAILED", "body") == 200
    req, timeout = seen[0]
    assert req.full_url == "http://127.0.0.1:8090/ta-ops" and req.get_method() == "POST" and req.data == b"body"
    assert req.get_header("Authorization") == f"Bearer {TOKEN}"
    assert req.get_header("Priority") == "high" and req.get_header("Title") == "ta-trader.service FAILED"
    assert req.get_header("Tags") == "rotating_light" and timeout == al.TIMEOUT_S
    # the opener never follows redirects (they would carry the token elsewhere) and ignores proxies
    handlers = {type(h).__name__ for h in al._OPENER_HANDLERS}
    assert {"ProxyHandler", "_NoRedirect"} <= handlers


@pytest.mark.parametrize("base", ["http://evil.example", "http://10.0.0.5:8090", "ftp://127.0.0.1", "nonsense",
                                  # M4 (Phase 5): userinfo, query, fragment or a path would misdeliver silently
                                  "http://evil.com@localhost:8090", "http://user:pw@127.0.0.1:8090",
                                  "http://127.0.0.1:8090?x=1", "http://127.0.0.1:8090#f",
                                  "http://127.0.0.1:8090/ta-cmd", "https://box.ts.net/sub/path"])
def test_alert_ntfy_url_must_be_loopback_http_or_https(monkeypatch: pytest.MonkeyPatch, base: str) -> None:
    al, calls = _alert_with_fakes(monkeypatch)
    assert al.main(["ta-trader.service"], env={"TA_ALERT_TOKEN": TOKEN, "TA_NTFY_URL": base}) == 2
    assert calls == []


def test_alert_ntfy_https_and_localhost_are_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    al, calls = _alert_with_fakes(monkeypatch)
    for base in ("https://box.tail1234.ts.net", "http://localhost:8090/", "http://127.0.0.1:8090"):
        assert al.main(["ta-trader.service"], env={"TA_ALERT_TOKEN": TOKEN, "TA_NTFY_URL": base}) == 0
    assert [c[1] for c in calls] == ["https://box.tail1234.ts.net", "http://localhost:8090", "http://127.0.0.1:8090"]


def test_alert_ntfy_body_fits_ntfy_message_limit_in_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """M5 (Phase 5): MAX_BODY counts characters; multibyte logs (the trader logs '±') must still fit ntfy's
    4096-byte message limit, cut on a character boundary."""
    al = _load("ta_alert")
    seen: list = []

    class FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class FakeOpener:
        def open(self, req, timeout=None):
            seen.append(req)
            return FakeResp()

    monkeypatch.setattr(al, "_OPENER", FakeOpener())
    al.post_ntfy("http://127.0.0.1:8090", "ta-ops", TOKEN, "t", "±" * al.MAX_BODY)
    assert len(seen[0].data) <= al.NTFY_MAX_BYTES < 4096
    seen[0].data.decode("utf-8")                              # no split character


@pytest.mark.parametrize("topic", ["ta ops", "../ta-cmd", "ta-ops/x", "", "x" * 65])
def test_alert_bad_topic_is_refused(monkeypatch: pytest.MonkeyPatch, topic: str) -> None:
    al, calls = _alert_with_fakes(monkeypatch)
    assert al.main(["ta-trader.service"], env={"TA_ALERT_TOKEN": TOKEN, "TA_ALERT_TOPIC": topic}) == 2
    assert calls == []


def test_alert_both_channels_are_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    al, calls = _alert_with_fakes(monkeypatch)
    assert al.main(["ta-trader.service"], env={"TA_ALERT_TOKEN": TOKEN, "ALERT_WEBHOOK_URL": HOOK}) == 0
    assert [c[0] for c in calls] == ["webhook", "ntfy"]


def test_alert_ntfy_failure_is_exit_1_and_webhook_still_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    al, calls = _alert_with_fakes(monkeypatch, ntfy_fails=True)
    assert al.main(["ta-trader.service"], env={"TA_ALERT_TOKEN": TOKEN, "ALERT_WEBHOOK_URL": HOOK}) == 1
    assert [c[0] for c in calls] == ["webhook", "ntfy"]


def test_alert_invalid_webhook_still_sends_ntfy(monkeypatch: pytest.MonkeyPatch) -> None:
    al, calls = _alert_with_fakes(monkeypatch)
    assert al.main(["ta-trader.service"], env={"TA_ALERT_TOKEN": TOKEN,
                                               "ALERT_WEBHOOK_URL": "http://insecure.example/x"}) == 2
    assert [c[0] for c in calls] == ["ntfy"]


def test_alert_never_prints_token_or_webhook_url(monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    for fails in (False, True):
        al, _ = _alert_with_fakes(monkeypatch, ntfy_fails=fails)
        al.main(["ta-trader.service"], env={"TA_ALERT_TOKEN": TOKEN, "ALERT_WEBHOOK_URL": HOOK})
        out = capsys.readouterr()
        assert TOKEN not in out.out + out.err and HOOK not in out.out + out.err
        assert "ta-ops" in out.out + out.err


def test_ops_env_example_has_alert_ntfy_keys() -> None:
    e = _env_example()
    assert e["TA_ALERT_TOKEN"] == "" and e["TA_ALERT_TOPIC"] == "ta-ops"
    assert "TA_ALERT_TOKEN" in (DEPLOY / "ta-alert@.service").read_text(encoding="utf-8")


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


# ---------------------------------------------------------------- W5: phone kill + daily digest (specs/16 T5)
def _unit(name: str) -> dict[str, list[str]]:
    """key → values for every `Key=Value` line of a unit file (comments ignored)."""
    out: dict[str, list[str]] = {}
    for line in (DEPLOY / name).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith(("#", ";", "[")) and "=" in line:
            k, v = line.split("=", 1)
            out.setdefault(k.strip(), []).append(v.strip())
    return out


KILL_PATH = "/var/lib/tradingagents/KILL_SWITCH"


def test_killbot_unit_sandbox() -> None:
    u = _unit("ta-killbot.service")
    assert u["ExecStart"] == ["/usr/bin/python3 /opt/tradingagents/deploy/ubuntu/ta_killbot.py"]
    assert u["User"] == ["ta"] and u["Restart"] == ["on-failure"] and u["RestartSec"] == ["30"]
    # systemd skips OnFailure= while it auto-restarts a unit: 2/3/4 must stop it so the alert fires
    assert u["RestartPreventExitStatus"] == ["2 3 4"]
    assert u["OnFailure"] == ["ta-alert@%n.service"]
    assert u["EnvironmentFile"] == ["-/etc/tradingagents/ops.env"]           # never trader.env (Jev API key)
    for key, value in (("ProtectSystem", "strict"), ("ProtectHome", "true"), ("PrivateTmp", "true"),
                       ("NoNewPrivileges", "true"), ("ReadWritePaths", "/var/lib/tradingagents"),
                       ("InaccessiblePaths", "-/var/lib/tradingagents/data"),
                       ("RestrictAddressFamilies", "AF_INET AF_INET6"), ("IPAddressAllow", "localhost"),
                       ("IPAddressDeny", "any")):
        assert u.get(key) == [value], key
    assert "ntfy.service" in " ".join(u["After"])
    assert (DEPLOY / "ta_killbot.py").is_file()


def test_digest_unit_and_timer() -> None:
    u = _unit("ta-digest.service")
    assert u["Type"] == ["oneshot"] and u["User"] == ["ta"]
    assert u["ExecStart"] == ["/opt/tradingagents/.venv/bin/python -m src.ops.digest"]
    assert f"KILL_SWITCH_PATH={KILL_PATH}" in u["Environment"]
    assert "TA_DATA_DIR=/var/lib/tradingagents/data" in u["Environment"]
    assert u["EnvironmentFile"] == ["-/etc/tradingagents/ops.env"]
    assert u["ReadOnlyPaths"] == ["/var/lib/tradingagents"]
    # only its once-a-day marker; "-" so a missing dir (W5 not set up) cannot fail the unit before the opt-in check
    assert u["ReadWritePaths"] == ["-/var/lib/tradingagents/ops"]
    assert u["ProtectSystem"] == ["strict"] and u["IPAddressAllow"] == ["localhost"] and u["IPAddressDeny"] == ["any"]
    assert u["OnFailure"] == ["ta-alert@%n.service"]
    t = _unit("ta-digest.timer")
    assert t["OnCalendar"] == ["*-*-* 07:00:00 UTC"] and t["Persistent"] == ["true"]
    assert _unit("ta-nightly.service")["OnSuccess"] == ["ta-digest.service"]


def test_no_new_unit_can_write_config() -> None:
    for name in ("ta-killbot.service", "ta-digest.service"):
        rw = " ".join(_unit(name).get("ReadWritePaths", []))
        assert "/opt/tradingagents" not in rw and "/etc" not in rw, name


def _ntfy_config() -> dict[str, str]:
    out = {}
    for line in (DEPLOY / "ntfy-server.yml").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def test_ntfy_config_is_private() -> None:
    c = _ntfy_config()
    assert c["listen-http"] == "127.0.0.1:8090"                              # loopback only (I10)
    assert c["auth-default-access"] == "deny-all"
    assert c["behind-proxy"] == "true"
    assert c["cache-file"] and c["auth-file"]
    assert c["base-url"].startswith("https://") and c["base-url"].endswith(".ts.net")
    assert "listen-https" not in c and "upstream-base-url" not in c and "firebase-key-file" not in c


def _env_example() -> dict[str, str]:
    out = {}
    for line in (DEPLOY / "ops.env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def test_ops_env_example_has_w5_keys_and_no_secrets() -> None:
    e = _env_example()
    assert e["TA_NTFY_URL"] == "http://127.0.0.1:8090"
    assert e["TA_KILLBOT_TOKEN"] == "" and e["TA_DIGEST_TOKEN"] == ""            # never a real token
    assert e["TA_OPS_STATE_DIR"] == "/var/lib/tradingagents/ops" and e["TA_KILL_MAX_AGE_S"] == "600"


def test_kill_switch_path_is_consistent() -> None:
    kb = _load("ta_killbot")
    paths = {
        "ops.env.example": _env_example()["TA_KILL_SWITCH_PATH"],
        "ta_killbot default": kb.DEFAULT_KILL_PATH,
        "ta-digest.service": next(v.split("=", 1)[1] for v in _unit("ta-digest.service")["Environment"]
                                  if v.startswith("KILL_SWITCH_PATH=")),
        "dashboard.service": next(line.split("KILL_SWITCH_PATH=", 1)[1].strip() for line in
                                  (DEPLOY.parent / "dashboard.service").read_text(encoding="utf-8").splitlines()
                                  if "KILL_SWITCH_PATH=" in line),
        "ta-trader.service comment": next(line.split("KILL_SWITCH_PATH=", 1)[1].split()[0] for line in
                                          (DEPLOY / "ta-trader.service").read_text(encoding="utf-8").splitlines()
                                          if "KILL_SWITCH_PATH=" in line),
    }
    assert set(paths.values()) == {KILL_PATH}, paths


def test_readme_documents_w5_and_never_enables_funnel() -> None:
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "## Phone kill + daily digest" in readme
    assert "tailscale serve --bg http://127.0.0.1:8090" in readme
    runbook = (DEPLOY / "PHONE_SETUP.md").read_text(encoding="utf-8")
    for line in (readme + "\n" + runbook).splitlines():
        if "tailscale funnel" in line.lower():
            assert "never" in line.lower(), line
    assert "PHONE_SETUP.md" in readme
    assert "55BA 774A 6F5E E674 31E4 B6B7 CFDB 962D 4F1E C4AF" in runbook
    assert "55BA 774A 6F5E E674 31E4 B6B7 CFDB 962D 4F1E C4AF" in readme          # ntfy apt key fingerprint
    for perm in ("ntfy access phone ta-cmd rw", "ntfy access phone ta-ops ro",
                 "ntfy access ta-killbot ta-cmd ro", "ntfy access ta-killbot ta-ops wo",
                 "ntfy access ta-digest ta-ops wo"):
        assert perm in readme, perm
    install = [line for line in readme.splitlines() if "systemctl enable --now" in line and "ta-killbot" in line]
    assert install and all("ta-digest.timer" in line for line in install)


# ---------------------------------------------------------------- W8: trade alerts (specs/15 T5)
def test_tradebot_unit_sandbox() -> None:
    u = _unit("ta-tradebot.service")
    assert u["Type"] == ["simple"] and u["User"] == ["ta"]
    assert u["ExecStart"] == ["/opt/tradingagents/.venv/bin/python -m src.ops.tradebot"]
    assert u["Restart"] == ["on-failure"] and u["RestartSec"] == ["30"]
    # exit 2 = bad config / token rejected / cursor unsavable: stop so OnFailure= fires (systemd skips it while
    # auto-restarting)
    assert u["RestartPreventExitStatus"] == ["2"]
    assert u["OnFailure"] == ["ta-alert@%n.service"]
    assert u["EnvironmentFile"] == ["-/etc/tradingagents/ops.env"]           # never trader.env (Jev API key)
    env = u["Environment"]
    assert "TA_DATA_DIR=/var/lib/tradingagents/data" in env and f"KILL_SWITCH_PATH={KILL_PATH}" in env
    assert "PYTHONUNBUFFERED=1" in env                                        # log lines reach journald at once
    for key, value in (("ProtectSystem", "strict"), ("ProtectHome", "true"), ("PrivateTmp", "true"),
                       ("NoNewPrivileges", "true"), ("ReadOnlyPaths", "/var/lib/tradingagents"),
                       ("ReadWritePaths", "-/var/lib/tradingagents/ops"),
                       ("RestrictAddressFamilies", "AF_INET AF_INET6 AF_UNIX"), ("IPAddressAllow", "localhost"),
                       ("IPAddressDeny", "any")):
        assert u.get(key) == [value], key
    assert u.get("MemoryMax") and u.get("Nice") == ["10"]
    # review I1: a crash loop must end in a failed unit (OnFailure= fires), not restart silently for ever
    assert u["StartLimitIntervalSec"] == ["1800"] and u["StartLimitBurst"] == ["3"]
    # T1: never tied to the trader or ntfy: the notifier failing must not touch trading
    assert "Requires" not in u and "BindsTo" not in u and "PartOf" not in u
    assert "ta-trader.service" not in " ".join(u.get("Wants", []) + u.get("After", []))
    assert "ntfy.service" in " ".join(u["After"])


def test_no_unit_can_write_config_incl_tradebot() -> None:
    for name in ("ta-killbot.service", "ta-digest.service", "ta-tradebot.service"):
        rw = " ".join(_unit(name).get("ReadWritePaths", []))
        assert "/opt/tradingagents" not in rw and "/etc" not in rw, name


def test_ops_env_example_has_w8_keys_matching_the_code_defaults(tmp_path: Path) -> None:
    from src.ops import tradebot

    e = _env_example()
    assert e["TA_TRADES_TOKEN"] == ""                                          # never a real token
    cfg = tradebot.Config.from_env({**e, "TA_TRADES_TOKEN": "tk_x"}, tmp_path)
    assert cfg is not None
    assert (cfg.topic, cfg.poll_s, cfg.burst_max) == (tradebot.DEFAULT_TOPIC, 5.0, 10)
    assert e["TA_TRADES_TOPIC"] == "ta-trades" == tradebot.DEFAULT_TOPIC
    assert e["TA_OPS_STATE_DIR"] == tradebot.DEFAULT_STATE_DIR


def test_tradebot_unit_kill_path_is_consistent() -> None:
    v = next(x.split("=", 1)[1] for x in _unit("ta-tradebot.service")["Environment"]
             if x.startswith("KILL_SWITCH_PATH="))
    assert v == KILL_PATH


def test_readme_and_runbook_document_w8() -> None:
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    runbook = (DEPLOY / "PHONE_SETUP.md").read_text(encoding="utf-8")
    assert "### Trade alerts (W8)" in readme
    for line in ("sudo ntfy user add ta-trades", "ntfy access ta-trades ta-trades wo",
                 "ntfy access phone ta-trades ro", "ntfy token add --label=trades ta-trades",
                 "systemctl enable --now ta-tradebot"):
        assert line in readme, line
    assert "TA_TRADES_TOKEN" in readme
    # the phone only READS ta-trades; nothing on the server subscribes to it (output only)
    assert "ntfy access phone ta-trades rw" not in readme + runbook
    assert "ta-trades" in runbook and "### C4. Trade alerts" in runbook


# ---------------------------------------------------------------- specs/18 D (T4): docs
def test_readme_documents_the_alert_ntfy_channel() -> None:
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "TA_ALERT_TOKEN" in readme
    assert "ntfy access ta-alert ta-ops wo" in readme             # write-only on its topic, nothing else
    assert "ntfy token add --label=alert ta-alert" in readme
    # M6 (Phase 5): no password on the sudo command line (sudo logs it); never create ops.env world-readable
    recipe = readme[readme.index("Failure alerts to the phone"):readme.index("Journal backups")]
    assert "NTFY_PASSWORD" not in recipe and "test -f /etc/tradingagents/ops.env" in recipe


def test_relative_paths_are_marked_dev_only() -> None:
    root = DEPLOY.parents[1]
    example = (root / ".env.example").read_text(encoding="utf-8")
    assert "dev PC only" in example and "/var/lib/tradingagents" in example
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    step3 = next(line for line in readme.splitlines() if line.startswith("3. Create `/etc/tradingagents/trader.env`"))
    assert "absolute" in step3
    assert "read-only" in readme and "refuses to start" in readme
