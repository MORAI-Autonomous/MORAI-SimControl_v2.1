"""Readable results for people (QA) as well as CI.

Every test gets one block, the same in the console and in the HTML report:

    ────────────────────────────────────────────────
    ✔ PASS   time_mode › test_x                0.31s
      <what it checks, from the docstring>

      [준비]
        GetTimeMode                       OK    1ms
          응답  config.mode = VARIABLE
      [1] <step name>
        SetTimeMode                       OK    3ms
          요청  config.mode = FIXED, ...
      [정리]
        ...

Calls are grouped by phase (fixture setup, the test, fixture teardown) and inside the test by the
names given with client.step(...). Requests and answers are shown as key = value with the enum
prefixes removed. JUnit XML gets the description and the same block as test properties.

The description is the first paragraph of the test function's docstring. Parameters of a
parametrized test can be used in it as {name}.
"""

from __future__ import annotations

import html
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from common import sim_log
from morai_client import ApiClient, CallRecord

# Set by the client fixture; the hooks read its call log and schema.
CLIENT: Optional[ApiClient] = None

_WIDTH = 100
_MAX_FIELDS = 60
_PHASE_TITLE = {"setup": "준비", "teardown": "정리"}


def _unicode_ok() -> bool:
    encoding = (getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "")
    return encoding in ("utf8", "utf16", "utf32")


_UNICODE = _unicode_ok()
_MARK = {"passed": "✔" if _UNICODE else "O", "failed": "✘" if _UNICODE else "X",
         "error": "✘" if _UNICODE else "X", "skipped": "-"}
_LABEL = {"passed": "PASS", "failed": "FAIL", "error": "ERROR", "skipped": "SKIP"}
_RULE = ("─" if _UNICODE else "-") * _WIDTH


