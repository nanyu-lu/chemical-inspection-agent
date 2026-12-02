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
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import ValidationError

from . import imaging
from .catalog import (
    PERSON_VISIBLE,
    SCENE_REVIEW,
    CatalogScan,
    CatalogSelection,
    OpenInspection,
    prepare_text,
    valid_bbox,
)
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
    InspectionFinding,
    NetworkMode,
    PrescreenOutput,
    SubItemVerdict,
    UsageInfo,
    Verdict,
    VLJudgeOutput,
    new_event_id,
)
from .llm.base import LLMClient, LLMResult
from .llm.maas import MaasClient, MaasError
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
from .sample_library import image_signature, select_references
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
        self._lock = Lock()

    def append(self, item: Any) -> None:  # type: ignore[override]
        with self._lock:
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


def _same_issue(left: Verdict, right: Verdict) -> bool:
    if left.sub_item_code and right.sub_item_code:
        return (left.check_item_code, left.sub_item_code) == (right.check_item_code, right.sub_item_code)
    if left.check_item_code and right.check_item_code and left.check_item_code != right.check_item_code:
        return False
    left_name = (left.inspection.title if left.inspection else left.check_item_name or "").split("/")[-1].strip()
    right_name = (right.inspection.title if right.inspection else right.check_item_name or "").split("/")[-1].strip()
    if left_name and left_name == right_name:
        return True
    # Identical observations can identify the same finding across the open and catalog calls.
    left_evidence = (left.inspection.evidence if left.inspection else left.reason.split("：", 1)[-1]).strip("。 ")
    right_evidence = (right.inspection.evidence if right.inspection else right.reason.split("：", 1)[-1]).strip("。 ")
    return bool(left_evidence and left_evidence == right_evidence and
                left_name and right_name and (left_name in right_name or right_name in left_name))


def arbitrate_outcomes(
    outcomes: list[JudgeOutcome],
    *,
    iou_threshold: float = 0.5,
    contain_threshold: float = 0.7,
    prefer_catalog: bool = False,
) -> list[JudgeOutcome]:
    """只合并类型或观察一致且定位重合的发现，保留原记录供复核。"""
    hazards = [
        o for o in outcomes if o.ok and o.event.verdict.is_hazard
    ]
    hazards.sort(
        key=lambda outcome: (
            not outcome.event.verdict.inspection or bool(outcome.event.verdict.inspection.evidence),
            prefer_catalog and bool(outcome.event.verdict.sub_item_code),
            outcome.event.verdict.confidence,
        ),
        reverse=True,
    )
    kept: list[JudgeOutcome] = []
    for outcome in hazards:
        box = _first_bbox(outcome)
        twin = None
        if box is not None:
            for other in kept:
                if not _same_issue(outcome.event.verdict, other.event.verdict):
                    continue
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
        original = twin.event.verdict.inspection
        duplicate = verdict.inspection
        if original and duplicate and duplicate.evidence:
            original.focus |= duplicate.focus
            original.safety_facility |= duplicate.safety_facility
            original.severe |= duplicate.severe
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


CATALOG_BATCH_SIZE = 12


