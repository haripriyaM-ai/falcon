"""Tests for the Falcon CLI skeleton."""
from typing import Any

import pytest
from typer.testing import CliRunner

from falcon.cli.main import app

runner = CliRunner()


def test_falcon_help_runs() -> None:
    """Verifies that falcon --help runs and lists no commands that do not exist yet."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Falcon: A Predictive Framework" in result.stdout
    # Verify implemented commands are listed and unimplemented ones are not
    assert "check" in result.stdout
    assert "serve" in result.stdout
    assert "pip" in result.stdout
    assert "npm" in result.stdout
    assert "train" not in result.stdout


def test_falcon_serve_invokes_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-10.1: falcon serve binds to 127.0.0.1:8765 by default."""
    called: dict[str, Any] = {}

    def mock_run(api_app: Any, host: str, port: int) -> None:
        called["host"] = host
        called["port"] = port

    monkeypatch.setattr("uvicorn.run", mock_run)
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0
    assert called["host"] == "127.0.0.1"
    assert called["port"] == 8765


def test_pip_subcommand_check() -> None:
    """APP_FLOW F1 step 1: Only 'install' accepted for pip; others exit 2."""
    res_uninstall = runner.invoke(app, ["pip", "uninstall", "requests"])
    assert res_uninstall.exit_code == 2

    res_list = runner.invoke(app, ["pip", "list"])
    assert res_list.exit_code == 2


def test_npm_subcommand_check() -> None:
    """APP_FLOW F1 step 1: Only 'install', 'i', 'add' accepted for npm; others exit 2."""
    res_uninstall = runner.invoke(app, ["npm", "uninstall", "express"])
    assert res_uninstall.exit_code == 2

    res_test = runner.invoke(app, ["npm", "test"])
    assert res_test.exit_code == 2


def test_falcon_pip_install_invokes_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    """falcon pip install calls run_install_wrapper with PYPI ecosystem."""
    called: dict[str, Any] = {}

    def mock_wrapper(**kwargs: Any) -> int:
        called.update(kwargs)
        return 0

    monkeypatch.setattr("falcon.cli.install_wrapper.run_install_wrapper", mock_wrapper)
    result = runner.invoke(app, ["pip", "install", "requests", "--force"])
    assert result.exit_code == 0
    assert called["ecosystem"].value == "pypi"
    assert "requests" in called["raw_args"]
    assert called["force"] is True


def test_falcon_npm_install_aliases_invoke_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    """falcon npm install, i, and add call run_install_wrapper with NPM ecosystem."""
    called: list[dict[str, Any]] = []

    def mock_wrapper(**kwargs: Any) -> int:
        called.append(kwargs)
        return 0

    monkeypatch.setattr("falcon.cli.install_wrapper.run_install_wrapper", mock_wrapper)

    # 1. npm install
    res1 = runner.invoke(app, ["npm", "install", "express"])
    assert res1.exit_code == 0

    # 2. npm i
    res2 = runner.invoke(app, ["npm", "i", "lodash"])
    assert res2.exit_code == 0

    # 3. npm add
    res3 = runner.invoke(app, ["npm", "add", "chalk"])
    assert res3.exit_code == 0

    assert len(called) == 3
    assert all(c["ecosystem"].value == "npm" for c in called)
    assert called[0]["raw_args"] == ["express"]
    assert called[1]["raw_args"] == ["lodash"]
    assert called[2]["raw_args"] == ["chalk"]

