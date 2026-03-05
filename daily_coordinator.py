#!/usr/bin/env python3
"""
School District Daily Coordinator
==================================
Generic task orchestration framework for school district automation.
Supports dependency graphs, retry logic with exponential backoff,
pre-flight health checks, markdown logging, and a global watchdog timer.

This is a reusable framework. Customize the task registry and callable
functions for your district's specific workflows.

Usage:
    python daily_coordinator.py              # Run daily tasks
    python daily_coordinator.py --all        # Daily + check periodic tasks
    python daily_coordinator.py --task NAME  # Run a specific task by name
    python daily_coordinator.py --list       # List all registered tasks
    python daily_coordinator.py --dry-run    # Show what would run without executing
"""

import os
import sys
import time
import signal
import subprocess
import argparse
import socket
import traceback
from datetime import datetime
from dataclasses import dataclass, field
from typing import Callable, Optional, List, Dict, Tuple
from enum import Enum
from pathlib import Path

# === GLOBAL WATCHDOG ===
# Safety net: if the entire coordinator exceeds this limit, force-exit.
# Catches cases where subprocess.run timeout + kill doesn't work cleanly
# (common with browser processes that spawn child processes).
DEFAULT_GLOBAL_TIMEOUT = 600  # 10 minutes

_active_logger = None  # Set during run so the watchdog can write to the log


def _watchdog_handler(signum, frame):
    """SIGALRM handler: log the timeout and force-exit."""
    print("\n  WATCHDOG: Global timeout exceeded -- forcing exit.")
    if _active_logger:
        try:
            _active_logger.section("WATCHDOG TIMEOUT")
            _active_logger.check("global_timeout", False,
                                 "Coordinator exceeded global time limit -- force exit")
            _active_logger.close()
        except Exception:
            pass
    sys.exit(2)

# === PATHS ===
# Override these with environment variables for your district
DATA_DIR = os.environ.get("COORDINATOR_DATA_DIR", "./data")
SCRIPTS_DIR = os.environ.get("COORDINATOR_SCRIPTS_DIR", "./scripts")
LOG_DIR = os.environ.get("COORDINATOR_LOG_DIR", os.path.join(DATA_DIR, "logs"))


# =============================================================================
# DATA MODEL
# =============================================================================

class TaskStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


class Schedule(Enum):
    DAILY = "daily"
    MONTHLY_27TH = "monthly_27th"
    ON_DEMAND = "on_demand"


@dataclass
class TaskResult:
    status: TaskStatus
    duration_seconds: float
    message: str = ""
    error: str = ""
    attempts: int = 1


@dataclass
class Task:
    name: str
    description: str
    callable_fn: Optional[Callable] = None
    shell_command: Optional[List[str]] = None
    dependencies: List[str] = field(default_factory=list)
    max_retries: int = 1
    retry_delay_base: int = 10
    timeout_seconds: int = 300
    health_check: Optional[Callable] = None
    schedule: Schedule = Schedule.DAILY
    enabled: bool = True
    result: Optional[TaskResult] = None


# =============================================================================
# MARKDOWN LOGGER
# =============================================================================