def _catalog_scan(client, image, model, specs, trace):
    groups = {spec.item_code: spec.item_name for spec in specs}
    prompt = (
        "先观察整图，列出所有可见且适用的设备或作业大类，再定位值得放大检查的对象。"
        + SCENE_REVIEW + PERSON_VISIBLE
        + "定位人员、管道连接点、其他设备、安全设施、物料和环境。人员位置框应包含头肩，也可额外框出"
        "看得到的全身、手部或危险作业区域。记录居中正对、清晰突出的用户可能关注区域 focus_regions。"
        "优先定位远处、小块和边缘对象；远景拥挤填 needs_tiles=true。"
        '只返回 JSON {"groups":["CI-xx"],"dimensions":{'
        '"people":{"status":"visible","observation":""},"equipment":{"status":"visible","observation":""},'
        '"materials":{"status":"not_visible","observation":""},"environment":{"status":"unclear","observation":""}},'
        '"focus_regions":[{"bbox":[x1,y1,x2,y2],"reason":""}],'
        '"text":[{"text":"原文","kind":"scene 或 overlay","bbox":[x1,y1,x2,y2]}],'
        '"objects":[{"kind":"person 或 pipe 或 equipment 或 material 或 environment 或 safety_facility",'
        '"group":"最相关的大类代码，目录外为空","bbox":[x1,y1,x2,y2]}],"needs_tiles":false}。'
        "坐标归一化到 0–1000。只有明确后加的水印或图注标为 overlay。"
        "目录类别可为空，只为有可见对象选择大类。\n"
        + json.dumps(groups, ensure_ascii=False)
    )
    try:
        result = client.chat_vision(image, prompt, model=model, json_mode=True)
        scan = CatalogScan.model_validate_json(_strip_fence(result.text))
    except Exception as exc:  # noqa: BLE001 - 目录路由失败时仍执行开放识别
        _trace(trace, "catalog", ok=False, error=str(exc)[:500])
        return (), image, "", CatalogScan(needs_tiles=True), False
    image, text = prepare_text(image, scan.text)
    _trace(trace, "catalog", ok=scan.dimensions is not None,
           groups=scan.groups, text_count=len(scan.text),
           dimensions=scan.dimensions.model_dump() if scan.dimensions else None,
           focus_regions=[region.model_dump() for region in scan.focus_regions if valid_bbox(region.bbox)],
           objects=[obj.model_dump() for obj in scan.objects], needs_tiles=scan.needs_tiles,
           prompt=prompt, response=result.text[:4000], latency_ms=result.latency_ms)
    matched = set(scan.groups) | {obj.group for obj in scan.objects if valid_bbox(obj.bbox)}
    candidates = [spec for spec in specs if spec.item_code in matched]
    return candidates, image, text, scan, scan.dimensions is not None


def _catalog_select(client, image, model, candidates, text, trace, conf_negative_min):
    """Screen every submitted code and retry only missing/ambiguous codes."""
    expected = {f"{spec.item_code}/{spec.sub_code}": spec for spec in candidates}
    pending = expected.copy()
    covered = {}
    judgments = {}
    results = []
    for _ in range(2):
        criteria = {
            code: list(dict.fromkeys(
                value for value in (spec.sub_name, spec.criteria, spec.boundary, spec.observation)
                if value
            ))
            for code, spec in pending.items()
        }
        prompt = (
            "逐条筛查本批次每一个子项，按照片中实际对象还原判据。每个 code 必须恰好出现一次，不能选报或跳过。"
            "存在设备且有足够证据排除该问题填 absent；无适用对象填 not_applicable。"
            "发现可见异常或对象适用但证据不足填 judgments；证据不足填 undecidable=true。"
            "异常标题只写图片中的具体部位和单一现象，不能照抄带多种情形的目录标题。"
            "evidence 写可见位置和物理现象。safety_facility 仅指异常就发生在安全设施本身；"
            "severe 仅在可见事实支持可能严重后果时为 true，不等于法定等级。"
            '只返回 JSON {"absent":["CI-xx/x.x"],"not_applicable":[],"judgments":['
            '{"code":"CI-xx/x.x","present":true,"confidence":0.8,"title":"具体异常",'
            '"evidence":"具体位置和可见现象","bbox":[x1,y1,x2,y2],"undecidable":false,'
            '"reason":"","safety_facility":false,"severe":false}]}。'
            "坐标基于待检图（0–1000）。无法由照片验证的现场条件不要猜测。\n待筛查编号及判据："
            + json.dumps(criteria, ensure_ascii=False) + text
        )
        sent = list(pending)
        result = None
        try:
            result = client.chat_vision(image, prompt, model=model, json_mode=True)
            results.append(result)
            batch = CatalogSelection.model_validate_json(_strip_fence(result.text))
            rows = {row.code: row for row in batch.judgments}
            counts = Counter(batch.absent + batch.not_applicable + [row.code for row in batch.judgments])
            statuses = dict.fromkeys(batch.absent, "absent") | dict.fromkeys(batch.not_applicable, "not_applicable")
            for code, row in rows.items():
                statuses[code] = (
                    "uncertain" if row.undecidable or row.present and not row.evidence.strip()
                    else "hazard" if row.present else "absent"
                )
                if not row.undecidable and not row.present and row.confidence < conf_negative_min:
                    statuses[code] = "uncertain"
            accepted = {code: statuses[code] for code in sent if counts[code] == 1}
            for code, status in accepted.items():
                spec = pending.pop(code)
                covered[code] = status
                if code in rows and status in {"hazard", "uncertain"}:
                    row = rows[code]
                    value = row.model_dump(exclude={"code"})
                    if status == "uncertain":
                        value.update(undecidable=True, reason=row.reason or "照片中缺少可核实的证据")
                    judgments[spec] = SubItemVerdict.model_validate(value)
            error = ""
            invalid = [code for code, count in counts.items() if code not in sent or count != 1]
        except Exception as exc:  # noqa: BLE001 - unresolved codes remain pending
            accepted, invalid, error = {}, [], str(exc)[:500]
        _trace(trace, "catalog_candidates", ok=not pending, codes=sent, checked=accepted,
               missing=list(pending), invalid=invalid, error=error,
               prompt=prompt, response=result.text[:4000] if result else "",
               latency_ms=result.latency_ms if result else None)
        if not pending:
            break
    result = replace(
        results[-1],
        prompt_tokens=sum(value.prompt_tokens for value in results),
        completion_tokens=sum(value.completion_tokens for value in results),
        latency_ms=sum(value.latency_ms for value in results),
    ) if results else None
    return judgments, covered, result

