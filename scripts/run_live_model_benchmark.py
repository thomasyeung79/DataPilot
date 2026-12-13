"""V5.4 受控真实模型评测入口；默认完全离线，需双重显式授权。

默认运行只输出 `unauthorized_offline` 报告，不读取 .env、不构造真实 Provider、
不发送网络请求。只有同时满足以下条件才会进入真实评测路径：

1) 命令行显式传入 `--authorize <授权短语>`；
2) 环境变量 `DATAPILOT_LIVE_API` 等于同一短语（复用现有真实 API 测试保护）。

本轮实现与验收均未运行真实评测。
"""

import argparse
import json
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from src.live_model_benchmark import (AUTHORIZATION_ENV, run_live_benchmark)  # noqa: E402
from src.llm_provider import LLMConfig  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="受控真实模型评测；默认完全离线，不在本轮运行真实评测。")
    parser.add_argument(
        "--authorize", metavar="CONFIRM_PHRASE", default=None,
        help=f"显式授权短语；且环境变量 {AUTHORIZATION_ENV} 必须等于同一短语")
    args = parser.parse_args(argv)
    # config_loader 只在模块完成授权校验后被调用；未授权时不会读取 .env。
    report = run_live_benchmark(
        confirmation=args.authorize,
        config_loader=LLMConfig.from_environment,
    )
    print(json.dumps(report.to_dict(), ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