class MarkdownLogger:
    def __init__(self, log_dir: str):
        os.makedirs(log_dir, exist_ok=True)
        today = datetime.now().strftime("%Y-%m-%d")
        self.log_path = os.path.join(log_dir, f"{today}.md")
        self.start_time = datetime.now()
        self._file = open(self.log_path, "a", encoding="utf-8")
        self._write_header()

    def _write_header(self):
        ts = self.start_time.strftime("%B %d, %Y %I:%M %p")
        self._file.write(f"\n# Daily Coordinator Log -- {ts}\n\n")
        self._file.flush()

    def section(self, title: str):
        self._file.write(f"\n## {title}\n\n")
        self._file.flush()

    def check(self, name: str, passed: bool, message: str):
        mark = "x" if passed else " "
        self._file.write(f"- [{mark}] **{name}**: {message}\n")
        self._file.flush()

    def task_start(self, task_name: str):
        ts = datetime.now().strftime("%I:%M:%S %p")
        self._file.write(f"\n### {task_name}\n")
        self._file.write(f"- **Started**: {ts}\n")
        self._file.flush()

    def task_result(self, task_name: str, result: TaskResult):
        status_icon = {
            TaskStatus.SUCCESS: "SUCCESS",
            TaskStatus.FAILED: "FAILED",
            TaskStatus.SKIPPED: "SKIPPED",
        }.get(result.status, str(result.status.value))

        self._file.write(f"- **Status**: {status_icon}\n")
        if result.duration_seconds > 0:
            self._file.write(f"- **Duration**: {result.duration_seconds:.1f}s\n")
        if result.attempts > 1:
            self._file.write(f"- **Attempts**: {result.attempts}\n")
        if result.message:
            self._file.write(f"- **Message**: {result.message}\n")
        if result.error:
            self._file.write(f"- **Error**: {result.error}\n")
        self._file.flush()

    def summary(self, results: Dict[str, TaskResult]):
        self._file.write("\n## Summary\n\n")
        self._file.write("| Task | Status | Duration | Attempts |\n")
        self._file.write("|------|--------|----------|----------|\n")

        success_count = 0
        total_count = 0
        for name, result in results.items():
            total_count += 1
            if result.status == TaskStatus.SUCCESS:
                success_count += 1
            dur = f"{result.duration_seconds:.1f}s" if result.duration_seconds > 0 else "-"
            att = str(result.attempts) if result.attempts > 0 else "-"
            self._file.write(f"| {name} | {result.status.value} | {dur} | {att} |\n")

        self._file.write(f"\n**Result**: {success_count}/{total_count} succeeded\n")
        total_dur = (datetime.now() - self.start_time).total_seconds()
        minutes = int(total_dur // 60)
        seconds = int(total_dur % 60)
        self._file.write(f"**Total time**: {minutes}m {seconds}s\n")
        self._file.flush()

    def close(self):
        total_dur = (datetime.now() - self.start_time).total_seconds()
        minutes = int(total_dur // 60)
        seconds = int(total_dur % 60)
        self._file.write(f"\n---\n*Completed in {minutes}m {seconds}s*\n")
        self._file.flush()
        self._file.close()


# =============================================================================
# HEALTH CHECK FUNCTIONS
# =============================================================================

def check_network() -> Tuple[bool, str]:
    """Verify internet connectivity by connecting to the SIS server."""
    host = os.environ.get("SIS_HOST", "powerschool.example.org")
    try:
        socket.create_connection((host, 443), timeout=10)
        return True, f"Network OK -- {host} reachable"
    except (socket.timeout, OSError) as e:
        return False, f"Network FAILED -- {e}"


def check_keychain() -> Tuple[bool, str]:
    """Verify SIS password exists in Keychain."""
    account = os.environ.get("SIS_ACCOUNT", "admin")
    service = os.environ.get("SIS_KEYCHAIN_SERVICE", "powerschool-credentials")
    result = subprocess.run(
        ["security", "find-generic-password", "-a", account, "-s", service, "-w"],
        capture_output=True, text=True
    )
    if result.returncode == 0:
        return True, "Keychain OK -- SIS password found"
    return False, "Keychain FAILED -- password not in Keychain"


def check_google_credentials() -> Tuple[bool, str]:
    """Verify Google credentials JSON file exists."""
    cred_path = os.environ.get(
        "GOOGLE_CREDENTIALS_PATH",
        os.path.join(DATA_DIR, "google_credentials.json")
    )
    if os.path.exists(cred_path):
        return True, f"Google credentials OK -- {os.path.basename(cred_path)} exists"
    return False, f"Google credentials MISSING -- {cred_path}"


def check_playwright() -> Tuple[bool, str]:
    """Verify Playwright module is importable."""
    try:
        result = subprocess.run(
            [sys.executable, "-c", "from playwright.sync_api import sync_playwright"],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0:
            return True, "Playwright OK -- module importable"
        return False, f"Playwright FAILED -- {result.stderr.strip()}"
    except Exception as e:
        return False, f"Playwright FAILED -- {e}"


def check_ocr_tool() -> Tuple[bool, str]:
    """Verify the ocr_pdf binary exists and is executable."""
    ocr_path = os.path.join(SCRIPTS_DIR, "ocr_pdf")
    if os.path.isfile(ocr_path) and os.access(ocr_path, os.X_OK):
        return True, "OCR tool OK -- ocr_pdf found and executable"
    return False, f"OCR tool MISSING -- {ocr_path}"


def all_checks(*check_fns) -> Tuple[bool, str]:
    """Run multiple health checks, fail if any fails."""
    messages = []
    for fn in check_fns:
        passed, msg = fn()
        messages.append(msg)
        if not passed:
            return False, "; ".join(messages)
    return True, "; ".join(messages)


# =============================================================================
# TASK CALLABLE FUNCTIONS
# =============================================================================

def run_organize_downloads() -> bool:
    """Run the downloads organizer shell script."""
    result = subprocess.run(
        ["/bin/zsh", os.path.join(SCRIPTS_DIR, "organize_downloads.sh")],
        capture_output=True, text=True, timeout=60
    )
    return result.returncode == 0


def run_sis_download() -> bool:
    """Run SIS report downloader via Playwright."""
    result = subprocess.run(
        [sys.executable, os.path.join(DATA_DIR, "sis_download.py")],
        capture_output=True, text=True,
        timeout=300,
        cwd=DATA_DIR
    )
    if result.returncode != 0:
        error_msg = (result.stderr or result.stdout or "SIS download failed").strip()
        raise RuntimeError(error_msg[-500:])  # Truncate to last 500 chars
    return True


def run_move_files() -> bool:
    """Run the file-move step of the daily workflow."""
    result = subprocess.run(
        [sys.executable, os.path.join(DATA_DIR, "daily_workflow.py"), "--move"],
        capture_output=True, text=True, timeout=60,
        cwd=DATA_DIR
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "Move files failed").strip()[-500:])
    return True


def run_enrollment_processing() -> bool:
    """Run enrollment processing to generate summary CSV."""
    result = subprocess.run(
        [sys.executable, os.path.join(DATA_DIR, "daily_workflow.py"), "--process"],
        capture_output=True, text=True, timeout=120,
        cwd=DATA_DIR
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "Enrollment processing failed").strip()[-500:])
    return True


def run_sheets_upload() -> bool:
    """Upload enrollment data to Google Sheets."""
    result = subprocess.run(
        [sys.executable, os.path.join(DATA_DIR, "daily_workflow.py"), "--upload"],
        capture_output=True, text=True, timeout=120,
        cwd=DATA_DIR
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "Sheets upload failed").strip()[-500:])
    return True