def _cols(text: str) -> int:
    """Terminal columns of text: Korean and other wide characters take two."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _justify(left: str, right: str) -> str:
    return left + " " * max(2, _WIDTH - _cols(left) - _cols(right)) + right


# ---- values -----------------------------------------------------------------

_enum_prefixes: List[str] = []


def _load_enum_prefixes() -> None:
    """TIME_MODE_, SCENARIO_ACTION_, ... from the enums in the schema, longest first."""
    global _enum_prefixes
    if _enum_prefixes or CLIENT is None or CLIENT.pool is None:
        return
    prefixes = set()
    for opcode in CLIENT.opcodes.values():
        for type_name in (opcode["request_type"], opcode["response_type"]):
            if type_name:
                _collect_enums(CLIENT.pool.FindMessageTypeByName(type_name), prefixes, set())
    _enum_prefixes = sorted(prefixes, key=len, reverse=True)


def _collect_enums(descriptor, prefixes: set, seen: set) -> None:
    if descriptor.full_name in seen:
        return
    seen.add(descriptor.full_name)
    for f in descriptor.fields:
        if f.enum_type is not None:
            prefixes.add(re.sub(r"(?<!^)(?=[A-Z])", "_", f.enum_type.name).upper() + "_")
        if f.message_type is not None:
            _collect_enums(f.message_type, prefixes, seen)


def _show_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        for prefix in _enum_prefixes:
            if value.startswith(prefix) and len(value) > len(prefix):
                return value[len(prefix):]
        return value
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _is_timestamp(value: Dict[str, Any]) -> bool:
    return bool(value) and set(value) <= {"seconds", "nanos"}


def _flatten(value: Any, key: str, out: List[Tuple[str, str]]) -> None:
    if isinstance(value, dict):
        if _is_timestamp(value):
            seconds = int(value.get("seconds", 0)) + int(value.get("nanos", 0)) / 1e9
            out.append((key, f"{seconds:.6g} s"))
            return
        if not value:
            out.append((key, "{}"))
        for name, inner in value.items():
            _flatten(inner, f"{key}.{name}" if key else name, out)
    elif isinstance(value, list):
        if not value:
            out.append((key, "[]"))
        for i, inner in enumerate(value):
            _flatten(inner, f"{key}[{i}]", out)
    else:
        out.append((key, _show_value(value)))


def _fields(value: Dict[str, Any]) -> List[str]:
    pairs: List[Tuple[str, str]] = []
    _flatten(value, "", pairs)
    shown = [f"{k} = {v}" for k, v in pairs[:_MAX_FIELDS]]
    if len(pairs) > _MAX_FIELDS:
        shown.append(f"... {len(pairs) - _MAX_FIELDS}개 더")
    return shown


def _wrap(label: str, items: List[str], indent: str) -> List[str]:
    """label  a = 1, b = 2, ... wrapped at _WIDTH, continuation lines aligned under the first item."""
    head = f"{indent}{label}  "
    pad = " " * _cols(head)
    lines, line = [], head
    for i, item in enumerate(items):
        piece = item + ("," if i < len(items) - 1 else "")
        if line not in (head, pad) and _cols(line) + 1 + _cols(piece) > _WIDTH:
            lines.append(line.rstrip())
            line = pad
        line += ("" if line in (head, pad) else " ") + piece
    lines.append(line.rstrip())
    return lines


# ---- one test block ---------------------------------------------------------

def _call_lines(c: CallRecord, indent: str) -> List[str]:
    if c.ok:
        result = "OK"
    elif c.reason_name in ("NO_ANSWER", "CONNECTION_LOST"):
        result = "응답 없음" if c.reason_name == "NO_ANSWER" else "연결 끊김"
    elif c.expected_refusal:
        result = f"거절 {c.reason_name} (기대)"
    else:
        result = f"거절 {c.reason_name}"
    lines = [_justify(f"{indent}{c.op_name}", f"{result}  {c.elapsed_ms:5.0f}ms")]
    inner = indent + "  "
    if c.request:
        lines += _wrap("요청", _fields(c.request), inner)
    if c.ok and c.response:
        lines += _wrap("응답", _fields(c.response), inner)
    if not c.ok:
        lines.append(f"{inner}사유  {c.reason_name} — {c.message}" if c.message else f"{inner}사유  {c.reason_name}")
    return lines


def _section_lines(header: str, calls: List[CallRecord], failure: str) -> List[str]:
    lines = [f"  {header}"] if header else []
    for c in calls:
        lines += _call_lines(c, "    ")
    if failure:
        lines.append(f"    {_MARK['failed']} 실패: {failure}")
    return lines


def _steps(calls: List[CallRecord]) -> List[Tuple[str, List[CallRecord]]]:
    groups: List[Tuple[str, List[CallRecord]]] = []
    for c in calls:
        if not groups or groups[-1][0] != c.step:
            groups.append((c.step, []))
        groups[-1][1].append(c)
    return groups


def render_block(info: Dict[str, Any]) -> List[str]:
    status = info["status"]
    head = f"{_MARK[status]} {_LABEL[status]:<6} {info['suite']} › {info['name']}"
    lines = [_RULE, _justify(head, f"{info['duration']:.2f}s")]
    if info["description"]:
        lines.append(f"  {info['description']}")
    lines.append("")

    phases: Dict[str, List[CallRecord]] = info["calls"]
    failures: Dict[str, str] = info["failures"]
    if phases.get("setup") or failures.get("setup"):
        lines += _section_lines(f"[{_PHASE_TITLE['setup']}]", phases.get("setup", []), failures.get("setup", ""))
    groups = _steps(phases.get("call", []))
    named = any(name for name, _ in groups)
    for i, (name, calls) in enumerate(groups, 1):
        # Without step names the test's calls go under one [테스트] header; with them, each group is numbered.
        header = f"[{i}] {name or '(이름 없음)'}" if named else "[테스트]"
        lines += _section_lines(header, calls, failures.get("call", "") if i == len(groups) else "")
    if not groups and failures.get("call"):
        lines.append(f"    {_MARK['failed']} 실패: {failures['call']}")
    if phases.get("teardown") or failures.get("teardown"):
        lines += _section_lines(f"[{_PHASE_TITLE['teardown']}]", phases.get("teardown", []), failures.get("teardown", ""))
    log = info.get("sim_log") or []
    if log:
        counts = {lvl: sum(1 for l, _ in log if l == lvl) for lvl in ("심각", "오류", "경고")}
        summary = ", ".join(f"{k} {v}" for k, v in counts.items() if v)
        lines.append(f"  [시뮬레이터 로그] {summary}")
        for level, text in log[:sim_log.MAX_LINES]:
            lines.append(f"    {level}  {text}")
        if len(log) > sim_log.MAX_LINES:
            lines.append(f"    ... {len(log) - sim_log.MAX_LINES}줄 더")
    return lines


def describe(item: pytest.Item) -> str:
    doc = getattr(getattr(item, "function", None), "__doc__", None) or ""
    text = " ".join(doc.strip().split("\n\n")[0].split())
    params: Dict[str, Any] = getattr(getattr(item, "callspec", None), "params", {})
    try:
        return text.format(**params) if text else ""
    except (KeyError, IndexError, ValueError):
        return text


def _failure_text(report) -> str:
    crash = getattr(getattr(report, "longrepr", None), "reprcrash", None)
    text = crash.message if crash is not None else str(report.longrepr or "")
    return " ".join(text.split("\n")[0:2]).strip()


def _log_length() -> int:
    return len(CLIENT.call_log) if CLIENT is not None else 0


# ---- collecting -------------------------------------------------------------

_sim_log_path = None


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    item._api_log_start = _log_length()
    item._sim_log_offset = sim_log.size(_sim_log_path)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    start = getattr(item, "_api_log_start", _log_length())
    outcome = yield
    report = outcome.get_result()
    end = _log_length()
    item._api_log_start = end
    _load_enum_prefixes()

    info = item.__dict__.setdefault("_report_info", {
        "suite": item.nodeid.split("::")[0].replace("\\", "/").split("/")[-2],
        "name": item.nodeid.split("::", 1)[-1],
        "description": describe(item),
        "calls": {}, "failures": {}, "outcomes": {}, "duration": 0.0,
    })
    info["calls"][report.when] = CLIENT.call_log[start:end] if CLIENT is not None else []
    info["outcomes"][report.when] = report.outcome
    info["duration"] += report.duration
    if report.failed:
        info["failures"][report.when] = _failure_text(report)
    report.description = info["description"]
    report.report_info = info
    if report.when == "teardown":
        info["sim_log"] = sim_log.read_since(_sim_log_path, getattr(item, "_sim_log_offset", 0))
        severe = [text for level, text in info["sim_log"] if level == "심각"]
        if severe and report.outcome == "passed":
            # An ensure or a fatal error inside the simulator fails the test even when every answer was fine.
            report.outcome = "failed"
            report.longrepr = "시뮬레이터 로그에 심각한 오류: " + severe[0]
            info["outcomes"]["teardown"] = "failed"
            info["failures"]["teardown"] = "시뮬레이터 로그: " + severe[0]
        info["status"] = _final_status(info["outcomes"])
        # JUnit reads the report's own copy of user_properties, taken before this point.
        report.user_properties.append(("description", info["description"]))
        report.user_properties.append(("report", "\n".join(render_block(info))))
        _finished.append(info)


def _final_status(outcomes: Dict[str, str]) -> str:
    if outcomes.get("setup") == "failed" or outcomes.get("teardown") == "failed":
        return "error"
    if outcomes.get("setup") == "skipped":
        return "skipped"
    return outcomes.get("call", "error")


# ---- console ----------------------------------------------------------------

def pytest_report_teststatus(report, config):
    """Keeps the counts in the summary but drops the dots: the block replaces them."""
    if report.when == "call":
        return report.outcome, "", ""
    if report.failed:
        return "error", "", ""
    if report.skipped:
        return "skipped", "", ""
    return "", "", ""


_terminal_reporter = None


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    global _terminal_reporter, _sim_log_path
    _terminal_reporter = config.pluginmanager.getplugin("terminalreporter")
    _sim_log_path = sim_log.resolve(config.getoption("--sim-log"))
    if _terminal_reporter is not None:
        _terminal_reporter.write_line(f"simulator log: {_sim_log_path or '(not read)'}")


def pytest_runtest_logreport(report):
    if report.when != "teardown" or _terminal_reporter is None:
        return
    info = report.report_info
    status = info["status"]
    tr = _terminal_reporter
    # write_line() forgets the current file, which makes pytest print the file name again before
    # every test; restore it afterwards so the name shows once per file.
    current = tr.currentfspath
    for i, line in enumerate(render_block(info)):
        if i == 1:
            tr.write_line(line, green=status == "passed", red=status in ("failed", "error"),
                          yellow=status == "skipped", bold=True)
        else:
            tr.write_line(line)
    tr.write_line("")
    tr.currentfspath = current


# ---- HTML -------------------------------------------------------------------

_finished: List[Dict[str, Any]] = []


def pytest_addoption(parser):
    parser.addoption("--report-html", default="", help="write the readable HTML report to this file")
    parser.addoption("--sim-log", default="",
                     help="simulator log file to check per test (default: this project's Saved/Logs/"
                          "MoraiSimulator.log; 'none' to switch off)")


def pytest_sessionfinish(session, exitstatus):
    path = session.config.getoption("--report-html")
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(render_html(_finished), encoding="utf-8")


_HTML_COLOR = {"passed": "#1a7f37", "failed": "#cf222e", "error": "#cf222e", "skipped": "#9a6700"}


def render_html(infos: List[Dict[str, Any]]) -> str:
    counts: Dict[str, int] = {}
    for info in infos:
        counts[info["status"]] = counts.get(info["status"], 0) + 1
    summary = ", ".join(f"{_LABEL[k]} {v}" for k, v in counts.items())
    parts = []
    suite = None
    for info in infos:
        if info["suite"] != suite:
            suite = info["suite"]
            parts.append(f"<h2>{html.escape(suite)}</h2>")
        status = info["status"]
        block = "\n".join(render_block(info)[2:])  # the rule and the title line become the <summary>
        opened = " open" if status in ("failed", "error") else ""
        parts.append(
            f'<details{opened}><summary><b style="color:{_HTML_COLOR[status]}">{_LABEL[status]}</b> '
            f'{html.escape(info["name"])} <span class="d">{html.escape(info["description"])}</span>'
            f' <span class="t">{info["duration"]:.2f}s</span></summary><pre>{html.escape(block)}</pre></details>')
    body = "\n".join(parts)
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>Automation API 테스트</title>
<style>
body {{ font-family: sans-serif; margin: 24px; }}
summary {{ cursor: pointer; padding: 4px 0; }}
.d {{ color: #555; margin-left: 8px; }} .t {{ color: #888; float: right; }}
pre {{ background: #f6f8fa; padding: 12px; font-size: 13px; overflow-x: auto; }}
</style></head><body>
<h1>Automation API 테스트</h1><p>{html.escape(summary)}</p>
{body}
</body></html>
"""
