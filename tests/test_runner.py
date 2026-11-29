from __future__ import annotations

import io
import sys

from devc_remote.runtime.runner import SubprocessRunner, VerboseRunner


def test_subprocess_runner_captures_output():
    result = SubprocessRunner().run(
        [sys.executable, "-c", "import sys; print('hi'); sys.stderr.write('err')"]
    )
    assert result.ok
    assert result.stdout == b"hi\n"
    assert result.stderr == b"err"


def test_subprocess_runner_injects_env():
    result = SubprocessRunner().run(
        [sys.executable, "-c", "import os; print(os.environ.get('DEVC_TEST_ENV'))"],
        env={"DEVC_TEST_ENV": "injected"},
    )
    assert result.ok
    assert result.stdout == b"injected\n"


def test_subprocess_runner_missing_binary():
    result = SubprocessRunner().run(["definitely-not-a-real-binary-xyz"])
    assert result.returncode == 127
    assert not result.ok


def test_subprocess_runner_streams_stderr():
    out = io.BytesIO()
    result = SubprocessRunner().run_stream(
        [sys.executable, "-c", "import sys; print('out'); sys.stderr.write('err\\n')"],
        stderr=out,
    )
    assert result.ok
    assert result.stdout == b"out\n"
    assert b"err" in result.stderr
    assert b"err" in out.getvalue()


def test_verbose_runner_logs_text_without_error():
    log = io.StringIO()
    runner = VerboseRunner(SubprocessRunner(), stream=log)
    result = runner.run([sys.executable, "-c", "print('ok')"])
    assert result.ok
    assert log.getvalue().startswith("+ ")
    assert "python" in log.getvalue()