def run_report_processing() -> bool:
    """Run the report OCR + processing pipeline."""
    result = subprocess.run(
        [sys.executable, os.path.join(SCRIPTS_DIR, "process_reports.py")],
        capture_output=True, text=True,
        timeout=600,
        cwd=SCRIPTS_DIR
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "Report processing failed").strip()[-500:])
    return True


def run_report_upload() -> bool:
    """Upload report data to Google Sheets."""
    result = subprocess.run(
        [sys.executable, os.path.join(SCRIPTS_DIR, "upload_to_sheets.py")],
        capture_output=True, text=True, timeout=120,
        cwd=SCRIPTS_DIR
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "Report upload failed").strip()[-500:])
    return True


# =============================================================================
# TASK REGISTRY
# =============================================================================

def build_task_registry() -> Dict[str, Task]:
    """Build the complete task registry with dependency graph."""
    tasks = {}

    tasks["organize_downloads"] = Task(
        name="organize_downloads",
        description="Organize ~/Downloads into category folders",
        callable_fn=run_organize_downloads,
        dependencies=[],
        max_retries=1,
        retry_delay_base=5,
        timeout_seconds=60,
        schedule=Schedule.DAILY,
    )

    tasks["sis_download"] = Task(
        name="sis_download",
        description="Download daily reports from SIS via Playwright",
        callable_fn=run_sis_download,
        dependencies=["organize_downloads"],
        max_retries=3,
        retry_delay_base=30,
        timeout_seconds=300,
        health_check=lambda: all_checks(check_network, check_keychain, check_playwright),
        schedule=Schedule.DAILY,
    )

    tasks["move_files"] = Task(
        name="move_files",
        description="Move downloaded CSVs to data directories",
        callable_fn=run_move_files,
        dependencies=["sis_download"],
        max_retries=1,
        timeout_seconds=60,
        schedule=Schedule.DAILY,
    )

    tasks["enrollment_processing"] = Task(
        name="enrollment_processing",
        description="Process enrollment data and generate summary CSV",
        callable_fn=run_enrollment_processing,
        dependencies=["move_files"],
        max_retries=1,
        timeout_seconds=120,
        schedule=Schedule.DAILY,
    )

    tasks["sheets_upload"] = Task(
        name="sheets_upload",
        description="Upload enrollment data to Google Sheets",
        callable_fn=run_sheets_upload,
        dependencies=["enrollment_processing"],
        max_retries=2,
        retry_delay_base=10,
        timeout_seconds=120,
        health_check=check_google_credentials,
        schedule=Schedule.DAILY,
    )

    tasks["report_processing"] = Task(
        name="report_processing",
        description="OCR and process new report PDFs",
        callable_fn=run_report_processing,
        dependencies=[],
        max_retries=1,
        timeout_seconds=600,
        health_check=check_ocr_tool,
        schedule=Schedule.ON_DEMAND,
    )

    tasks["report_upload"] = Task(
        name="report_upload",
        description="Upload report data to Google Sheets",
        callable_fn=run_report_upload,
        dependencies=["report_processing"],
        max_retries=2,
        retry_delay_base=10,
        timeout_seconds=120,
        health_check=check_google_credentials,
        schedule=Schedule.ON_DEMAND,
    )

    return tasks


