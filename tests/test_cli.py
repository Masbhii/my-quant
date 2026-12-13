"""Doctor command: secret scan finds 64-hex PRIVATE/SECRET values and never prints them."""

import json
from pathlib import Path

import pytest

from sauh.cli import EXIT_OK, EXIT_RUNTIME, EXIT_USAGE, main, scan_secrets

# Built at runtime so no 64-hex literal ever exists in the repository.
FAKE_KEY = "ab" * 32


def _write_cfg(root: Path) -> Path:
    cfg = root / "sauh.toml"
    cfg.write_text('[run]\nmode = "paper"\n', encoding="utf-8")
    return cfg


@pytest.mark.parametrize(
    "line",
    [
        f"HL_PRIVATE_KEY={FAKE_KEY}",
        f"export API_SECRET='0x{FAKE_KEY}'",
        f'"secret_key": "{FAKE_KEY}"',
        f"private_key = 0x{FAKE_KEY.upper()}",
    ],
)
def test_scan_flags_secret_like_assignments(tmp_path: Path, line: str) -> None:
    (tmp_path / "leak.env").write_text(f"# comment\n{line}\n", encoding="utf-8")
    findings = scan_secrets(tmp_path)
    assert len(findings) == 1
    assert findings[0].path == "leak.env" and findings[0].line == 2


@pytest.mark.parametrize(
    "line",
    [
        f"ACCOUNT_ADDRESS={FAKE_KEY}",  # name lacks PRIVATE/SECRET
        "HL_PRIVATE_KEY=",  # empty, as in .env.example
        f"HL_PRIVATE_KEY={FAKE_KEY[:40]}",  # too short to be a key
        f"HL_PRIVATE_KEY={FAKE_KEY}ab",  # longer hex run is not a 32-byte key
    ],
)
def test_scan_ignores_non_secrets(tmp_path: Path, line: str) -> None:
    (tmp_path / "ok.env").write_text(line + "\n", encoding="utf-8")
    assert scan_secrets(tmp_path) == []


def test_scan_skips_git_and_venv(tmp_path: Path) -> None:
    for d in (".git", ".venv"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "x").write_text(f"PRIVATE={FAKE_KEY}\n", encoding="utf-8")
    assert scan_secrets(tmp_path) == []


def test_doctor_refuses_and_never_prints_value(tmp_path: Path, capsys) -> None:
    cfg = _write_cfg(tmp_path)
    (tmp_path / ".env").write_text(f"HL_PRIVATE_KEY={FAKE_KEY}\n", encoding="utf-8")
    rc = main(["doctor", "--root", str(tmp_path), "--config", str(cfg)])
    out = capsys.readouterr()
    assert rc == EXIT_RUNTIME
    assert FAKE_KEY not in out.out + out.err
    assert ".env:1" in out.out and "HL_PRIVATE_KEY" in out.out

    rc = main(["doctor", "--root", str(tmp_path), "--config", str(cfg), "--json"])
    out = capsys.readouterr()
    assert rc == EXIT_RUNTIME and FAKE_KEY not in out.out
    payload = json.loads(out.out)
    assert payload["ok"] is False
    assert [e["code"] for e in payload["errors"]] == ["SECRET_FOUND"]


def test_doctor_clean_tree_passes(tmp_path: Path, capsys) -> None:
    cfg = _write_cfg(tmp_path)
    rc = main(["doctor", "--root", str(tmp_path), "--config", str(cfg), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == EXIT_OK and payload["ok"] is True and payload["config"] == "ok"


def test_doctor_invalid_config_fails(tmp_path: Path, capsys) -> None:
    cfg = tmp_path / "bad.toml"
    cfg.write_text("[risk]\nrisk_pct = 5.0\n", encoding="utf-8")
    rc = main(["doctor", "--root", str(tmp_path), "--config", str(cfg), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == EXIT_RUNTIME
    assert payload["errors"][0]["code"] == "CONFIG_INVALID"


def test_usage_error_exit_code(capsys) -> None:
    assert main(["no-such-command"]) == EXIT_USAGE
