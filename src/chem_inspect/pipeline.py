"""单帧判定流水线（核心业务）。

`judge_frame()` 是**纯业务函数**：输入图像字节 + 帧引用 + 点位上下文，输出 `HazardEvent`。
不读数据库、不依赖 FastAPI —— 这样才能：
- 用 Mock 客户端做单测
- 后期原样搬到阿里云 FC（handler 只包一层）
- 断网时由上层决定降级策略

流程：预处理 → 提示词 → 千炼 VL → 契约校验（失败重试 1 次）→ 规则裁决 → 证据裁剪 → 组装事件
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from . import imaging
from .check_items import (
    PilotCheckItems,
    SubItemSpec,
    build_prescreen_prompt,
    build_sub_item_prompt,
)
from .contracts import (
    Detection,
    EngineInfo,
    FrameRef,
    HazardEvent,
    NetworkMode,
    PrescreenOutput,
    SubItemVerdict,
    UsageInfo,
    Verdict,
    VLJudgeOutput,
    new_event_id,
)
from .llm.base import LLMClient
from .llm.maas import MaasError
from .meter import (
    METER_PROMPT,
    OCR_PROMPT_VERSION,
    MeterConfig,
    MeterDecision,
    evaluate,
    parse_meter_output,
)
from .prompt import PROMPT_VERSION, build_judge_prompt, vl_categories
from .roi import RoiConfig, crop_roi, map_norm_bbox
from .rules import RuleSet, decide, decide_sub_item, sop_ref_map
from .storage import LocalBlobStore
from .verify import verify_bbox

RETRY_HINT = "\n\n注意：只输出 JSON 本体，不要 markdown、不要任何解释。"


@dataclass
class JudgeOutcome:
    event: HazardEvent
    raw_text: str = ""
    ok: bool = True
    error: str | None = None


def _strip_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        t = "\n".join(lines).strip()
    return t


def parse_judge_output(text: str) -> VLJudgeOutput:
    """严格解析模型输出；解析不出就抛异常，由上层降级为人工复核。"""
    data = json.loads(_strip_fence(text))
    return VLJudgeOutput.model_validate(data)


def parse_sub_item_output(text: str) -> SubItemVerdict:
    """严格解析 45 项单子项输出；字段不符直接降级，不猜测。"""
    data = json.loads(_strip_fence(text))
    return SubItemVerdict.model_validate(data)


def _save_evidence(
    store: LocalBlobStore,
    frame_ref: FrameRef,
    event_id: str,
    work: Any,
    work_bytes: bytes,
    bbox_px: list[float] | None,
    min_side: int,
) -> str:
    """证据图：优先裁剪，裁剪太小或无框则退化为整图（保证永不为空）。"""
    if bbox_px:
        crop = imaging.crop_evidence(work, bbox_px)
        if crop is not None and min(crop.size) >= min_side:
            return store.save_bytes(
                frame_ref.task_id,
                f"{event_id}_crop.jpg",
                imaging.to_jpeg(crop),
                sub="crops",
            )
    return store.save_bytes(
        frame_ref.task_id, f"{event_id}_full.jpg", work_bytes, sub="crops"
    )


class TraceList(list):
    """运行链路容器：每追加一步就回调一次，供前端"边跑边看"。"""

    def __init__(self, on_change: Any = None) -> None:
        super().__init__()
        self._on_change = on_change

    def append(self, item: Any) -> None:  # type: ignore[override]
        super().append(item)
        if self._on_change is not None:
            try:
                self._on_change(list(self))
            except Exception as exc:  # noqa: BLE001 - 回调失败不能影响判定
                logging.getLogger("chem_inspect.pipeline").warning("trace 回调失败：%s", exc)


def _trace(log: list[dict[str, Any]] | None, step: str, **fields: Any) -> None:
    """把一步写进运行链路（trace）。log 为 None 时零开销。"""
    if log is None:
        return
    log.append({"step": step, **fields})


def _quality_outcome(
    *,
    frame_ref: FrameRef,
    store: LocalBlobStore,
    rules: RuleSet,
    model: str,
    network_mode: NetworkMode,
    prompt_version: str,
    quality: imaging.QualityReport,
    work: Any,
    work_bytes: bytes,
) -> JudgeOutcome:
    """质量门禁不通过：直接「需重拍」，不调用模型。

    这样做的理由（实测）：模糊/过暗的图会让模型给出高置信度结论，
    属于最危险的一类误报；宁可让现场重拍，也不要让它进隐患表。
    """
    event_id = new_event_id()
    evidence = store.save_bytes(
        frame_ref.task_id, f"{event_id}_full.jpg", work_bytes, sub="crops"
    )
    reason = "图像质量不合格：" + "；".join(quality.reasons) + "。请重拍后重新上传"
    verdict = Verdict(
        is_hazard=False,
        confidence=0.0,
        reason=reason,
        evidence_crop_uri=evidence,
        need_manual_review=True,
        check_item_name="图像质量门禁",
        detection_mode="quality_gate",
    )
    event = HazardEvent(
        event_id=event_id,
        frame_ref=frame_ref,
        verdict=verdict,
        engine=EngineInfo(
            model_id=model,
            prompt_version=prompt_version,
            rule_version=rules.version,
            degraded=True,
            network_mode=network_mode,
        ),
        usage=UsageInfo(latency_ms=0),
    )
    return JudgeOutcome(event=event, raw_text="", ok=False, error=reason)


def _meter_outcome(
    *,
    image_bytes: bytes,
    frame_ref: FrameRef,
    store: LocalBlobStore,
    rules: RuleSet,
    client: LLMClient,
    model: str,
    meter: MeterConfig,
    network_mode: NetworkMode,
    trace_sink: list[dict[str, Any]] | None = None,
) -> JudgeOutcome:
    """OCR 读表事件。模型只读数，超限由量程表判定（无表即转人工）。"""
    event_id = new_event_id()
    rng = meter.lookup(frame_ref.point_id)
    img = imaging.load_image(image_bytes)
    work = imaging.resize_long_side(img, meter.long_side)
    work_bytes = imaging.to_jpeg(work)
    evidence = store.save_bytes(
        frame_ref.task_id,
        f"{event_id}_full.jpg",
        imaging.to_jpeg(imaging.resize_long_side(img, imaging.DEFAULT_LONG_SIDE)),
        sub="crops",
    )

    reading = None
    failure: str | None = None
    res = None
    try:
        res = client.chat_vision(work_bytes, METER_PROMPT, model=model, json_mode=True)
        reading = parse_meter_output(res.text)
    except Exception as exc:  # noqa: BLE001 - 读表失败降级，不拖垮整帧
        failure = f"读表失败：{exc}"

    if reading is None:
        decision = MeterDecision(
            is_hazard=False,
            reason=f"读表不可用（{failure}），请人工抄录表盘",
            need_review=True,
            unknown_range=True,
        )
    else:
        decision = evaluate(reading, rng, min_confidence=meter.min_confidence)

    _trace(
        trace_sink,
        "meter",
        model=meter.ocr_model,
        reading=reading.model_dump() if reading else None,
        latency_ms=res.latency_ms if res else 0,
        decision={
            "is_hazard": decision.is_hazard,
            "need_review": decision.need_review,
            "unknown_range": decision.unknown_range,
            "reason": (decision.reason or "")[:300],
        },
        range={
            "unit": rng.unit,
            "normal_min": rng.normal_min,
            "normal_max": rng.normal_max,
            "min": rng.min_value,
            "max": rng.max_value,
        }
        if rng
        else None,
    )

    level = rules.level_for("HZ-03")
    verdict = Verdict(
        is_hazard=decision.is_hazard,
        hazard_type="HZ-03" if decision.is_hazard else None,
        level=level if decision.is_hazard else None,
        confidence=reading.confidence if reading else 0.0,
        reason=decision.reason,
        evidence_crop_uri=evidence,
        need_manual_review=decision.need_review,
        other_observations=(
            f"表计读数：{reading.raw_text}（{reading.value} {reading.unit or ''}）".strip()
            if reading
            else ""
        ),
        detection_mode="ocr",
    )
    event = HazardEvent(
        event_id=event_id,
        frame_ref=frame_ref,
        verdict=verdict,
        engine=EngineInfo(
            model_id=res.model if res and res.model else model,
            prompt_version=OCR_PROMPT_VERSION,
            rule_version=rules.version,
            degraded=failure is not None,
            network_mode=network_mode,
        ),
        usage=UsageInfo(
            prompt_tokens=res.prompt_tokens if res else 0,
            completion_tokens=res.completion_tokens if res else 0,
            latency_ms=res.latency_ms if res else 0,
        ),
    )
    return JudgeOutcome(
        event=event,
        raw_text=res.text if res else "",
        ok=failure is None,
        error=failure,
    )


def judge_frame(
    image_bytes: bytes,
    *,
    frame_ref: FrameRef,
    point: dict[str, Any] | None,
    client: LLMClient,
    rules: RuleSet,
    taxonomy: dict[str, Any],
    store: LocalBlobStore,
    model: str,
    network_mode: NetworkMode = NetworkMode.ONLINE,
    long_side: int = imaging.DEFAULT_LONG_SIDE,
    quality_gate: bool = False,
) -> JudgeOutcome:
    prepared = imaging.preprocess(image_bytes, long_side=long_side)
    work = prepared.work
    work_bytes = prepared.work_bytes

    if quality_gate and not prepared.quality.ok:
        return _quality_outcome(
            frame_ref=frame_ref,
            store=store,
            rules=rules,
            model=model,
            network_mode=network_mode,
            prompt_version=PROMPT_VERSION,
            quality=prepared.quality,
            work=work,
            work_bytes=work_bytes,
        )

    prompt = build_judge_prompt(vl_categories(taxonomy), point=point)
    refs, names = sop_ref_map(taxonomy)
    event_id = new_event_id()

    res = None
    failure: str | None = None
    try:
        res = client.chat_vision(work_bytes, prompt, model=model, json_mode=True)
    except MaasError as exc:
        failure = f"模型调用失败：{exc}"

    parsed: VLJudgeOutput | None = None
    if res is not None:
        try:
            parsed = parse_judge_output(res.text)
        except (json.JSONDecodeError, ValidationError) as exc:
            failure = f"输出解析失败：{exc}"
            try:
                retry = client.chat_vision(
                    work_bytes, prompt + RETRY_HINT, model=model, json_mode=True
                )
            except MaasError as exc2:
                failure = f"重试仍失败：{exc2}"
            else:
                res = retry
                try:
                    parsed = parse_judge_output(retry.text)
                    failure = None
                except (json.JSONDecodeError, ValidationError) as exc3:
                    failure = f"重试后仍无法解析：{exc3}"

    if res is None or parsed is None:
        evidence = _save_evidence(store, frame_ref, event_id, work, work_bytes, None, 0)
        verdict = Verdict(
            is_hazard=False,
            confidence=0.0,
            reason=f"AI 服务不可用（{failure}），请人工判定",
            evidence_crop_uri=evidence,
            need_manual_review=True,
        )
        event = HazardEvent(
            event_id=event_id,
            frame_ref=frame_ref,
            verdict=verdict,
            engine=EngineInfo(
                model_id=model,
                prompt_version=PROMPT_VERSION,
                rule_version=rules.version,
                degraded=True,
                network_mode=network_mode,
            ),
            usage=UsageInfo(latency_ms=res.latency_ms if res else 0),
        )
        return JudgeOutcome(event=event, raw_text=res.text if res else "", ok=False, error=failure)

    decision = decide(
        rules, parsed.detections, parsed.other_observations, sop_refs=refs, names=names
    )

    bbox_px: list[float] | None = None
    if decision.hazard_type:
        for det in parsed.detections:
            if det.present and det.hazard_type == decision.hazard_type and det.bbox:
                bbox_px = Detection(
                    hazard_type=det.hazard_type,
                    score=det.confidence,
                    bbox=det.bbox,
                    bbox_space="norm1000",
                ).to_pixel_bbox(*work.size)
                break

    evidence_uri = _save_evidence(
        store, frame_ref, event_id, work, work_bytes, bbox_px, rules.crop_min_side_px
    )

    detections = [
        Detection(
            hazard_type=det.hazard_type,
            score=det.confidence,
            bbox=det.bbox,
            source="vl",
            bbox_space="norm1000",
        )
        for det in parsed.detections
        if det.present
    ]

    verdict = Verdict(
        is_hazard=decision.is_hazard,
        hazard_type=decision.hazard_type,
        level=decision.level,
        confidence=decision.confidence,
        reason=decision.reason,
        sop_ref=decision.sop_ref,
        action=decision.action,
        evidence_crop_uri=evidence_uri,
        need_manual_review=decision.need_manual_review,
        other_observations=parsed.other_observations,
    )
    event = HazardEvent(
        event_id=event_id,
        frame_ref=frame_ref,
        verdict=verdict,
        engine=EngineInfo(
            model_id=res.model or model,
            prompt_version=PROMPT_VERSION,
            rule_version=rules.version,
            degraded=False,
            network_mode=network_mode,
        ),
        detections=detections,
        usage=UsageInfo(
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            latency_ms=res.latency_ms,
        ),
    )
    return JudgeOutcome(event=event, raw_text=res.text, ok=True)


def parse_prescreen_output(text: str) -> PrescreenOutput:
    """解析预筛输出；结构不符按失败处理（上层退回全量判定）。"""
    data = json.loads(_strip_fence(text))
    return PrescreenOutput.model_validate(data)


def _bbox_iou(a: list[float], b: list[float]) -> float:
    """0~1000 相对坐标下的 IoU。"""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _first_bbox(outcome: JudgeOutcome) -> list[float] | None:
    for det in outcome.event.detections:
        if det.bbox:
            return det.bbox
    return None


def _bbox_containment(a: list[float], b: list[float]) -> float:
    """交集占较小框面积的比例（0~1）。用来兜住「大框套小框」。"""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    small = min(area_a, area_b)
    return inter / small if small > 0 else 0.0


def arbitrate_outcomes(
    outcomes: list[JudgeOutcome],
    *,
    iou_threshold: float = 0.5,
    contain_threshold: float = 0.7,
) -> list[JudgeOutcome]:
    """同一处缺陷被多个子项同时判为隐患时，只保留最可信的一条。

    背景：每个子项单独提问，模型会倾向"在这张图里找到本项缺陷"，于是同一处锈蚀
    可能同时命中「6.11 法兰螺栓锈蚀」和「6.9 密封面介质痕迹」，甚至错记到大类下。

    判重双判据（任一满足即视为同一处）：
    - IoU ≥ iou_threshold：两框大小相近、基本重合；
    - 包含度 ≥ contain_threshold：小框大部分落在对方框内（整片法兰 vs 单颗螺母）。
    只留置信最高者，其余降级为「重复判定」并强制人工复核（不静默丢弃）。
    """
    hazards = [
        o for o in outcomes if o.ok and o.event.verdict.is_hazard
    ]
    hazards.sort(key=lambda o: o.event.verdict.confidence, reverse=True)
    kept: list[JudgeOutcome] = []
    for outcome in hazards:
        box = _first_bbox(outcome)
        twin = None
        if box is not None:
            for other in kept:
                other_box = _first_bbox(other)
                if other_box is None:
                    continue
                same_spot = _bbox_iou(box, other_box) >= iou_threshold
                if not same_spot and contain_threshold > 0:
                    same_spot = _bbox_containment(box, other_box) >= contain_threshold
                if same_spot:
                    twin = other
                    break
        if twin is None:
            kept.append(outcome)
            continue
        verdict = outcome.event.verdict
        merged = verdict.model_copy(
            update={
                "is_hazard": False,
                "hazard_type": None,
                "level": None,
                "need_manual_review": True,
                "reason": (
                    f"[重复判定·已并入 {twin.event.verdict.sub_item_code} "
                    f"{twin.event.verdict.check_item_name}] {verdict.reason}"
                )[:500],
            }
        )
        outcome.event = outcome.event.model_copy(update={"verdict": merged})
    return outcomes


def _prescreen_outcome(
    *,
    frame_ref: FrameRef,
    store: LocalBlobStore,
    rules: RuleSet,
    model: str,
    network_mode: NetworkMode,
    prompt_version: str,
    work: Any,
    work_bytes: bytes,
    anchors: tuple[tuple[str, str], ...],
) -> JudgeOutcome:
    """画面里没有任何已启用大类的设备：不出隐患，转人工确认点位是否匹配。"""
    event_id = new_event_id()
    evidence = _save_evidence(
        store, frame_ref, event_id, work, work_bytes, None, rules.crop_min_side_px
    )
    names = "、".join(f"{code} {anchor}" for code, anchor in anchors)
    verdict = Verdict(
        is_hazard=False,
        confidence=0.0,
        reason=(
            f"[预筛] 画面中未出现已启用检查项的设备（{names}），"
            "本帧没有可判对象，请确认点位与拍摄内容是否匹配"
        ),
        evidence_crop_uri=evidence,
        need_manual_review=True,
    )
    event = HazardEvent(
        event_id=event_id,
        frame_ref=frame_ref,
        verdict=verdict,
        engine=EngineInfo(
            model_id=model,
            prompt_version=prompt_version,
            rule_version=rules.version,
            degraded=False,
            network_mode=network_mode,
        ),
        usage=UsageInfo(latency_ms=0),
    )
    return JudgeOutcome(event=event, raw_text="", ok=True)


def _other_outcome(
    *,
    desc: str,
    frame_ref: FrameRef,
    store: LocalBlobStore,
    rules: RuleSet,
    model: str,
    network_mode: NetworkMode,
    prompt_version: str,
    work: Any,
    work_bytes: bytes,
) -> JudgeOutcome:
    """清单外：画面里有明细患，但不属于任何启用大类 → 出一条转人工事件。

    45 项清单外的内容（电缆桥架、消防沙池、气瓶、叉车…）以前会被静默跳过，
    预筛的 other 通道把它捞回来，宁多一条待复核，也不漏成「正常」。
    """
    event_id = new_event_id()
    evidence = _save_evidence(
        store, frame_ref, event_id, work, work_bytes, None, rules.crop_min_side_px
    )
    verdict = Verdict(
        is_hazard=False,
        confidence=0.0,
        reason=(
            f"[清单外·待归类] 画面中存在不属于已启用检查项的隐患：{desc}"
            "（未纳入 45 项判定，请人工确认后补录检查项）"
        )[:500],
        evidence_crop_uri=evidence,
        need_manual_review=True,
    )
    event = HazardEvent(
        event_id=event_id,
        frame_ref=frame_ref,
        verdict=verdict,
        engine=EngineInfo(
            model_id=model,
            prompt_version=prompt_version,
            rule_version=rules.version,
            degraded=False,
            network_mode=network_mode,
        ),
        usage=UsageInfo(latency_ms=0),
    )
    return JudgeOutcome(event=event, raw_text=desc, ok=True)


def judge_frame_multi(
    image_bytes: bytes,
    *,
    frame_ref: FrameRef,
    point: dict[str, Any] | None,
    client: LLMClient,
    rules: RuleSet,
    taxonomy: dict[str, Any],
    store: LocalBlobStore,
    model: str,
    check_items: PilotCheckItems | None = None,
    network_mode: NetworkMode = NetworkMode.ONLINE,
    long_side: int = imaging.DEFAULT_LONG_SIDE,
    quality_gate: bool = False,
    roi: RoiConfig | None = None,
    meter: MeterConfig | None = None,
    verify_model: str | None = None,
    trace_sink: list[dict[str, Any]] | None = None,
) -> list[JudgeOutcome]:
    """一帧多事件判定。

    - 没有启用 45 项试点时，原样走旧 ``judge_frame``（向后兼容）。
    - 启用时，每个试点子项独立调用一次模型，独立产出一条事件；
      失败/不可判定也保留事件并强制人工复核，不静默丢失。
    - ``quality_gate=True`` 时先过质量门禁：不合格直接「需重拍」，一次模型都不调。
    - 分辨率按子项观察条件分档：任一子项要求近景细节（丝扣/铭牌/表盘）→ 1600。
    - ``roi`` 命中时：从**原图**裁出该区域放大后再判，bbox 映射回整图坐标。
    - ``meter`` 命中（该点位配了量程）时，额外跑一次 OCR 读数并追加事件，
      超限判定由量程表完成；没配量程则只给读数 + 人工。
    - ``verify_model`` 非空时，对**已判隐患且有 bbox** 的子项做一次换模型复核：
      不通过 → 降级为不判隐患 + 强制人工；不可用 → 保留原结论但标记人工。
    """
    if check_items is None or not check_items.specs:
        outcomes = [
            judge_frame(
                image_bytes,
                frame_ref=frame_ref,
                point=point,
                client=client,
                rules=rules,
                taxonomy=taxonomy,
                store=store,
                model=model,
                network_mode=network_mode,
                long_side=long_side,
                quality_gate=quality_gate,
            )
        ]
        if meter is not None and meter.lookup(frame_ref.point_id) is not None:
            _trace(trace_sink, "meter", enabled=True, model=meter.ocr_model)
            outcomes.append(
                _meter_outcome(
                    image_bytes=image_bytes,
                    frame_ref=frame_ref,
                    store=store,
                    rules=rules,
                    client=client,
                    model=meter.ocr_model,
                    meter=meter,
                    network_mode=network_mode,
                    trace_sink=trace_sink,
                )
            )
        return outcomes

    observation = " ".join(spec.observation for spec in check_items.specs)
    prepared = imaging.preprocess(
        image_bytes,
        long_side=imaging.choose_long_side(observation, configured=long_side),
        observation=observation,
    )
    work = prepared.work
    work_bytes = prepared.work_bytes

    _trace(
        trace_sink,
        "preprocess",
        input_size=[prepared.original.size[0], prepared.original.size[1]],
        long_side=prepared.long_side,
        work_size=[work.size[0], work.size[1]],
        quality=prepared.quality.as_dict(),
    )

    if quality_gate and not prepared.quality.ok:
        _trace(
            trace_sink,
            "quality_gate",
            passed=False,
            reasons=list(prepared.quality.reasons),
            model_calls=0,
        )
        return [
            _quality_outcome(
                frame_ref=frame_ref,
                store=store,
                rules=rules,
                model=model,
                network_mode=network_mode,
                prompt_version=check_items.prompt_version,
                quality=prepared.quality,
                work=work,
                work_bytes=work_bytes,
            )
        ]

    original = prepared.original
    roi_cache: dict[tuple[float, float, float, float, int], tuple[bytes, tuple[int, int, int, int]]] = {}

    # ── 预筛：先问"图里有没有这类设备"，只对真的出现的大类跑子项 ──
    # 不做这一步时，9 个子项各自都会倾向"在这张图里找到本项缺陷"，
    # 结果是同一处缺陷被两个子项同时报出，甚至归到画面里根本没有的大类下。
    specs: list[SubItemSpec] = list(check_items.specs)
    extra_outcomes: list[JudgeOutcome] = []
    if check_items.prescreen and len(check_items.prescreen_anchors) > 1 and specs:
        prompt = build_prescreen_prompt(check_items.prescreen_anchors)
        prescreen_ok = False
        present_codes: set[str] = set()
        prescreen_error = ""
        res = None
        try:
            res = client.chat_vision(work_bytes, prompt, model=model, json_mode=True)
            parsed_prescreen = parse_prescreen_output(res.text)
            if not parsed_prescreen.items:
                raise ValueError("预筛输出缺少 items，不能当作「无目标」")
        except Exception as exc:  # noqa: BLE001 - 预筛失败退回全量，不阻断判定
            prescreen_error = f"{type(exc).__name__}: {exc}"
        else:
            prescreen_ok = True
            present_codes = {i.code for i in parsed_prescreen.items if i.present}
            _trace(
                trace_sink,
                "prescreen",
                ok=True,
                model=res.model or model,
                latency_ms=res.latency_ms,
                prompt=prompt[:1600],
                response=res.text[:2000],
                items=[
                    {"code": i.code, "present": i.present, "reason": i.reason[:120]}
                    for i in parsed_prescreen.items
                ],
                kept=sorted(present_codes),
                skipped=sorted(
                    {s.item_code for s in specs} - present_codes
                ),
            )
            other_out: JudgeOutcome | None = None
            if parsed_prescreen.other_present and parsed_prescreen.other_desc.strip():
                other_out = _other_outcome(
                    desc=parsed_prescreen.other_desc.strip(),
                    frame_ref=frame_ref,
                    store=store,
                    rules=rules,
                    model=res.model or model,
                    network_mode=network_mode,
                    prompt_version=check_items.prompt_version,
                    work=work,
                    work_bytes=work_bytes,
                )
                _trace(
                    trace_sink,
                    "prescreen_other",
                    desc=parsed_prescreen.other_desc.strip()[:200],
                )
            if present_codes:
                specs = [s for s in specs if s.item_code in present_codes]
                if other_out is not None:
                    extra_outcomes.append(other_out)
            else:
                # 没有清单内设备：若预筛报了清单外隐患，就以它为主结论（否则会被
                # 「无判定对象」覆盖，等于把超纲内容丢掉）。
                if other_out is not None:
                    _trace(
                        trace_sink,
                        "prescreen_skip",
                        reason="画面里没有清单内大类的设备，仅保留「清单外」结论",
                    )
                    return [other_out]
                _trace(
                    trace_sink,
                    "prescreen_skip",
                    reason="画面中没有已启用大类的设备，跳过全部子项调用",
                )
                return [
                    _prescreen_outcome(
                        frame_ref=frame_ref,
                        store=store,
                        rules=rules,
                        model=res.model or model,
                        network_mode=network_mode,
                        prompt_version=check_items.prompt_version,
                        work=work,
                        work_bytes=work_bytes,
                        anchors=check_items.prescreen_anchors,
                    )
                ]
        if not prescreen_ok:
            _trace(
                trace_sink, "prescreen", ok=False, error=prescreen_error[:500],
                model=model, prompt=prompt[:1600], response=res.text[:2000] if res else "",
            )

    _trace(
        trace_sink,
        "dispatch",
        sub_items=[spec.sub_code for spec in specs],
        prompt_version=check_items.prompt_version,
        concurrency=check_items.concurrency,
        max_calls=check_items.max_calls_per_frame,
        verify_model=verify_model,
    )

    def spec_payload(
        spec: SubItemSpec,
    ) -> tuple[bytes, tuple[int, int, int, int] | None]:
        """返回 (送模型的字节, ROI 在原图中的矩形)。未命中 ROI 时用整帧工作图。"""
        box = (
            roi.lookup(frame_ref.point_id, spec.item_code, spec.sub_code)
            if roi is not None
            else None
        )
        if box is None:
            return work_bytes, None
        target = imaging.choose_long_side(spec.observation, configured=long_side)
        key = (box.x1, box.y1, box.x2, box.y2, target)
        cached = roi_cache.get(key)
        if cached is not None:
            return cached
        crop, rect = crop_roi(
            original, box, min_side=roi.min_side, max_scale=roi.max_scale
        )
        payload = imaging.to_jpeg(imaging.resize_long_side(crop, target))
        roi_cache[key] = (payload, rect)
        return payload, rect

    def run_one(spec: SubItemSpec) -> JudgeOutcome:
        event_id = new_event_id()
        prompt = build_sub_item_prompt(
            spec, point, version=check_items.prompt_version
        )
        spec_bytes, roi_rect = spec_payload(spec)
        if roi_rect is not None:
            _trace(trace_sink, "roi", sub=spec.sub_code, rect=list(roi_rect))
        evidence_img = original if roi_rect is not None else work
        res = None
        parsed: SubItemVerdict | None = None
        failure: str | None = None

        try:
            res = client.chat_vision(spec_bytes, prompt, model=model, json_mode=True)
        except Exception as exc:  # noqa: BLE001 - 单子项失败降级，不拖垮整帧
            failure = f"模型调用失败：{exc}"

        if res is not None:
            try:
                parsed = parse_sub_item_output(res.text)
            except (json.JSONDecodeError, ValidationError) as exc:
                failure = f"输出解析失败：{exc}"
                try:
                    retry = client.chat_vision(
                        spec_bytes, prompt + RETRY_HINT, model=model, json_mode=True
                    )
                except Exception as exc2:  # noqa: BLE001
                    failure = f"重试仍失败：{exc2}"
                else:
                    res = retry
                    try:
                        parsed = parse_sub_item_output(retry.text)
                        failure = None
                    except (json.JSONDecodeError, ValidationError) as exc3:
                        failure = f"重试后仍无法解析：{exc3}"

        if res is None or parsed is None:
            _trace(
                trace_sink, "judge_error", sub=spec.sub_code, name=spec.sub_name,
                model=model, error=(failure or "")[:500], prompt=prompt[:1600],
                response=res.text[:2000] if res else "",
            )
            evidence = _save_evidence(
                store, frame_ref, event_id, evidence_img, spec_bytes, None, 0
            )
            verdict = Verdict(
                is_hazard=False,
                confidence=0.0,
                reason=f"AI 服务不可用（{failure}），请人工判定",
                evidence_crop_uri=evidence,
                need_manual_review=True,
                check_item_code=spec.item_code,
                sub_item_code=spec.sub_code,
                check_item_name=f"{spec.item_name}/{spec.sub_name}",
                detection_mode=spec.detection_mode,
            )
            event = HazardEvent(
                event_id=event_id,
                frame_ref=frame_ref,
                verdict=verdict,
                engine=EngineInfo(
                    model_id=model,
                    prompt_version=check_items.prompt_version,
                    rule_version=rules.version,
                    degraded=True,
                    network_mode=network_mode,
                ),
                usage=UsageInfo(latency_ms=res.latency_ms if res else 0),
            )
            return JudgeOutcome(
                event=event,
                raw_text=res.text if res else "",
                ok=False,
                error=failure,
            )

        decision = decide_sub_item(
            rules,
            parsed,
            item_code=spec.item_code,
            item_name=spec.item_name,
            sub_code=spec.sub_code,
            sub_name=spec.sub_name,
            detection_mode=spec.detection_mode,
        )

        bbox_norm: list[float] | None = parsed.bbox
        if roi_rect is not None and parsed.bbox:
            bbox_norm = map_norm_bbox(parsed.bbox, roi_rect, original.size)

        _trace(
            trace_sink,
            "judge",
            sub=spec.sub_code,
            name=spec.sub_name,
            item=spec.item_code,
            model=res.model or model,
            prompt=(prompt or "")[:1600],
            response=(res.text or "")[:2000],
            latency_ms=res.latency_ms,
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            decision={
                "is_hazard": decision.is_hazard,
                "confidence": decision.confidence,
                "level": decision.level,
                "need_review": decision.need_manual_review,
                "reason": (decision.reason or "")[:300],
            },
            bbox=bbox_norm,
        )

        bbox_px: list[float] | None = None
        if parsed.present and bbox_norm:
            bbox_px = Detection(
                hazard_type=f"{spec.item_code}/{spec.sub_code}",
                score=parsed.confidence,
                bbox=bbox_norm,
                bbox_space="norm1000",
            ).to_pixel_bbox(*evidence_img.size)

        evidence_uri = _save_evidence(
            store,
            frame_ref,
            event_id,
            evidence_img,
            spec_bytes,
            bbox_px,
            rules.crop_min_side_px,
        )

        detections = []
        if parsed.present:
            detections.append(
                Detection(
                    hazard_type=f"{spec.item_code}/{spec.sub_code}",
                    score=parsed.confidence,
                    bbox=bbox_norm,
                    source="vl",
                    bbox_space="norm1000",
                )
            )

        verdict_is_hazard = decision.is_hazard
        verdict_reason = decision.reason
        verdict_conf = decision.confidence
        verdict_review = decision.need_manual_review
        verify_note = ""

        if verify_model and decision.is_hazard and bbox_norm:
            vr = verify_bbox(
                image_bytes,
                bbox_norm,
                client=client,
                model=verify_model,
                name=spec.sub_name,
                criteria=spec.criteria,
                boundary=spec.boundary,
            )
            _trace(
                trace_sink,
                "verify",
                sub=spec.sub_code,
                model=verify_model,
                available=vr.available,
                confirmed=vr.confirmed,
                confidence=vr.confidence,
                reason=(vr.reason or "")[:300],
            )
            if not vr.available:
                verdict_review = True
                verify_note = "；二次确认不可用，转人工复核"
            elif not vr.confirmed:
                verdict_is_hazard = False
                verdict_conf = min(verdict_conf, vr.confidence)
                verdict_review = True
                verdict_reason = f"[二次确认未通过] {verdict_reason}；复核意见：{vr.reason}"
            else:
                verify_note = f"；二次确认通过（{vr.confidence:.2f}）"

        verdict = Verdict(
            is_hazard=verdict_is_hazard,
            hazard_type=decision.hazard_type,
            level=decision.level if verdict_is_hazard else None,
            confidence=verdict_conf,
            reason=f"{verdict_reason}{verify_note}",
            sop_ref=decision.sop_ref,
            action=decision.action,
            evidence_crop_uri=evidence_uri,
            need_manual_review=verdict_review,
            check_item_code=decision.check_item_code,
            sub_item_code=decision.sub_item_code,
            check_item_name=decision.check_item_name,
            detection_mode=decision.detection_mode,
        )
        event = HazardEvent(
            event_id=event_id,
            frame_ref=frame_ref,
            verdict=verdict,
            engine=EngineInfo(
                model_id=res.model or model,
                prompt_version=check_items.prompt_version,
                rule_version=rules.version,
                degraded=False,
                network_mode=network_mode,
            ),
            detections=detections,
            usage=UsageInfo(
                prompt_tokens=res.prompt_tokens,
                completion_tokens=res.completion_tokens,
                latency_ms=res.latency_ms,
            ),
        )
        return JudgeOutcome(event=event, raw_text=res.text, ok=True)

    with ThreadPoolExecutor(max_workers=check_items.concurrency) as pool:
        outcomes = list(pool.map(run_one, specs))
    # 仲裁：同一处缺陷被多个子项同时判为隐患时，只保留最可信的一条
    before = sum(1 for o in outcomes if o.ok and o.event.verdict.is_hazard)
    arbitrate_outcomes(
        outcomes,
        iou_threshold=check_items.dedupe_iou,
        contain_threshold=check_items.dedupe_contain,
    )
    after = sum(1 for o in outcomes if o.ok and o.event.verdict.is_hazard)
    if before != after:
        _trace(
            trace_sink,
            "arbitrate",
            iou_threshold=check_items.dedupe_iou,
            contain_threshold=check_items.dedupe_contain,
            hazards_before=before,
            hazards_after=after,
            demoted=[
                o.event.verdict.sub_item_code
                for o in outcomes
                if o.event.verdict.reason.startswith("[重复判定")
            ],
        )
    if meter is not None and meter.lookup(frame_ref.point_id) is not None:
        outcomes.append(
            _meter_outcome(
                image_bytes=image_bytes,
                frame_ref=frame_ref,
                store=store,
                rules=rules,
                client=client,
                model=meter.ocr_model,
                meter=meter,
                network_mode=network_mode,
                trace_sink=trace_sink,
            )
        )
    if extra_outcomes:
        outcomes.extend(extra_outcomes)
    return outcomes


__all__ = [
    "JudgeOutcome",
    "TraceList",
    "arbitrate_outcomes",
    "judge_frame",
    "judge_frame_multi",
    "parse_judge_output",
    "parse_prescreen_output",
    "parse_sub_item_output",
]