# =============================================================================
# TOPOLOGICAL SORT
# =============================================================================

def topological_sort(tasks: Dict[str, Task], selected: List[str]) -> List[str]:
    """Return task names in dependency order using Kahn's algorithm."""
    # Collect all needed tasks (selected + their transitive dependencies)
    needed = set()
    queue = list(selected)
    while queue:
        name = queue.pop(0)
        if name in needed:
            continue
        needed.add(name)
        if name in tasks:
            for dep in tasks[name].dependencies:
                queue.append(dep)

    # Build in-degree map
    in_degree = {n: 0 for n in needed}
    for name in needed:
        if name in tasks:
            for dep in tasks[name].dependencies:
                if dep in needed:
                    in_degree[name] = in_degree.get(name, 0) + 1

    # Kahn's algorithm
    ready = sorted([n for n in needed if in_degree[n] == 0])
    result = []
    while ready:
        node = ready.pop(0)
        result.append(node)
        for name in needed:
            if name in tasks and node in tasks[name].dependencies:
                in_degree[name] -= 1
                if in_degree[name] == 0:
                    ready.append(name)
        ready.sort()

    if len(result) != len(needed):
        missing = needed - set(result)
        raise ValueError(f"Circular dependency detected among: {missing}")

    return result


# =============================================================================
# EXECUTION ENGINE
# =============================================================================

