"""校验 YAML 用例。

用法：
    python scripts/case_validate.py                 # 校验 examples/cases
    python scripts/case_validate.py path/to/cases   # 校验目录
    python scripts/case_validate.py cases/login.yaml
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from at.case import load_case  # noqa: E402
from at.case_lint import lint_case  # noqa: E402
from at.types import CaseError  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AT 用例校验")
    parser.add_argument("path", nargs="?", default="examples/cases", help="用例文件或目录")
    args = parser.parse_args(argv)

    root = Path(args.path)
    if not root.exists():
        print(f"路径不存在: {root}")
        return 1
    files = sorted(root.rglob("*.yaml")) if root.is_dir() else [root]

    bad = 0
    for path in files:
        try:
            case = load_case(path)
        except CaseError as exc:
            print(f"[FAIL] {path}")
            print(f"       - {exc}")
            bad += 1
            continue

        problems = lint_case(case)
        if problems:
            print(f"[FAIL] {path}")
            for problem in problems:
                print(f"       - {problem}")
            bad += 1
        else:
            print(f"[ OK ] {path}  ({len(case.steps)} 步, app={case.spec.app.package})")

    print(f"\n{len(files)} 个文件，{bad} 个有问题")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
