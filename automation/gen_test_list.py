"""Writes TESTS.md: every test in suites/ with what it checks, read from the test docstrings.

    python gen_test_list.py            write TESTS.md
    python gen_test_list.py --check    exit 1 if TESTS.md is out of date (nothing written)

The files are parsed, not imported, so no simulator, pytest or protobuf is needed. Each test's
docstring (one sentence, in Korean) is its row; write it as what a reader can verify. Run this after
adding or changing a test and commit TESTS.md with it.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
SUITES = HERE / "suites"
OUT = HERE / "TESTS.md"

# Folder -> heading. A folder missing here is listed under its own name.
AREAS = {
    "catalog": "카탈로그 (GetObjectCatalog)",
    "entity": "엔티티 생성·이동·조회·삭제, 차량 설정",
    "sensor": "센서 장착·설정",
    "driving": "주행 제어 (ManualControl, 넘겨주기, SetRoute)",
    "scenario": "시나리오 운용 (Suite·Project·Scenario, 편집·재생)",
    "time_mode": "시간 모드 (GetTimeMode·SetTimeMode·StepSimulation)",
    "observation": "관측 (시점·화면 좌표·캡처·카메라 이미지)",
    "map": "도로 조회·배치 위치 (GetRoadsNearby·GetLinkConnections·FindPlacement)",
    "network": "네트워크 (템플릿·생성·수정·삭제)",
    "fidelity": "Fidelity 설정",
    "zy_datagen": "Data Gen (보드 전환·Config·Item·생성, 테스트 Suite 다음에 실행)",
    "zz_map": "맵 열기 (OpenMap, 마지막에 실행)",
    "sweep": "전수 조사 (maps · objects · networks 프로필)",
}


def _first_paragraph(doc: Optional[str]) -> str:
    if not doc:
        return ""
    return " ".join(doc.strip().split("\n\n")[0].split())


def _decorator_name(node: ast.expr) -> str:
    target = node.func if isinstance(node, ast.Call) else node
    return ast.unparse(target)


def _params(func: ast.FunctionDef) -> str:
    """'ids' of each parametrize decorator, or its argument names when it has none."""
    parts: List[str] = []
    for deco in func.decorator_list:
        if not (isinstance(deco, ast.Call) and _decorator_name(deco).endswith("mark.parametrize")):
            continue
        ids = next((k.value for k in deco.keywords if k.arg == "ids"), None)
        if isinstance(ids, (ast.List, ast.Tuple)) and all(isinstance(e, ast.Constant) for e in ids.elts):
            parts.append(", ".join(str(e.value) for e in ids.elts))
        elif deco.args and isinstance(deco.args[1] if len(deco.args) > 1 else None, (ast.List, ast.Tuple)):
            parts.append(f"{ast.literal_eval(deco.args[0]) if isinstance(deco.args[0], ast.Constant) else ''}"
                         f" {len(deco.args[1].elts)}가지".strip())
        else:
            parts.append("여러 경우")
    return " / ".join(parts)


def _cell(text: str) -> str:
    """A table cell: pipes escaped, and the docstring's {placeholders} (filled in per case by the
    report plugin) shown as `<name>`; a sweep's '{map_item[_id]}' becomes `<map>`."""
    text = text.replace("|", "\\|")
    text = re.sub(r"'?\{(\w+?)_item\[_id\]\}'?", r"`<\1>`", text)
    return re.sub(r"\{(\w+)\}", r"`<\1>`", text)


def _tests(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            yield node.name, node
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for sub in node.body:
                if isinstance(sub, ast.FunctionDef) and sub.name.startswith("test_"):
                    yield f"{node.name}::{sub.name}", sub


def build() -> str:
    lines = [
        "# Automation API 테스트 목록",
        "",
        "`suites/` 의 모든 테스트와 각 테스트가 확인하는 내용입니다. 실행 방법·프로필은 [README](README.md) 를 보세요.",
        "",
        "이 파일은 `python gen_test_list.py` 가 테스트 docstring 으로 만듭니다. 직접 고치지 말고, 테스트를",
        "추가·수정한 뒤 다시 생성해 함께 커밋하세요.",
        "",
        "- **경우:** `parametrize` 로 한 테스트가 여러 번 도는 경우 그 목록(또는 개수)",
        "- **전수 조사:** `suites/sweep/` 은 대상(맵·모델·템플릿)을 실행할 때 카탈로그에서 받아 오므로,",
        "  표의 한 줄이 실제로는 대상 개수만큼 돕니다. 기본 `quick` 프로필에는 포함되지 않습니다.",
        "",
    ]
    body: List[str] = []
    toc: List[str] = []
    total = 0
    folders = sorted((p for p in SUITES.iterdir() if p.is_dir() and not p.name.startswith("__")),
                     key=lambda p: (list(AREAS).index(p.name) if p.name in AREAS else len(AREAS), p.name))
    for folder in folders:
        files = sorted(folder.glob("test_*.py"))
        if not files:
            continue
        heading = AREAS.get(folder.name, folder.name)
        count = 0
        section: List[str] = []
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            rows = []
            for name, func in _tests(tree):
                rows.append(f"| `{name}` | {_cell(_first_paragraph(ast.get_docstring(func)))} | {_cell(_params(func))} |")
            if not rows:
                continue
            count += len(rows)
            rel = path.relative_to(HERE).as_posix()
            section += [f"### [{path.name}]({rel})", ""]
            summary = _first_paragraph(ast.get_docstring(tree))
            if summary:
                section += [_cell(summary), ""]
            section += ["| 테스트 | 확인 내용 | 경우 |", "|---|---|---|", *rows, ""]
        total += count
        anchor = f"area-{folder.name}"
        toc.append(f"| [{heading}](#{anchor}) | `suites/{folder.name}/` | {count} |")
        body += [f'<a id="{anchor}"></a>', "", f"## {heading}", "", *section]
    lines += ["| 영역 | 폴더 | 테스트 수 |", "|---|---|---|", *toc, f"| **합계** | | **{total}** |", "", *body]
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    text = build()
    if "--check" in sys.argv[1:]:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print(f"{OUT.name} is out of date: run python gen_test_list.py")
            return 1
        print(f"{OUT.name} is up to date")
        return 0
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