def execute_task(task: Task, logger: MarkdownLogger) -> TaskResult:
    """Execute a single task with retry logic and health checks."""
    logger.task_start(task.name)

    # Run health check if present
    if task.health_check:
        passed, msg = task.health_check()
        logger.check(f"{task.name} pre-flight", passed, msg)
        if not passed:
            result = TaskResult(
                status=TaskStatus.SKIPPED,
                duration_seconds=0,
                message=f"Health check failed: {msg}"
            )
            logger.task_result(task.name, result)
            return result

    last_error = ""
    for attempt in range(1, task.max_retries + 1):
        start = time.time()
        try:
            if task.callable_fn:
                success = task.callable_fn()
            elif task.shell_command:
                proc = subprocess.run(
                    task.shell_command,
                    capture_output=True, text=True,
                    timeout=task.timeout_seconds
                )
                success = proc.returncode == 0
                if not success:
                    last_error = (proc.stderr or proc.stdout or "Command failed").strip()
                    raise RuntimeError(last_error[-500:])
            else:
                raise ValueError(f"Task {task.name} has no callable_fn or shell_command")

            duration = time.time() - start

            if success:
                result = TaskResult(
                    status=TaskStatus.SUCCESS,
                    duration_seconds=duration,
                    message="Completed successfully",
                    attempts=attempt
                )
                logger.task_result(task.name, result)
                return result
            else:
                raise RuntimeError("Task returned False")

        except Exception as e:
            duration = time.time() - start
            last_error = str(e)

            if attempt < task.max_retries:
                wait = task.retry_delay_base * (2 ** (attempt - 1))
                logger.check(
                    f"{task.name} attempt {attempt}",
                    False,
                    f"Failed ({last_error[:200]}), retrying in {wait}s..."
                )
                time.sleep(wait)
            else:
                result = TaskResult(
                    status=TaskStatus.FAILED,
                    duration_seconds=duration,
                    error=last_error[:500],
                    attempts=attempt
                )
                logger.task_result(task.name, result)
                return result

    return TaskResult(status=TaskStatus.FAILED, duration_seconds=0,
                      error="Unexpected: exhausted retries", attempts=task.max_retries)


def run_coordinator(task_names: List[str], tasks: Dict[str, Task],
                    logger: MarkdownLogger, dry_run: bool = False) -> int:
    """
    Execute tasks in dependency order.
    Returns: 0 = all success, 1 = partial failure, 2 = critical failure
    """
    try:
        execution_order = topological_sort(tasks, task_names)
    except ValueError as e:
        logger.section("FATAL ERROR")
        logger.check("Dependency resolution", False, str(e))
        logger.close()
        return 2

    if dry_run:
        logger.section("Dry Run -- Execution Order")
        for i, name in enumerate(execution_order, 1):
            task = tasks[name]
            deps = ", ".join(task.dependencies) if task.dependencies else "none"
            logger.check(
                f"Step {i}", True,
                f"{name} ({task.schedule.value}) -- {task.description} [depends: {deps}]"
            )
        logger.close()
        return 0

    logger.section("Task Execution")

    results = {}
    failed_tasks = set()

    for name in execution_order:
        task = tasks[name]

        # Check if any dependency failed
        blocked_by = [d for d in task.dependencies if d in failed_tasks]
        if blocked_by:
            result = TaskResult(
                status=TaskStatus.SKIPPED,
                duration_seconds=0,
                message=f"Skipped: dependency failed ({', '.join(blocked_by)})"
            )
            logger.task_start(name)
            logger.task_result(name, result)
            results[name] = result
            failed_tasks.add(name)
            continue

        if not task.enabled:
            result = TaskResult(status=TaskStatus.SKIPPED, duration_seconds=0,
                                message="Task disabled")
            results[name] = result
            continue

        print(f"  Running: {name} -- {task.description}")
        result = execute_task(task, logger)
        results[name] = result
        task.result = result

        if result.status == TaskStatus.SUCCESS:
            print(f"    -> SUCCESS ({result.duration_seconds:.1f}s)")
        elif result.status == TaskStatus.FAILED:
            print(f"    -> FAILED: {result.error[:100]}")
            failed_tasks.add(name)
        elif result.status == TaskStatus.SKIPPED:
            print(f"    -> SKIPPED: {result.message[:100]}")
            failed_tasks.add(name)

    logger.summary(results)
    logger.close()

    statuses = [r.status for r in results.values()]
    if all(s == TaskStatus.SUCCESS for s in statuses):
        return 0
    elif any(s == TaskStatus.SUCCESS for s in statuses):
        return 1
    else:
        return 2


