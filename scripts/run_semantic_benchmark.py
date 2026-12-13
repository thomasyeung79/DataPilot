"""打印 V5.3 语义分析评测报告；离线脚本化候选，不调用模型或外部服务。"""

import json
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from src.semantic_benchmark import run_benchmark  # noqa: E402


def main():
    print(json.dumps(run_benchmark().to_dict(), ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
