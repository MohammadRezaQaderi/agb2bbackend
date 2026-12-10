import os
from pathlib import Path
import runpy
import shutil

import config


def test_repository_local_env_load_preserves_explicit_environment(monkeypatch, tmp_path):
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(
        "AG_DB_UID=file-user\nAG_DB_PWD=file-password\nAG_REDIS_QUEUE_NAME=file-queue\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("AG_DB_UID", raising=False)
    monkeypatch.setenv("AG_DB_PWD", "process-password")
    monkeypatch.delenv("AG_REDIS_QUEUE_NAME", raising=False)

    assert config.load_local_environment(tmp_path)
    assert os.environ["AG_DB_UID"] == "file-user"
    assert os.environ["AG_DB_PWD"] == "process-password"
    assert os.environ["AG_REDIS_QUEUE_NAME"] == "file-queue"


def test_import_loads_project_env_before_evaluating_settings(monkeypatch, tmp_path):
    shutil.copyfile(config.__file__, tmp_path / "config.py")
    (tmp_path / ".env").write_text(
        "AG_ENV=development\nAG_DB_UID=file-user\nAG_DB_PWD=file-password\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AG_ENV", "development")
    monkeypatch.setenv("AG_DB_UID", "process-user")
    monkeypatch.delenv("AG_DB_PWD", raising=False)

    loaded = runpy.run_path(str(tmp_path / "config.py"))
    assert loaded["DB_UID"] == "process-user"
    assert loaded["DB_PWD"] == "file-password"


def test_local_env_path_is_repository_relative():
    assert config.PROJECT_DIR == Path(config.__file__).resolve().parent
    assert (config.PROJECT_DIR / ".env").parent == config.PROJECT_DIR