# =============================================================================
# CLI ENTRY POINT
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="School District Daily Coordinator -- Task Orchestration Framework"
    )
    parser.add_argument("--all", action="store_true",
                        help="Run daily tasks + check periodic tasks")
    parser.add_argument("--task", type=str,
                        help="Run a specific task by name (e.g., report_processing)")
    parser.add_argument("--list", action="store_true",
                        help="List all registered tasks and their schedules")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show execution plan without running anything")
    parser.add_argument("--timeout", type=int, default=DEFAULT_GLOBAL_TIMEOUT,
                        help=f"Global timeout in seconds (default: {DEFAULT_GLOBAL_TIMEOUT})")
    args = parser.parse_args()

    tasks = build_task_registry()

    # --list mode
    if args.list:
        print(f"\n  Registered Tasks:")
        print(f"  {'Name':<25} {'Schedule':<15} {'Retries':<10} {'Dependencies'}")
        print(f"  {'-'*75}")
        for name, task in tasks.items():
            deps = ", ".join(task.dependencies) if task.dependencies else "none"
            print(f"  {name:<25} {task.schedule.value:<15} {task.max_retries:<10} {deps}")
        print()
        return 0

    print(f"\n{'='*55}")
    print(f"  School District Daily Coordinator")
    print(f"  {datetime.now().strftime('%B %d, %Y %I:%M %p')}")
    print(f"{'='*55}\n")

    logger = MarkdownLogger(LOG_DIR)

    # Arm the global watchdog timer
    global _active_logger
    _active_logger = logger
    signal.signal(signal.SIGALRM, _watchdog_handler)
    signal.alarm(args.timeout)

    # Determine which tasks to run
    if args.task:
        if args.task not in tasks:
            print(f"  ERROR: Unknown task '{args.task}'. Use --list to see available tasks.")
            logger.close()
            return 2
        selected = [args.task]
    elif args.all:
        today = datetime.now().day
        selected = []
        for name, task in tasks.items():
            if task.schedule == Schedule.DAILY:
                selected.append(name)
            elif task.schedule == Schedule.MONTHLY_27TH and today == 27:
                selected.append(name)
    else:
        selected = [n for n, t in tasks.items() if t.schedule == Schedule.DAILY]

    if not selected:
        print("  No tasks to run.")
        logger.close()
        return 0

    # Run pre-flight checks (informational, logged but non-blocking)
    logger.section("Pre-flight Checks")
    print("  Pre-flight checks:")
    for fn in [check_network, check_keychain, check_google_credentials, check_playwright]:
        passed, msg = fn()
        logger.check(fn.__name__, passed, msg)
        mark = "OK" if passed else "FAIL"
        print(f"    [{mark}] {fn.__name__}")
    print()

    exit_code = run_coordinator(selected, tasks, logger, dry_run=args.dry_run)

    # Disarm the watchdog on clean exit
    signal.alarm(0)

    status_msg = {0: "ALL TASKS SUCCEEDED", 1: "PARTIAL FAILURE", 2: "CRITICAL FAILURE"}
    print(f"\n{'='*55}")
    print(f"  {status_msg.get(exit_code, 'UNKNOWN')}")
    print(f"  Log: {logger.log_path}")
    print(f"{'='*55}\n")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
