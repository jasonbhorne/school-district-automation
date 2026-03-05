#!/usr/bin/env python3
"""
Test suite for daily_coordinator.py
Run: python -m pytest tests/ -v
"""

import os
import sys
import signal
import socket
import pytest
from unittest.mock import patch, MagicMock, mock_open, call
from datetime import datetime

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from daily_coordinator import (
    Task, TaskResult, TaskStatus, Schedule,
    MarkdownLogger,
    topological_sort,
    execute_task,
    run_coordinator,
    build_task_registry,
    check_network, check_keychain, check_google_credentials,
    _watchdog_handler, DEFAULT_GLOBAL_TIMEOUT,
    check_playwright, check_ocr_tool, all_checks,
)


# =============================================================================
# TASK REGISTRY TESTS
# =============================================================================

class TestTaskRegistry:
    def test_all_tasks_registered(self):
        tasks = build_task_registry()
        expected = {
            "organize_downloads", "sis_download", "move_files",
            "enrollment_processing", "sheets_upload",
            "report_processing", "report_upload"
        }
        assert set(tasks.keys()) == expected

    def test_all_tasks_have_callable(self):
        tasks = build_task_registry()
        for name, task in tasks.items():
            assert task.callable_fn is not None or task.shell_command is not None, \
                f"Task '{name}' has no callable_fn or shell_command"

    def test_dependency_references_valid(self):
        tasks = build_task_registry()
        for name, task in tasks.items():
            for dep in task.dependencies:
                assert dep in tasks, \
                    f"Task '{name}' depends on '{dep}' which does not exist"

    def test_no_self_dependencies(self):
        tasks = build_task_registry()
        for name, task in tasks.items():
            assert name not in task.dependencies, \
                f"Task '{name}' depends on itself"

    def test_sis_download_retry_config(self):
        tasks = build_task_registry()
        ps = tasks["sis_download"]
        assert ps.max_retries == 3
        assert ps.retry_delay_base == 30

    def test_sheets_upload_retry_config(self):
        tasks = build_task_registry()
        su = tasks["sheets_upload"]
        assert su.max_retries == 2
        assert su.retry_delay_base == 10

    def test_daily_tasks_form_chain(self):
        tasks = build_task_registry()
        daily = {n: t for n, t in tasks.items() if t.schedule == Schedule.DAILY}
        assert "organize_downloads" in daily
        assert "sis_download" in daily
        assert "move_files" in daily
        assert "enrollment_processing" in daily
        assert "sheets_upload" in daily

    def test_report_tasks_are_on_demand(self):
        tasks = build_task_registry()
        assert tasks["report_processing"].schedule == Schedule.ON_DEMAND
        assert tasks["report_upload"].schedule == Schedule.ON_DEMAND


# =============================================================================
# TOPOLOGICAL SORT TESTS
# =============================================================================

class TestTopologicalSort:
    def _make_tasks(self, deps_map):
        tasks = {}
        for name, deps in deps_map.items():
            tasks[name] = Task(
                name=name, description=f"Test {name}",
                callable_fn=lambda: True, dependencies=deps
            )
        return tasks

    def test_linear_chain(self):
        tasks = self._make_tasks({"A": [], "B": ["A"], "C": ["B"]})
        order = topological_sort(tasks, ["C"])
        assert order == ["A", "B", "C"]

    def test_independent_tasks(self):
        tasks = self._make_tasks({"A": [], "B": [], "C": []})
        order = topological_sort(tasks, ["A", "B", "C"])
        assert set(order) == {"A", "B", "C"}
        assert len(order) == 3

    def test_diamond_dependency(self):
        tasks = self._make_tasks({
            "A": [], "B": ["A"], "C": ["A"], "D": ["B", "C"]
        })
        order = topological_sort(tasks, ["D"])
        assert order.index("A") < order.index("B")
        assert order.index("A") < order.index("C")
        assert order.index("B") < order.index("D")
        assert order.index("C") < order.index("D")

    def test_circular_dependency_raises(self):
        tasks = self._make_tasks({"A": ["B"], "B": ["A"]})
        with pytest.raises(ValueError, match="Circular"):
            topological_sort(tasks, ["A"])

    def test_selected_subset_pulls_in_dependencies(self):
        tasks = self._make_tasks({
            "A": [], "B": ["A"], "C": ["B"], "D": []
        })
        order = topological_sort(tasks, ["C"])
        assert "A" in order
        assert "B" in order
        assert "C" in order
        assert "D" not in order

    def test_daily_enrollment_chain_order(self):
        tasks = build_task_registry()
        daily = [n for n, t in tasks.items() if t.schedule == Schedule.DAILY]
        order = topological_sort(tasks, daily)
        assert order.index("organize_downloads") < order.index("sis_download")
        assert order.index("sis_download") < order.index("move_files")
        assert order.index("move_files") < order.index("enrollment_processing")
        assert order.index("enrollment_processing") < order.index("sheets_upload")

    def test_single_task_no_deps(self):
        tasks = self._make_tasks({"A": []})
        order = topological_sort(tasks, ["A"])
        assert order == ["A"]

    def test_three_node_cycle(self):
        tasks = self._make_tasks({"A": ["C"], "B": ["A"], "C": ["B"]})
        with pytest.raises(ValueError, match="Circular"):
            topological_sort(tasks, ["A"])


