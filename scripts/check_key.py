"""最小化验证盲审通道凭据可用（只发 1 个 token 的探活请求）。

用法：.venv\\Scripts\\python.exe scripts\\check_key.py
退出码：0=可用；1=调用失败；2=未配置 Key。

通道由 config/system.yaml 的 review.base_url / model / api_key_env / extra_headers 决定，
默认官方 DeepSeek，也支持 OpenCode Go 订阅网关。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import HubConfig, review_api_key  # noqa: E402


def main() -> int:
    review = HubConfig.load().system.review
    key = review_api_key(review)
    if not key:
        print(
            f"FAIL: {review.api_key_env} 未配置"
            f"（盲审通道 {review.base_url}, model={review.model}；请用用户级环境变量写入并新开终端）"
        )
        return 2

    try:
        from openai import OpenAI

        client = OpenAI(
            api_key=key,
            base_url=review.base_url,
            timeout=30,
            max_retries=0,
            default_headers=dict(review.extra_headers) if review.extra_headers else {},
        )
        response = client.chat.completions.create(
            model=review.model,
            messages=[{"role": "user", "content": "reply with: ok"}],
            max_tokens=64,
            temperature=0,
        )
        reply = response.choices[0].message.content
        print(
            "PASS: 盲审通道可用 "
            f"({review.api_key_env} -> {review.base_url}, model={review.model}, reply={reply!r})"
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - 探活失败需要完整原因
        print(f"FAIL: 盲审通道调用失败: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
