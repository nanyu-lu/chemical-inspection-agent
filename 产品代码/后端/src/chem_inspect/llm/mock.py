"""Mock 模型客户端。

用途：
1. 单测不依赖网络（CI/离线环境可跑）
2. 没有 API Key 时仍能演示完整链路（`NETWORK_MODE=offline` + Mock）
"""

from __future__ import annotations

import json

from .base import LLMResult
from .maas import MaasError

DEFAULT_PRESCREEN_JSON = json.dumps(
    {
        "items": [
            {"code": "CI-06", "present": True, "reason": "mock: 画面中部有法兰与周向螺栓"},
            {"code": "CI-11", "present": True, "reason": "mock: 右侧有防爆接线盒"},
        ]
    },
    ensure_ascii=False,
)


DEFAULT_SUB_ITEM_JSON = json.dumps(
    {
        "present": False,
        "confidence": 0.2,
        "evidence": "mock: 未发现该子项缺陷",
        "bbox": None,
        "undecidable": False,
        "reason": "mock",
    },
    ensure_ascii=False,
)

DEFAULT_VERIFY_JSON = json.dumps(
    {
        "confirmed": True,
        "confidence": 0.9,
        "reason": "mock: 裁剪块内确认存在该缺陷",
    },
    ensure_ascii=False,
)


DEFAULT_VISION_JSON = json.dumps(
    {
        "detections": [
            {
                "hazard_type": "HZ-06",
                "present": True,
                "confidence": 0.91,
                "bbox": [600, 200, 900, 900],
                "evidence": "出口门前堆放纸箱，通行受阻",
            },
            {
                "hazard_type": "HZ-01",
                "present": False,
                "confidence": 0.1,
                "bbox": None,
                "evidence": "画面内无人员",
            },
        ],
        "other_observations": "",
    },
    ensure_ascii=False,
)


class MockClient:
    """按构造参数返回固定响应的假客户端。"""

    def __init__(
        self,
        vision_json: str = DEFAULT_VISION_JSON,
        *,
        sub_item_json: str = DEFAULT_SUB_ITEM_JSON,
        verify_json: str = DEFAULT_VERIFY_JSON,
        prescreen_json: str = DEFAULT_PRESCREEN_JSON,
        fail_vision_times: int = 0,
        model: str = "mock-vl",
        latency_ms: int = 42,
    ) -> None:
        self._vision_json = vision_json
        self._sub_item_json = sub_item_json
        self._verify_json = verify_json
        self._prescreen_json = prescreen_json
        self._remaining_failures = fail_vision_times
        self._model = model
        self._latency = latency_ms
        self.calls: list[str] = []

    def chat_text(self, prompt: str, *, model: str | None = None, json_mode: bool = False, **_: object) -> LLMResult:
        self.calls.append("text")
        return LLMResult(
            text='{"ok": true}',
            model=model or self._model,
            latency_ms=self._latency,
            prompt_tokens=10,
            completion_tokens=5,
            json_mode=json_mode,
        )

    def chat_vision(
        self,
        image: bytes,
        prompt: str,
        *,
        model: str | None = None,
        json_mode: bool = False,
        **_: object,
    ) -> LLMResult:
        self.calls.append("vision")
        if self._remaining_failures > 0:
            self._remaining_failures -= 1
            raise MaasError("mock: upstream timeout", status_code=504)
        if '"dimensions"' in prompt:
            text = json.dumps({"groups": [], "dimensions": {
                name: {"status": "not_visible"}
                for name in ("people", "equipment", "materials", "environment")
            }})
        elif "第二轮：将已观察到的对象" in prompt:
            text = '{"groups":[]}'
        elif '"judgments"' in prompt:
            codes, _ = json.JSONDecoder().raw_decode(prompt.split("待筛查编号及判据：", 1)[1])
            text = json.dumps({"judgments": [], "not_applicable": list(codes)})
        elif '"findings"' in prompt:
            findings = []
            if prompt.startswith("独立检查整张输入图") and "用户只指定" not in prompt:
                findings = [{
                    "title": "通道受阻（演示结果）", "evidence": "演示结果：通道前堆放纸箱",
                    "confidence": 0.91, "bbox": [600, 200, 900, 900],
                }]
            text = json.dumps({"findings": findings}, ensure_ascii=False)
        elif "这一小块里" in prompt:
            text = self._verify_json
        elif "只判断一个检查项" in prompt:
            text = self._sub_item_json
        else:
            text = self._vision_json
        return LLMResult(
            text=text,
            model=model or self._model,
            latency_ms=self._latency,
            prompt_tokens=1000,
            completion_tokens=200,
            json_mode=json_mode,
        )


__all__ = [
    "DEFAULT_PRESCREEN_JSON",
    "DEFAULT_SUB_ITEM_JSON",
    "DEFAULT_VERIFY_JSON",
    "DEFAULT_VISION_JSON",
    "MockClient",
]