def _regional_views(prepared: imaging.Prepared, scan: CatalogScan):
    """Choose a bounded mix of local views from the full-resolution image."""
    width, height = prepared.original.size
    limit = 6
    regions = []
    # Round-robin keeps a row of people from consuming every slot on a mixed scene.
    kinds = ("person", "safety_facility", "pipe", "equipment", "material", "environment")
    remaining = {
        kind: iter(sorted(
            (obj for obj in scan.objects if obj.kind == kind and valid_bbox(obj.bbox)),
            key=lambda obj: (obj.bbox[2] - obj.bbox[0]) * (obj.bbox[3] - obj.bbox[1]),
        ))
        for kind in kinds
    }
    usable = sum(valid_bbox(obj.bbox) for obj in scan.objects)
    scan_tiles = max(width, height) > prepared.long_side * 1.25 and (
        scan.needs_tiles or usable == 0 or usable > limit
    )
    object_limit = limit - 4 if scan_tiles else limit
    while len(regions) < object_limit:
        consumed = False
        for kind in kinds:
            obj = next(remaining[kind], None)
            if obj is None:
                continue
            consumed = True
            x1, y1, x2, y2 = obj.bbox
            px, py = max(15, (x2 - x1) / 4), max(15, (y2 - y1) / 4)
            rect = (int(max(0, x1 - px) * width / 1000),
                    int(max(0, y1 - py) * height / 1000),
                    min(width, max(1, round((x2 + px) * width / 1000))),
                    min(height, max(1, round((y2 + py) * height / 1000))))
            if rect[2] > rect[0] and rect[3] > rect[1] and not any(
                old.kind == kind and _bbox_iou(list(rect), list(box)) >= 0.8
                for old, box in regions
            ):
                regions.append((obj, rect))
                if len(regions) == object_limit:
                    break
        if not consumed:
            break
    if scan_tiles:
        for top, bottom in ((0, (height * 55 + 99) // 100), (height * 45 // 100, height)):
            for left, right in ((0, (width * 55 + 99) // 100), (width * 45 // 100, width)):
                regions.append((None, (left, top, right, bottom)))
    return regions


def _inspection_notice(*, store, frame_ref, image, model, rules, network_mode,
                       details, reason, error=None):
    event_id = new_event_id()
    evidence = store.save_bytes(frame_ref.task_id, f"{event_id}_full.jpg", image, sub="crops")
    clear = details.origin == "clear"
    event = HazardEvent(
        event_id=event_id, frame_ref=frame_ref,
        verdict=Verdict(
            is_hazard=False, confidence=0, check_item_name="未见明显异常" if clear else "待核实",
            reason=reason, evidence_crop_uri=evidence, need_manual_review=not clear,
            inspection=details,
        ),
        engine=EngineInfo(
            model_id=model, prompt_version="catalog-v2", rule_version=rules.version,
            network_mode=network_mode, degraded=error is not None,
        ),
    )
    return JudgeOutcome(event=event, ok=error is None, error=error)


def _open_inspection(*, client, model, image, prepared, frame_ref, rules, store,
                     network_mode, trace, text, groups, matched_groups, region=None,
                     target=None, specs=()):
    identities = {f"{spec.item_code}/{spec.sub_code}": spec for spec in specs}
    route = "region" if region else "open"
    if region is None:
        task = "独立检查整张输入图，找出有明确可见证据的安全异常，包括目录外问题。" + SCENE_REVIEW
    else:
        task = "这是从原始照片裁出的局部图。坐标必须以此局部图为基准。"
        if target and target.kind == "person":
            task += "先确认人和头肩位置。" + PERSON_VISIBLE
        elif target and target.kind == "pipe":
            task += "先沿管道找连接点、法兰、阀门，再看螺栓、螺纹、密封面、跨接线和保温层。"
        elif target and target.kind == "safety_facility":
            task += "核查该安全设施的可见缺失、损坏、遮挡或失效迹象。"
        else:
            task += SCENE_REVIEW
        task += "关键区域模糊或遮挡时用 limitation 说明。只报告本局部中可见的疑点。"
    prompt = (
        task
        + "类别线索仅供参考。不要依据水印、红圈、箭头或猜测现场参数。"
        '只返回 JSON {"findings":[{"title":"具体异常","evidence":"可见现象和位置",'
        '"confidence":0.8,"bbox":[x1,y1,x2,y2],"code":null,"group":null,'
        '"safety_facility":false,"severe":false}],"limitation":""}。'
        "bbox 为 0–1000 坐标，无法定位时填 null。没有可见异常时 findings 为空。"
        "如果给定子项精确匹配照片事实，填写 code；同一大类里找不到匹配小项时，填写大类 group、code 为 null；"
        "如果连大类都不在正式目录，两者填 null。不得为适配类别改变照片中的现象。"
        "title 只写实际部位和一种现象。safety_facility 仅表示异常发生于安全设施本身；"
        "severe 仅在照片中的事实支持潜在严重后果时标 true，不等于法定等级。"
        "缺少证据或必须核对作业许可、介质、工艺参数时写 limitation，可同时报告其他可见问题。类别线索："
        + json.dumps(matched_groups, ensure_ascii=False)
        + "\n正式大类：" + json.dumps(groups, ensure_ascii=False) + text
    )
    if identities:
        prompt += "\n可选子项：" + json.dumps({
            code: spec.sub_name for code, spec in identities.items()
        }, ensure_ascii=False)
    result = None
    output = None
    error = ""
    for suffix in ("", RETRY_HINT):
        try:
            result = client.chat_vision(image, prompt + suffix, model=model, json_mode=True)
            output = OpenInspection.model_validate_json(_strip_fence(result.text))
            error = ""
            break
        except Exception as exc:  # noqa: BLE001 - 两次尝试失败后如实输出证据不足
            error = str(exc)[:500]
    _trace(trace, "region_inspection" if region else "open_inspection",
           ok=output is not None, model=model, prompt=prompt, region=region,
           target=target.kind if target else "tile" if region else None,
           response=result.text[:4000] if result else "", error=error,
           latency_ms=result.latency_ms if result else None)
    findings = [finding for finding in output.findings if finding.evidence.strip()] if output else []
    limitation = output.limitation.strip() if output else ""
    if output and len(findings) < len(output.findings):
        limitation = limitation or "有疑点未提供照片可见证据，请核实。"

    outcomes = []
    for finding in findings:
        event_id = new_event_id()
        box = list(finding.bbox) if valid_bbox(finding.bbox) else None
        if region and box:
            box = map_norm_bbox(box, region, prepared.original.size)
        name = finding.title.strip() or "可见疑点"
        spec = identities.get(finding.code)
        if spec and finding.group not in (None, "", spec.item_code):
            spec = None
        group_code = spec.item_code if spec else finding.group if finding.group in groups else None
        claimed_mapping = bool(finding.code or finding.group)
        origin = (
            "catalog_match" if spec else "group_without_subitem" if group_code and not finding.code
            else "catalog_unresolved" if claimed_mapping else "outside_catalog"
        )
        hazard_type = finding.code if spec else name
        detection = Detection(hazard_type=hazard_type, score=finding.confidence,
                              bbox=box, bbox_space="norm1000")
        evidence = _save_evidence(
            store, frame_ref, event_id, prepared.original, image,
            detection.to_pixel_bbox(*prepared.original.size), rules.crop_min_side_px,
        )
        event = HazardEvent(
            event_id=event_id, frame_ref=frame_ref, detections=[detection] if box else [],
            verdict=Verdict(
                is_hazard=True, check_item_name=(
                    f"{spec.item_name}/{spec.sub_name}" if spec else
                    f"{groups[group_code]}/{name}" if group_code else name
                ),
                hazard_type=hazard_type, check_item_code=group_code,
                sub_item_code=spec.sub_code if spec else None,
                detection_mode=spec.detection_mode if spec else None,
                reason=finding.evidence.strip(), confidence=finding.confidence,
                evidence_crop_uri=evidence, need_manual_review=True,
                inspection=InspectionFinding(
                    origin=origin, route=route, title=name, evidence=finding.evidence.strip(),
                    safety_facility=finding.safety_facility, severe=finding.severe,
                ),
            ),
            engine=EngineInfo(model_id=model, prompt_version="catalog-v2", rule_version=rules.version,
                              network_mode=network_mode),
        )
        outcomes.append(JudgeOutcome(event=event))

    if output is None or limitation or not region and not outcomes:
        origin = "open_failed" if output is None else "insufficient_evidence" if limitation else "clear"
        reason = (
            ("局部检查" if region else "开放检查") + "未完成，请重试或人工核查。"
            if output is None else limitation or "本图可见范围内未发现明显异常"
        )
        outcomes.append(_inspection_notice(
            store=store, frame_ref=frame_ref, image=image, model=model, rules=rules,
            network_mode=network_mode, details=InspectionFinding(origin=origin, route=route),
            reason=reason, error=(error or reason) if output is None else None,
        ))
    return outcomes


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
    catalog: tuple[SubItemSpec, ...] = (),
    references: dict[str, list[dict[str, str]]] | None = None,
    explain_findings: bool = False,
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
    - ``verify_model`` 非空时，对有位置的疑似隐患做裁剪复核。
      复核结论不一致或不可用时保留原发现，明确标记人工核查。
    """
    if catalog and check_items is None:
        check_items = PilotCheckItems("catalog-v1", "pilot-v1", (), 8, 4)
    if check_items is None or (not check_items.specs and not catalog):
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
    catalog_image, ocr_text = work_bytes, ""
    scan = CatalogScan()
    scan_ok = False
    if catalog:
        candidates, catalog_image, ocr_text, scan, scan_ok = _catalog_scan(
            client, work_bytes, model, catalog, trace_sink
        )
    if not catalog and check_items.prescreen and len(check_items.prescreen_anchors) > 1 and specs:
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

    signature = image_signature(work) if references else ""

    initial_judgments: dict[SubItemSpec, SubItemVerdict] = {}
    batches: dict[SubItemSpec, LLMResult] = {}
    charged_batch_specs: set[SubItemSpec] = set()

    def run_one(spec: SubItemSpec) -> JudgeOutcome:
        event_id = new_event_id()
        prompt = build_sub_item_prompt(
            spec, point, version=check_items.prompt_version
        )
        if catalog or explain_findings:
            prompt += (
                "\n在上述 JSON 增加 title（照片实际部位和一种具体异常）、"
                "safety_facility（异常发生在安全设施本身）及 severe（可见证据支持潜在严重后果）两个布尔值。"
                "evidence 只写图上部位和可见物理现象。不能确认的现场条件写在 reason 中并标 undecidable。"
            )
        spec_bytes, roi_rect = spec_payload(spec)
        if catalog:
            prompt += ocr_text
            if roi_rect is None:
                spec_bytes = catalog_image
        reference_rows = select_references(
            (references or {}).get(f"{spec.item_code}/{spec.sub_code}", []), signature,
        ) if signature else []
        initial = initial_judgments.get(spec)
        batch_result = batches.get(spec)
        needs_detail = initial is None or (
            (initial.present or initial.undecidable) and (
                roi_rect is not None or bool(reference_rows) and (
                    initial.undecidable or initial.confidence < rules.conf_review or not initial.bbox
                )
            )
        )
        if not needs_detail:
            reference_rows = []
            spec_bytes, roi_rect = work_bytes, None
        reference_images = []
        descriptions = []
        for row in reference_rows:
            description = {"来源": row["batch"], "标签": row["label"], "文字": row["ocr"],
                           "已核实": row["reviewed"] == "yes", "类型": row["kind"]}
            if isinstance(client, MaasClient) and len(reference_images) < 2:
                try:
                    sample = imaging.load_image(Path(row["clean_path"] or row["path"]).read_bytes())
                    reference_images.append(imaging.to_jpeg(imaging.resize_long_side(sample, 384)))
                    description["图片序号"] = len(reference_images) + 1
                except (OSError, ValueError):
                    pass
            descriptions.append(description)
        if descriptions:
            prompt += (
                "\n第 1 张图是本次待检图。后续图片与案例说明只供比较，"
                "只报告第 1 张图可见的证据和坐标。"
                + json.dumps(descriptions, ensure_ascii=False)
            )
            _trace(trace_sink, "samples", sub=spec.sub_code, refs=[row["id"] for row in reference_rows])
        if roi_rect is not None:
            _trace(trace_sink, "roi", sub=spec.sub_code, rect=list(roi_rect))
        evidence_img = original if roi_rect is not None else work
        res = None
        parsed: SubItemVerdict | None = None
        failure: str | None = None

        try:
            if not needs_detail and initial is not None and batch_result is not None:
                parsed = initial
                res = LLMResult(initial.model_dump_json(), batch_result.model, 0)
            elif reference_images and isinstance(client, MaasClient):
                res = client.chat_vision(
                    spec_bytes, prompt, model=model, json_mode=True,
                    reference_images=tuple(reference_images),
                )
            else:
                res = client.chat_vision(spec_bytes, prompt, model=model, json_mode=True)
            if needs_detail:
                parsed = parse_sub_item_output(res.text)
        except Exception as exc:  # noqa: BLE001 - 单项失败后以待检图重试
            failure = f"模型调用或解析失败：{exc}"
            try:
                retry = client.chat_vision(spec_bytes, prompt + RETRY_HINT, model=model, json_mode=True)
                res = retry
                parsed = parse_sub_item_output(retry.text)
                failure = None
            except Exception as retry_error:  # noqa: BLE001
                failure = f"重试仍失败：{retry_error}"

        if (res is None or parsed is None) and initial is not None and batch_result is not None:
            _trace(trace_sink, "judge_error", sub=spec.sub_code, model=model,
                   error=failure, fallback="保留目录初判")
            parsed = initial
            res = LLMResult(initial.model_dump_json(), batch_result.model, 0)
            spec_bytes, roi_rect, evidence_img = work_bytes, None, work

        detail_conflict = bool(initial and initial.present and not initial.undecidable
                               and (initial.evidence or "").strip() and parsed
                               and (not parsed.present or parsed.undecidable))
        if detail_conflict:
            _trace(trace_sink, "judge_conflict", sub=spec.sub_code,
                   initial=initial.model_dump(), detail=parsed.model_dump())
            parsed = initial
            spec_bytes, roi_rect, evidence_img = work_bytes, None, work

        if res is not None and spec in charged_batch_specs and batch_result is not None:
            res = replace(res, prompt_tokens=res.prompt_tokens + batch_result.prompt_tokens,
                          completion_tokens=res.completion_tokens + batch_result.completion_tokens)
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
        if bbox_norm and not valid_bbox(tuple(bbox_norm)):
            bbox_norm = None
        if roi_rect is not None and bbox_norm:
            bbox_norm = map_norm_bbox(bbox_norm, roi_rect, original.size)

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
        inspection = None
        if catalog or explain_findings:
            observed = parsed.evidence.strip() if parsed.present and not parsed.undecidable else ""
            inspection = InspectionFinding(
                origin=("catalog_match" if verdict_is_hazard and observed else
                        "insufficient_evidence" if verdict_review else "clear"),
                route="catalog" if catalog else "targeted",
                title=parsed.title.strip() or observed[:80] or spec.sub_name,
                evidence=observed,
                safety_facility=parsed.safety_facility,
                severe=parsed.severe,
            )
            if verdict_is_hazard and not observed:
                verdict_review = True
        verify_note = ""
        if detail_conflict:
            verdict_reason += "；局部细查与首判不一致，待人工核查"
            verdict_review = True

        if not catalog and verify_model and decision.is_hazard and bbox_norm:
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
                verdict_review = True
                verify_note = f"；复核结论不一致，待人工核查。复核意见：{vr.reason}"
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
            inspection=inspection,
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

    def read_meter():
        return _meter_outcome(
            image_bytes=image_bytes, frame_ref=frame_ref, store=store, rules=rules,
            client=client, model=meter.ocr_model, meter=meter, network_mode=network_mode,
            trace_sink=trace_sink,
        )

    meter_required = meter is not None and meter.lookup(frame_ref.point_id) is not None
    coverage: dict[str, str] = {}
    groups: dict[str, str] = {}
    by_group: dict[str, list[SubItemSpec]] = {}

    def submit_batches(pool, grouped):
        return [
            pool.submit(_catalog_select, client, catalog_image, model,
                        group[offset:offset + CATALOG_BATCH_SIZE], ocr_text, trace_sink,
                        rules.conf_negative_min)
            for group in grouped for offset in range(0, len(group), CATALOG_BATCH_SIZE)
        ]

    def collect_batches(futures):
        selected = []
        for future in futures:
            judgments, checked, batch_result = future.result()
            coverage.update(checked)
            initial_judgments.update(judgments)
            selected.extend(judgments)
            if batch_result is not None and judgments:
                batches.update(dict.fromkeys(judgments, batch_result))
                charged_batch_specs.add(next(iter(judgments)))
        return selected

    with ThreadPoolExecutor(max_workers=check_items.concurrency + (2 if catalog else 0)) as pool:
        meter_future = pool.submit(read_meter) if catalog and meter_required else None
        open_future = None
        region_futures = []
        if catalog:
            groups = {spec.item_code: spec.item_name for spec in catalog if spec.item_code != "ADDITIONAL"}
            matched_groups = {spec.item_code: spec.item_name for spec in candidates}
            overrides = {(spec.item_code, spec.sub_code): spec for spec in specs}
            available = [overrides.get((spec.item_code, spec.sub_code), spec) for spec in catalog]
            for spec in available:
                if spec.item_code in matched_groups:
                    by_group.setdefault(spec.item_code, []).append(spec)
            open_future = pool.submit(
                _open_inspection, client=client, model=model, image=catalog_image,
                prepared=prepared, frame_ref=frame_ref, rules=rules, store=store,
                network_mode=network_mode, trace=trace_sink, text=ocr_text, groups=groups,
                matched_groups=matched_groups or [],
                specs=tuple(spec for group in by_group.values() for spec in group),
            )
            group_futures = submit_batches(pool, by_group.values())

            regions = _regional_views(prepared, scan)
            _trace(trace_sink, "region_dispatch", count=len(regions),
                   tiles=sum(target is None for target, _ in regions))
            for target, rect in regions:
                crop = imaging.resize_long_side(original.crop(rect), prepared.long_side)
                related = tuple(
                    spec for spec in available if target and (
                        (target.group and spec.item_code == target.group)
                        or (target.kind == "person" and any(
                            word in spec.sub_name for word in ("安全帽", "安全带", "防护", "护目镜", "火线")
                        ))
                        or (target.kind == "pipe" and "法兰" in spec.item_name)
                    )
                )
                region_futures.append(pool.submit(
                    _open_inspection, client=client, model=model, image=imaging.to_jpeg(crop),
                    prepared=prepared, frame_ref=frame_ref, rules=rules, store=store,
                    network_mode=network_mode, trace=trace_sink, text="",
                    groups=groups, matched_groups={spec.item_code: spec.item_name for spec in related} or [],
                    region=rect, target=target, specs=related,
                ))

            specs = collect_batches(group_futures)
        _trace(
            trace_sink,
            "dispatch",
            sub_items=[spec.sub_code for spec in specs],
            prompt_version=check_items.prompt_version,
            concurrency=check_items.concurrency,
            max_calls=check_items.max_calls_per_frame,
            verify_model=verify_model,
        )

        outcomes = list(pool.map(run_one, specs))
        if catalog:
            regional = [outcome for future in region_futures for outcome in future.result()]
            open_outcomes = open_future.result()
            discovered = {
                outcome.event.verdict.check_item_code
                for outcome in (*regional, *open_outcomes)
                if outcome.event.verdict.is_hazard
            }.intersection(groups).difference(by_group)
            if discovered:
                supplementary = {}
                for spec in available:
                    if spec.item_code in discovered:
                        supplementary.setdefault(spec.item_code, []).append(spec)
                by_group.update(supplementary)
                _trace(trace_sink, "catalog_discovered_groups", groups=sorted(discovered))
                new_specs = collect_batches(submit_batches(pool, supplementary.values()))
                outcomes.extend(pool.map(run_one, new_specs))
            outcomes.extend(regional)
            expected = {
                f"{spec.item_code}/{spec.sub_code}"
                for group in by_group.values() for spec in group
            }
            missing = sorted(expected - coverage.keys())
            group_resolved = {
                code for code, group in by_group.items()
                if all(coverage.get(f"{code}/{spec.sub_code}") in {"absent", "not_applicable", "hazard"}
                       for spec in group)
            }
            _trace(trace_sink, "catalog_coverage", ok=scan_ok and not missing,
                   expected=len(expected), checked=len(coverage), missing=missing,
                   statuses=coverage, scan_ok=scan_ok)
            if not scan_ok or missing:
                reason = (
                    "首轮人、机、料、环识别未完整返回，开放识别仍已执行。" if not scan_ok
                    else f"目录中有 {len(missing)} 项未完成，请重试或人工核查。"
                )
                outcomes.append(_inspection_notice(
                    store=store, frame_ref=frame_ref, image=work_bytes,
                    model=model, rules=rules, network_mode=network_mode,
                    details=InspectionFinding(origin="catalog_incomplete", route="catalog"),
                    reason=reason, error=reason,
                ))
            if scan.dimensions and any(
                dimension["status"] == "unclear" for dimension in scan.dimensions.model_dump().values()
            ):
                outcomes.append(_inspection_notice(
                    store=store, frame_ref=frame_ref, image=work_bytes,
                    model=model, rules=rules, network_mode=network_mode,
                    details=InspectionFinding(origin="insufficient_evidence", route="catalog"),
                    reason="照片中部分场景看不清，需要核实或补拍。",
                ))
            outcomes.extend(outcome for outcome in open_outcomes if not outcomes or
                            outcome.event.verdict.check_item_name != "未见明显异常")
            for outcome in outcomes:
                verdict = outcome.event.verdict
                details = verdict.inspection
                if not details or not verdict.is_hazard:
                    continue
                if details.origin == "group_without_subitem" and verdict.check_item_code not in group_resolved:
                    details.origin = "catalog_unresolved"
                if (details.origin == "catalog_match" and details.route in {"open", "region"}
                        and coverage.get(verdict.hazard_type) != "hazard"):
                    details.origin = "catalog_unresolved"
                if details.origin == "outside_catalog" and not scan_ok:
                    details.origin = "catalog_unresolved"
                bbox = _first_bbox(outcome)
                if bbox:
                    center_x = (bbox[0] + bbox[2]) / 2
                    center_y = (bbox[1] + bbox[3]) / 2
                    details.focus = any(
                        valid_bbox(region.bbox)
                        and region.bbox[0] <= center_x <= region.bbox[2]
                        and region.bbox[1] <= center_y <= region.bbox[3]
                        for region in scan.focus_regions
                    )
            _trace(trace_sink, "finding_origins", findings=[
                {"event_id": outcome.event.event_id, "origin": outcome.event.verdict.inspection.origin,
                 "route": outcome.event.verdict.inspection.route,
                 "group": outcome.event.verdict.check_item_code,
                 "sub": outcome.event.verdict.sub_item_code}
                for outcome in outcomes
                if outcome.event.verdict.inspection is not None
            ])
        meter_outcome = meter_future.result() if meter_future is not None else None
    # 仲裁：同一处缺陷被多个子项同时判为隐患时，只保留最可信的一条
    before = sum(1 for o in outcomes if o.ok and o.event.verdict.is_hazard)
    arbitrate_outcomes(
        outcomes,
        iou_threshold=check_items.dedupe_iou,
        contain_threshold=check_items.dedupe_contain,
        prefer_catalog=bool(catalog),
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
    if catalog and verify_model:
        spec_by_code = {(spec.item_code, spec.sub_code): spec for spec in available}

        def verify_outcome(outcome: JudgeOutcome) -> None:
            verdict = outcome.event.verdict
            box = _first_bbox(outcome)
            if not outcome.ok or not verdict.is_hazard or not box:
                return
            spec = spec_by_code.get((verdict.check_item_code, verdict.sub_item_code))
            result = verify_bbox(
                image_bytes, box, client=client, model=verify_model,
                name=spec.sub_name if spec else verdict.check_item_name or "可见疑点",
                criteria=spec.criteria if spec else verdict.reason,
                boundary=spec.boundary if spec else "仅核实局部可见证据",
            )
            _trace(trace_sink, "verify", sub=verdict.sub_item_code, model=verify_model,
                   available=result.available, confirmed=result.confirmed, confidence=result.confidence,
                   reason=result.reason[:300])
            if not result.available:
                verdict.need_manual_review = True
                verdict.reason += "；二次确认不可用，转人工复核"
            elif not result.confirmed:
                verdict.need_manual_review = True
                verdict.reason += f"；复核结论不一致，待人工核查。复核意见：{result.reason}"
            else:
                verdict.reason += f"；二次确认通过（{result.confidence:.2f}）"

        with ThreadPoolExecutor(max_workers=check_items.concurrency) as pool:
            list(pool.map(verify_outcome, outcomes))

    if meter_outcome is not None:
        outcomes.append(meter_outcome)
    elif meter_required:
        outcomes.append(read_meter())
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