# =============================================================================
# TASK EXECUTION TESTS
# =============================================================================

class TestTaskExecution:
    def _mock_logger(self):
        logger = MagicMock(spec=MarkdownLogger)
        return logger

    def test_successful_task(self):
        task = Task(name="test", description="test", callable_fn=lambda: True)
        result = execute_task(task, self._mock_logger())
        assert result.status == TaskStatus.SUCCESS
        assert result.attempts == 1

    def test_failing_task_no_retry(self):
        def fail():
            raise RuntimeError("boom")

        task = Task(name="test", description="test",
                    callable_fn=fail, max_retries=1)
        result = execute_task(task, self._mock_logger())
        assert result.status == TaskStatus.FAILED
        assert result.attempts == 1
        assert "boom" in result.error

    @patch("daily_coordinator.time.sleep")
    def test_retry_then_succeed(self, mock_sleep):
        call_count = {"n": 0}
        def flaky():
            call_count["n"] += 1
            if call_count["n"] < 2:
                raise RuntimeError("flaky")
            return True

        task = Task(name="test", description="test",
                    callable_fn=flaky, max_retries=3, retry_delay_base=1)
        result = execute_task(task, self._mock_logger())
        assert result.status == TaskStatus.SUCCESS
        assert result.attempts == 2
        mock_sleep.assert_called_once_with(1)

    @patch("daily_coordinator.time.sleep")
    def test_exponential_backoff_timing(self, mock_sleep):
        def always_fail():
            raise RuntimeError("fail")

        task = Task(name="test", description="test",
                    callable_fn=always_fail, max_retries=4, retry_delay_base=30)
        result = execute_task(task, self._mock_logger())
        assert result.status == TaskStatus.FAILED
        assert result.attempts == 4
        calls = [c[0][0] for c in mock_sleep.call_args_list]
        assert calls == [30, 60, 120]

    def test_health_check_failure_skips_task(self):
        was_called = {"fn": False}
        def fn():
            was_called["fn"] = True
            return True

        task = Task(name="test", description="test",
                    callable_fn=fn,
                    health_check=lambda: (False, "no network"))
        result = execute_task(task, self._mock_logger())
        assert result.status == TaskStatus.SKIPPED
        assert not was_called["fn"]

    def test_health_check_pass_runs_task(self):
        task = Task(name="test", description="test",
                    callable_fn=lambda: True,
                    health_check=lambda: (True, "all good"))
        result = execute_task(task, self._mock_logger())
        assert result.status == TaskStatus.SUCCESS

    def test_task_returning_false_fails(self):
        task = Task(name="test", description="test", callable_fn=lambda: False)
        result = execute_task(task, self._mock_logger())
        assert result.status == TaskStatus.FAILED

    @patch("daily_coordinator.time.sleep")
    def test_three_failures_then_success(self, mock_sleep):
        call_count = {"n": 0}
        def flaky():
            call_count["n"] += 1
            if call_count["n"] < 4:
                raise RuntimeError("not yet")
            return True

        task = Task(name="test", description="test",
                    callable_fn=flaky, max_retries=5, retry_delay_base=10)
        result = execute_task(task, self._mock_logger())
        assert result.status == TaskStatus.SUCCESS
        assert result.attempts == 4
        calls = [c[0][0] for c in mock_sleep.call_args_list]
        assert calls == [10, 20, 40]

    def test_duration_is_positive_on_success(self):
        def slow():
            time.sleep(0.01)
            return True

        import time
        task = Task(name="test", description="test", callable_fn=slow)
        result = execute_task(task, self._mock_logger())
        assert result.duration_seconds > 0


# =============================================================================
# COORDINATOR (FULL RUN) TESTS
# =============================================================================

