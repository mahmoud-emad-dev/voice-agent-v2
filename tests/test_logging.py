import json
import logging

import pytest
import structlog
from fastapi.testclient import TestClient

from vagent.config import Settings
from vagent.main import create_app


def test_app_and_library_logs_are_json_lines_of_one_shape(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(Settings(_env_file=None))
    with TestClient(app):
        structlog.stdlib.get_logger("vagent.test").info("from app", answer=42)
        logging.getLogger("some.library").warning("from library")
    run_id = app.state.run_id

    lines = {line["event"]: line for line in map(json.loads, capsys.readouterr().err.splitlines())}
    app_line, library_line = lines["from app"], lines["from library"]
    assert app_line["answer"] == 42
    assert library_line["logger"] == "some.library"
    assert library_line["level"] == "warning"
    for line in (app_line, library_line, lines["startup complete"]):
        assert line["run_id"] == run_id
        assert {"timestamp", "service", "environment"} <= line.keys()
