"""最小化验证 DEEPSEEK_API_KEY 可用（只发 1 个 token 的探活请求）。

用法：.venv\\Scripts\\python.exe scripts\\check_key.py
退出码：0=可用；1=调用失败；2=未配置 Key。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import HubConfig, deepseek_api_key  # noqa: E402


def main() -> int:
    key = deepseek_api_key()
    if not key:
        print("FAIL: DEEPSEEK_API_KEY 未配置（请用用户级环境变量写入，并新开终端）")
        return 2

    review = HubConfig.load().system.review
    try:
        from openai import OpenAI

        client = OpenAI(
            api_key=key,
            base_url=review.base_url,
            timeout=30,
            max_retries=0,
        )
        response = client.chat.completions.create(
            model=review.model,
            messages=[{"role": "user", "content": "reply with: ok"}],
            max_tokens=1,
            temperature=0,
        )
        reply = response.choices[0].message.content
        print(
            "PASS: DeepSeek API 可用 "
            f"(model={review.model}, base_url={review.base_url}, reply={reply!r})"
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - 探活失败需要完整原因
        print(f"FAIL: DeepSeek API 调用失败: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