class TestCoordinator:
    def _mock_logger(self):
        logger = MagicMock(spec=MarkdownLogger)
        logger.log_path = "/tmp/test.md"
        return logger

    def test_all_success_returns_0(self):
        tasks = {
            "a": Task(name="a", description="a", callable_fn=lambda: True),
            "b": Task(name="b", description="b", callable_fn=lambda: True,
                      dependencies=["a"]),
        }
        code = run_coordinator(["b"], tasks, self._mock_logger())
        assert code == 0

    def test_partial_failure_returns_1(self):
        def fail():
            raise RuntimeError("fail")

        tasks = {
            "a": Task(name="a", description="a", callable_fn=lambda: True),
            "b": Task(name="b", description="b", callable_fn=fail,
                      dependencies=["a"]),
        }
        code = run_coordinator(["a", "b"], tasks, self._mock_logger())
        assert code == 1

    def test_all_failure_returns_2(self):
        def fail():
            raise RuntimeError("fail")

        tasks = {
            "a": Task(name="a", description="a", callable_fn=fail),
            "b": Task(name="b", description="b", callable_fn=lambda: True,
                      dependencies=["a"]),
        }
        code = run_coordinator(["b"], tasks, self._mock_logger())
        assert code == 2

    def test_dependency_failure_skips_dependents(self):
        def fail():
            raise RuntimeError("fail")

        was_called = {"b": False}
        def b_fn():
            was_called["b"] = True
            return True

        tasks = {
            "a": Task(name="a", description="a", callable_fn=fail),
            "b": Task(name="b", description="b", callable_fn=b_fn,
                      dependencies=["a"]),
        }
        run_coordinator(["b"], tasks, self._mock_logger())
        assert not was_called["b"]

    def test_dry_run_returns_0_without_executing(self):
        was_called = {"fn": False}
        def fn():
            was_called["fn"] = True
            return True

        tasks = {"a": Task(name="a", description="a", callable_fn=fn)}
        code = run_coordinator(["a"], tasks, self._mock_logger(), dry_run=True)
        assert code == 0
        assert not was_called["fn"]

    def test_disabled_task_skipped(self):
        tasks = {
            "a": Task(name="a", description="a",
                      callable_fn=lambda: True, enabled=False),
        }
        code = run_coordinator(["a"], tasks, self._mock_logger())
        assert code == 2

    def test_independent_tasks_both_run(self):
        results = {"a": False, "b": False}
        def a_fn():
            results["a"] = True
            return True
        def b_fn():
            results["b"] = True
            return True

        tasks = {
            "a": Task(name="a", description="a", callable_fn=a_fn),
            "b": Task(name="b", description="b", callable_fn=b_fn),
        }
        code = run_coordinator(["a", "b"], tasks, self._mock_logger())
        assert code == 0
        assert results["a"]
        assert results["b"]

    def test_circular_dependency_returns_2(self):
        tasks = {
            "a": Task(name="a", description="a", callable_fn=lambda: True,
                      dependencies=["b"]),
            "b": Task(name="b", description="b", callable_fn=lambda: True,
                      dependencies=["a"]),
        }
        code = run_coordinator(["a"], tasks, self._mock_logger())
        assert code == 2


# =============================================================================
# HEALTH CHECK TESTS
# =============================================================================

class TestHealthChecks:
    @patch("daily_coordinator.socket.create_connection")
    def test_check_network_success(self, mock_conn):
        mock_conn.return_value = MagicMock()
        passed, msg = check_network()
        assert passed
        assert "OK" in msg

    @patch("daily_coordinator.socket.create_connection",
           side_effect=socket.timeout("timed out"))
    def test_check_network_timeout(self, mock_conn):
        passed, msg = check_network()
        assert not passed
        assert "FAILED" in msg

    @patch("daily_coordinator.socket.create_connection",
           side_effect=OSError("no route"))
    def test_check_network_os_error(self, mock_conn):
        passed, msg = check_network()
        assert not passed

    @patch("daily_coordinator.subprocess.run")
    def test_check_keychain_success(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="pass123\n")
        passed, msg = check_keychain()
        assert passed

    @patch("daily_coordinator.subprocess.run")
    def test_check_keychain_failure(self, mock_run):
        mock_run.return_value = MagicMock(returncode=44, stdout="", stderr="not found")
        passed, msg = check_keychain()
        assert not passed

    @patch("daily_coordinator.os.path.exists", return_value=True)
    def test_check_google_credentials_exists(self, mock_exists):
        passed, msg = check_google_credentials()
        assert passed

    @patch("daily_coordinator.os.path.exists", return_value=False)
    def test_check_google_credentials_missing(self, mock_exists):
        passed, msg = check_google_credentials()
        assert not passed

    @patch("daily_coordinator.subprocess.run")
    def test_check_playwright_success(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        passed, msg = check_playwright()
        assert passed

    @patch("daily_coordinator.subprocess.run")
    def test_check_playwright_failure(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stderr="ModuleNotFoundError")
        passed, msg = check_playwright()
        assert not passed

    @patch("daily_coordinator.os.access", return_value=True)
    @patch("daily_coordinator.os.path.isfile", return_value=True)
    def test_check_ocr_tool_exists(self, mock_isfile, mock_access):
        passed, msg = check_ocr_tool()
        assert passed

    @patch("daily_coordinator.os.path.isfile", return_value=False)
    def test_check_ocr_tool_missing(self, mock_isfile):
        passed, msg = check_ocr_tool()
        assert not passed

    def test_all_checks_all_pass(self):
        fn1 = lambda: (True, "ok1")
        fn2 = lambda: (True, "ok2")
        passed, msg = all_checks(fn1, fn2)
        assert passed
        assert "ok1" in msg
        assert "ok2" in msg

    def test_all_checks_one_fails(self):
        fn1 = lambda: (True, "ok1")
        fn2 = lambda: (False, "fail2")
        passed, msg = all_checks(fn1, fn2)
        assert not passed
        assert "fail2" in msg

    def test_all_checks_first_fails_short_circuits(self):
        call_count = {"n": 0}
        def fn1():
            return (False, "fail1")
        def fn2():
            call_count["n"] += 1
            return (True, "ok2")

        passed, msg = all_checks(fn1, fn2)
        assert not passed
        assert call_count["n"] == 0


# =============================================================================
# MARKDOWN LOGGER TESTS
# =============================================================================

class TestMarkdownLogger:
    @patch("builtins.open", mock_open())
    @patch("daily_coordinator.os.makedirs")
    def test_logger_creates_dated_file(self, mock_makedirs):
        logger = MarkdownLogger("/fake/log/dir")
        today = datetime.now().strftime("%Y-%m-%d")
        assert today in logger.log_path
        assert logger.log_path.endswith(".md")

    @patch("builtins.open", mock_open())
    @patch("daily_coordinator.os.makedirs")
    def test_logger_writes_header(self, mock_makedirs):
        m = mock_open()
        with patch("builtins.open", m):
            logger = MarkdownLogger("/fake/log/dir")
        handle = m()
        written = "".join(str(c) for c in handle.write.call_args_list)
        assert "Daily Coordinator Log" in written

    @patch("builtins.open", mock_open())
    @patch("daily_coordinator.os.makedirs")
    def test_check_writes_checkbox(self, mock_makedirs):
        m = mock_open()
        with patch("builtins.open", m):
            logger = MarkdownLogger("/fake/log/dir")
            logger.check("network", True, "OK")
        written = "".join(str(c) for c in m().write.call_args_list)
        assert "[x]" in written

    @patch("builtins.open", mock_open())
    @patch("daily_coordinator.os.makedirs")
    def test_check_failure_writes_empty_checkbox(self, mock_makedirs):
        m = mock_open()
        with patch("builtins.open", m):
            logger = MarkdownLogger("/fake/log/dir")
            logger.check("network", False, "down")
        written = "".join(str(c) for c in m().write.call_args_list)
        assert "[ ]" in written

    @patch("builtins.open", mock_open())
    @patch("daily_coordinator.os.makedirs")
    def test_summary_includes_task_names(self, mock_makedirs):
        m = mock_open()
        with patch("builtins.open", m):
            logger = MarkdownLogger("/fake/log/dir")
            results = {
                "task_a": TaskResult(status=TaskStatus.SUCCESS, duration_seconds=1.5),
                "task_b": TaskResult(status=TaskStatus.FAILED, duration_seconds=3.0, error="oops"),
            }
            logger.summary(results)
        written = "".join(str(c) for c in m().write.call_args_list)
        assert "task_a" in written
        assert "task_b" in written
        assert "Summary" in written


# =============================================================================
# GLOBAL WATCHDOG TESTS
# =============================================================================

class TestWatchdog:
    def test_default_timeout_is_reasonable(self):
        """Default global timeout should be 10 minutes (600s)."""
        assert DEFAULT_GLOBAL_TIMEOUT == 600

    @patch("daily_coordinator.sys.exit")
    def test_watchdog_handler_exits_with_code_2(self, mock_exit):
        """Watchdog should force exit with code 2."""
        import daily_coordinator
        daily_coordinator._active_logger = None
        _watchdog_handler(signal.SIGALRM, None)
        mock_exit.assert_called_once_with(2)

    @patch("daily_coordinator.sys.exit")
    @patch("builtins.open", mock_open())
    @patch("daily_coordinator.os.makedirs")
    def test_watchdog_writes_to_log_before_exit(self, mock_makedirs, mock_exit):
        """Watchdog should write a timeout section to the log."""
        import daily_coordinator
        m = mock_open()
        with patch("builtins.open", m):
            logger = MarkdownLogger("/fake/log/dir")
            daily_coordinator._active_logger = logger
            _watchdog_handler(signal.SIGALRM, None)
        written = "".join(str(c) for c in m().write.call_args_list)
        assert "WATCHDOG" in written
        daily_coordinator._active_logger = None
