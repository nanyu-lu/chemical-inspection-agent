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
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import ValidationError

from . import imaging
from .catalog import (
    DIMENSION_GROUPS,
    PERSON_VISIBLE,
    SCENE_REVIEW,
    CatalogGroupMatch,
    CatalogScan,
    CatalogSelection,
    dimension_specs,
    OpenInspection,
    prepare_text,
    valid_bbox,
)
from .check_items import (
    SubItemSpec,
    build_sub_item_prompt,
)
from .contracts import (
    Detection,
    EngineInfo,
    FrameRef,
    HazardEvent,
    InspectionFinding,
    MeterReading,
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
from .meter import evaluate as evaluate_meter, meter_prompt, read_meter
from .prompt import PROMPT_VERSION, build_judge_prompt, vl_categories
from .roi import map_norm_bbox
from .rules import RuleSet, decide, decide_sub_item, sop_ref_map
from .sample_library import image_signature, select_references
from .storage import LocalBlobStore
from .verify import VerifyResult, crop_for_verify, verify_bbox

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


def judge_frame(
    image_bytes: bytes,
    *,
    frame_ref: FrameRef,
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

    prompt = build_judge_prompt(vl_categories(taxonomy))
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


CATALOG_BATCH_SIZE = 12


def _scan_dimensions(client, image, model, trace):
    prompt = (
        "第一轮：只观察人、机、料、环四个维度，定位对象，不匹配目录编号。"
        "四个维度都要给出 visible、not_visible 或 unclear。"
        "人看人员与作业；机看设备、管线及安全设施；料看物料与容器；环看场地及环境设施。"
        "框出头肩、管线连接点和其他需放大的小目标；远景拥挤时标 needs_tiles。"
        '仅返回 JSON {"dimensions":{'
        '"people":{"status":"visible","observation":""},"equipment":{"status":"visible","observation":""},'
        '"materials":{"status":"not_visible","observation":""},"environment":{"status":"unclear","observation":""}},'
        '"objects":[{"kind":"person 或 pipe 或 equipment 或 material 或 environment 或 safety_facility",'
        '"label":"对象名称","bbox":[x1,y1,x2,y2]}],'
        '"focus_regions":[{"bbox":[x1,y1,x2,y2],"reason":""}],'
        '"text":[{"text":"原文","kind":"scene 或 overlay","bbox":[x1,y1,x2,y2]}],"needs_tiles":false}。'
        "坐标基于待检图，归一化到 0–1000；仅明确后加的水印或图注标为 overlay。"
    )
    result = None
    try:
        result = client.chat_vision(image, prompt, model=model, json_mode=True)
        scan = CatalogScan.model_validate_json(_strip_fence(result.text))
        if scan.dimensions is None:
            raise ValueError("缺少人机料环观察结果")
        scan.groups = []
        scan.objects = [obj.model_copy(update={"group": ""}) for obj in scan.objects]
    except Exception as exc:  # noqa: BLE001 - 不阻断独立开放检查
        _trace(trace, "dimension_scan", ok=False, prompt=prompt,
               response=result.text[:4000] if result else "", error=str(exc)[:500])
        return CatalogScan(needs_tiles=True), False
    _trace(trace, "dimension_scan", ok=True, dimensions=scan.dimensions.model_dump(),
           objects=[obj.model_dump() for obj in scan.objects],
           focus_regions=[region.model_dump() for region in scan.focus_regions if valid_bbox(region.bbox)],
           needs_tiles=scan.needs_tiles, prompt=prompt, response=result.text[:4000],
           latency_ms=result.latency_ms)
    return scan, True


def _match_catalog_groups(client, image, model, scan, groups, trace):
    prompt = (
        "第二轮：将已观察到的对象与正式大项导航匹配，可选择多个大项。"
        "只使用导航中给出的编号；未匹配的对象保留为空，勿勉强归类。"
        '只返回 JSON {"groups":["CI-xx"],"object_groups":{"0":"CI-xx"}}。'
        "object_groups 的键是已观察对象的序号；可以省略。"
        "\n大项导航：" + json.dumps(groups, ensure_ascii=False)
        + "\n已观察对象：" + json.dumps({
            "维度": scan.dimensions.model_dump() if scan.dimensions else {},
            "对象": {i: obj.model_dump(exclude={"group"}) for i, obj in enumerate(scan.objects)},
        }, ensure_ascii=False)
    )
    result = None
    try:
        result = client.chat_vision(image, prompt, model=model, json_mode=True)
        matched = CatalogGroupMatch.model_validate_json(_strip_fence(result.text))
        object_groups = {index: code for index, code in matched.object_groups.items()
                         if 0 <= index < len(scan.objects) and code in groups}
        scan.objects = [obj.model_copy(update={"group": object_groups.get(i, "")})
                        for i, obj in enumerate(scan.objects)]
        scan.groups = sorted((set(matched.groups) | set(object_groups.values())) & groups.keys())
    except Exception as exc:  # noqa: BLE001 - 保留首轮观测，让补查继续
        _trace(trace, "catalog_group_match", ok=False, prompt=prompt,
               response=result.text[:4000] if result else "", error=str(exc)[:500])
        return False
    _trace(trace, "catalog_group_match", ok=True, groups=scan.groups,
           group_names={code: groups[code] for code in scan.groups},
           prompt=prompt, response=result.text[:4000], latency_ms=result.latency_ms)
    return True


def _catalog_examples(codes, references, signature, *, include_images):
    examples = {}
    images = []
    refs = {}
    if not signature:
        return examples, images, refs
    for code in codes:
        rows = select_references(references.get(code, []), signature, limit=1)
        if not rows:
            continue
        row = rows[0]
        example = {
            "标签": row["label"][:200], "文字": row["ocr"][:240],
            "类型": row["kind"], "已核实": row["reviewed"] == "yes",
        }
        if include_images:
            try:
                photo = imaging.load_image(Path(row["clean_path"] or row["path"]).read_bytes())
                images.append(imaging.to_jpeg(imaging.resize_long_side(photo, 256)))
                example["图片序号"] = len(images) + 1
            except (OSError, ValueError):
                pass
        examples[code] = example
        refs[code] = {"id": row["id"], "image_position": example.get("图片序号")}
    return examples, images, refs


def _catalog_select(client, image, model, candidates, text, trace, conf_negative_min, lane,
                    references, signature, verify_enabled):
    """Screen every submitted code and retry only missing/ambiguous codes."""
    expected = {f"{spec.item_code}/{spec.sub_code}": spec for spec in candidates}
    pending = expected.copy()
    covered = {}
    judgments = {}
    results = []
    include_images = isinstance(client, MaasClient)
    for _ in range(2):
        criteria = {
            code: list(dict.fromkeys(
                value for value in (spec.sub_name, spec.criteria, spec.boundary, spec.observation)
                if value
            ))
            for code, spec in pending.items()
        }
        meter_codes = [code for code, spec in pending.items() if spec.meter_range is not None]
        checks = {
            code: {
                "OCR量程": {k: v for k, v in asdict(spec.meter_range).items()
                            if v is not None and k != "meter_id"} if spec.meter_range else None,
                "裁切复核": bool(verify_enabled and spec.crop_verify),
                "定位要求": spec.observation or "返回对象或异常的可见部位",
            }
            for code, spec in pending.items()
        }
        meter_hint = (
            "以下项目需要独立读表。看见仪表时必须在 judgments 返回该仪表位置 bbox，"
            "即使初看没有异常也不能放入 absent。读不清但能定位时仍返回 bbox。"
            + json.dumps(meter_codes, ensure_ascii=False)
        ) if meter_codes else ""
        prompt = (
            meter_hint +
            "逐条筛查本批次每一个子项，按照片中实际对象还原判据。每个 code 必须恰好出现一次，不能选报或跳过。"
            "存在设备且有足够证据排除该问题填 absent；无适用对象填 not_applicable。"
            "发现可见异常或对象适用但证据不足填 judgments；证据不足填 undecidable=true。"
            "title 是面向用户的一句检查结论，写实际对象与一个可见异常，尽量不超过 25 字。"
            "用自然语言重新表述，即使完全匹配也不要照抄目录名称或判据，不写画面位置、原因推测和复核过程。"
            "evidence 写可见位置和物理现象。safety_facility 仅指异常就发生在安全设施本身；"
            "severe 仅在可见事实支持可能严重后果时为 true，不等于法定等级。"
            '只返回 JSON {"absent":["CI-xx/x.x"],"not_applicable":[],"judgments":['
            '{"code":"CI-xx/x.x","present":true,"confidence":0.8,"title":"具体异常",'
            '"evidence":"具体位置和可见现象","bbox":[x1,y1,x2,y2],"undecidable":false,'
            '"reason":"","safety_facility":false,"severe":false}]}。'
            "坐标基于待检图（0–1000）。无法由照片验证的现场条件不要猜测。\n待筛查编号及判据："
            + json.dumps(criteria, ensure_ascii=False)
            + "\n子项查验要求：" + json.dumps(checks, ensure_ascii=False)
            + "\n启用裁切复核时，发现疑点就定位待裁部位。OCR 与裁切由应用执行，不能猜测其结果。"
            + text
        )
        sent = list(pending)
        examples, images, refs = _catalog_examples(
            sent, references, signature, include_images=include_images,
        )
        if examples:
            prompt += (
                "\n附带案例与上面的清单按 code 一一对应。第 1 张图是待检图；"
                "后续图和案例文字仅用于理解各自子项，不能当作本图证据。"
                "每个子项仍需独立筛查；框坐标只能基于第 1 张图。\n子项参考案例："
                + json.dumps(examples, ensure_ascii=False)
            )
        result = None
        try:
            image_options = {"reference_images": tuple(images)} if images else {}
            result = client.chat_vision(image, prompt, model=model, json_mode=True, **image_options)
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
                needs_meter = spec.meter_range is not None and status != "not_applicable"
                row = rows.get(code)
                if needs_meter and (row is None or not valid_bbox(row.bbox)):
                    status = "uncertain"
                covered[code] = status
                if needs_meter or row is not None and status in {"hazard", "uncertain"}:
                    value = row.model_dump(exclude={"code"}) if row else {"present": False, "confidence": 0.0}
                    if status == "uncertain":
                        value.update(undecidable=True, reason=(row.reason if row else "") or "照片中缺少可核实的证据")
                    judgments[spec] = SubItemVerdict.model_validate(value)
            error = ""
            invalid = [code for code, count in counts.items() if code not in sent or count != 1]
        except Exception as exc:  # noqa: BLE001 - unresolved codes remain pending
            accepted, invalid, error = {}, [], str(exc)[:500]
            if images:
                include_images = False
        _trace(trace, "catalog_candidates", lane=lane, item=candidates[0].item_code,
               item_name=candidates[0].item_name, names={code: expected[code].sub_name for code in sent},
               ok=not pending, codes=sent, checked=accepted,
               missing=list(pending), invalid=invalid, error=error, references=refs, checks=checks,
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
                     target=None, specs=(), dimension=None, strict_codes=False, checked_findings=()):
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
    if dimension:
        task = (
            f"只检查「{DIMENSION_GROUPS[dimension][0]}」维度。"
            "从本维度对象检查起，逐层核对给定大类和小项。有上级线索但没有对应下级时，"
            "补查该上级范围内确有可见证据的问题。明确匹配清单时沿用编号。"
            "检查本次范围内的整张工作图。"
        )
        if dimension == "people":
            task += PERSON_VISIBLE
    if strict_codes:
        task += "用户只指定了下列可选子项。仅报告这些子项的异常，每条必须填对应 code。"
    prompt = (
        task
        + "类别线索仅供参考。不要依据水印、红圈、箭头或猜测现场参数。"
        '只返回 JSON {"findings":[{"title":"具体异常","evidence":"可见现象和位置",'
        '"confidence":0.8,"bbox":[x1,y1,x2,y2],"code":null,"group":null,'
        '"safety_facility":false,"severe":false}],"limitation":""}。'
        "bbox 为 0–1000 坐标，无法定位时填 null。没有可见异常时 findings 为空。"
        "如果给定子项精确匹配照片事实，填写 code；同一大类里找不到匹配小项时，填写大类 group、code 为 null；"
        "如果连大类都不在正式目录，两者填 null。不得为适配类别改变照片中的现象。"
        "title 是面向用户的一句简短结论，只写实际对象和一种可见异常，用自然语言表述，"
        "不要照抄清单名称或判据，不写画面位置、原因推测和复核过程。"
        "safety_facility 仅表示异常发生于安全设施本身；"
        "severe 仅在照片中的事实支持潜在严重后果时标 true，不等于法定等级。"
        "缺少证据或必须核对作业许可、介质、工艺参数时写 limitation，可同时报告其他可见问题。类别线索："
        + json.dumps(matched_groups, ensure_ascii=False)
        + "\n正式大类：" + json.dumps(groups, ensure_ascii=False) + text
    )
    if checked_findings:
        prompt += "\n本路线已找到的清单异常，补查时只报告遗漏或不同位置的问题：" + json.dumps(
            checked_findings, ensure_ascii=False,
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
           ok=output is not None, model=model, prompt=prompt, region=region, dimension=dimension,
           target=target.kind if target else "tile" if region else None,
           group=target.group if target else None,
           findings=[finding.model_dump(exclude={"confidence", "bbox"}) for finding in output.findings]
           if output else [], limitation=output.limitation if output else "",
           response=result.text[:4000] if result else "", error=error,
           latency_ms=result.latency_ms if result else None)
    findings = [finding for finding in output.findings if finding.evidence.strip()] if output else []
    limitation = output.limitation.strip() if output else ""
    if strict_codes:
        findings = [
            finding for finding in findings
            if finding.code in identities
            and finding.group in (None, "", identities[finding.code].item_code)
        ]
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
            else "catalog_unresolved" if claimed_mapping
            else "dimension_without_group" if dimension else "outside_catalog"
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
                    origin=origin, route=route, dimension=dimension, title=name,
                    evidence=finding.evidence.strip(),
                    safety_facility=finding.safety_facility, severe=finding.severe,
                ),
            ),
            engine=EngineInfo(model_id=model, prompt_version="catalog-v2", rule_version=rules.version,
                              network_mode=network_mode),
        )
        outcomes.append(JudgeOutcome(event=event))

    if output is None or limitation or not region and not dimension and not outcomes:
        origin = "open_failed" if output is None else "insufficient_evidence" if limitation else "clear"
        reason = (
            ("局部检查" if region else DIMENSION_GROUPS[dimension][0] + "维度检查" if dimension else "开放检查")
            + "未完成，请重试或人工核查。"
            if output is None else limitation or "本图可见范围内未发现明显异常"
        )
        outcomes.append(_inspection_notice(
            store=store, frame_ref=frame_ref, image=image, model=model, rules=rules,
            network_mode=network_mode, details=InspectionFinding(origin=origin, route=route),
            reason=reason, error=(error or reason) if output is None else None,
        ))
    if outcomes and result is not None:
        outcomes[0].event.usage = UsageInfo(
            prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
            latency_ms=result.latency_ms,
        )
    return outcomes


def judge_frame_multi(
    image_bytes: bytes,
    *,
    frame_ref: FrameRef,
    client: LLMClient,
    rules: RuleSet,
    taxonomy: dict[str, Any],
    store: LocalBlobStore,
    model: str,
    direct_specs: tuple[SubItemSpec, ...] = (),
    network_mode: NetworkMode = NetworkMode.ONLINE,
    long_side: int = imaging.DEFAULT_LONG_SIDE,
    quality_gate: bool = False,
    verify_model: str | None = None,
    ocr_model: str | None = None,
    trace_sink: list[dict[str, Any]] | None = None,
    catalog: tuple[SubItemSpec, ...] = (),
    references: dict[str, list[dict[str, str]]] | None = None,
    explain_findings: bool = False,
    scoped_codes: bool = False,
) -> list[JudgeOutcome]:
    """Run the full catalog, or inspect the explicit algorithm selected by a platform."""
    prompt_version = "catalog-v3" if catalog else "catalog-v2"
    concurrency = 4
    observation = " ".join(spec.observation for spec in direct_specs)
    if not catalog and not direct_specs:
        raise ValueError("未配置检查目录或指定算法")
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
                prompt_version=prompt_version,
                quality=prepared.quality,
                work=work,
                work_bytes=work_bytes,
            )
        ]

    original = prepared.original
    group_lanes: dict[str, str] = {}
    specs = list(direct_specs)
    catalog_image, ocr_text = work_bytes, ""
    signature = image_signature(work) if references else ""

    initial_judgments: dict[SubItemSpec, SubItemVerdict] = {}
    batches: dict[SubItemSpec, LLMResult] = {}
    charged_batch_specs: set[SubItemSpec] = set()

    def check_meter(spec: SubItemSpec, event: HazardEvent, bbox_norm, lane: str) -> None:
        if spec.meter_range is None or (not catalog and not ocr_model):
            return
        verdict = event.verdict
        inspection = verdict.inspection
        event_id = event.event_id
        evidence_uri = verdict.evidence_crop_uri
        trace_fields = dict(lane=lane, item=spec.item_code, sub=spec.sub_code, name=spec.sub_name)
        read_scale = spec.meter_range.normal_fraction is not None
        reading = MeterReading()
        response = None
        error = ""
        rect = None
        if not ocr_model:
            error = "未配置 OCR 读表模型"
        elif valid_bbox(bbox_norm):
            try:
                crop, rect = crop_for_verify(original, bbox_norm, padding=0)
                crop_bytes = imaging.to_jpeg(crop)
                evidence_uri = store.save_bytes(
                    frame_ref.task_id, f"{event_id}_meter.jpg", crop_bytes, sub="crops",
                )
                reading, response = read_meter(
                    crop_bytes, client=client, model=ocr_model, read_scale=read_scale,
                )
            except Exception as exc:  # 读数失败保留当前小项，转待核实
                error = str(exc)[:500]
        else:
            error = "未定位到可读表盘"
        checked = evaluate_meter(reading, spec.meter_range)
        if error:
            checked = replace(checked, reason="表盘读数未完成，待人工核实")
        verdict.is_hazard = checked.is_hazard
        verdict.hazard_type = f"{spec.item_code}/{spec.sub_code}" if checked.is_hazard else None
        verdict.level = rules.level_for(verdict.hazard_type) if checked.is_hazard else None
        verdict.confidence = reading.confidence
        verdict.reason = checked.reason
        verdict.need_manual_review = checked.need_review
        verdict.evidence_crop_uri = evidence_uri
        if inspection:
            inspection.origin = (
                "catalog_match" if checked.is_hazard
                else "insufficient_evidence" if checked.need_review else "clear"
            )
            inspection.title = f"{spec.item_name}读数超出小项要求" if checked.is_hazard else spec.item_name
            inspection.evidence = checked.reason if checked.is_hazard else ""
        if checked.is_hazard and not event.detections and bbox_norm:
            event.detections = [Detection(
                hazard_type=verdict.hazard_type, score=reading.confidence,
                bbox=bbox_norm, bbox_space="norm1000",
            )]
        if not checked.is_hazard:
            event.detections = []
        if response and event.usage:
            event.usage.prompt_tokens += response.prompt_tokens
            event.usage.completion_tokens += response.completion_tokens
            event.usage.latency_ms += response.latency_ms
        _trace(trace_sink, "meter", **trace_fields, model=ocr_model, ok=not error,
               reading=reading.model_dump(), decision={"reason": checked.reason,
                   "is_hazard": checked.is_hazard, "need_review": checked.need_review},
               rect=rect, evidence_url=store.web_path(evidence_uri) if evidence_uri else None, error=error,
               prompt=meter_prompt(read_scale), response=response.text if response else "")

    def verify_outcome(outcome: JudgeOutcome, spec: SubItemSpec | None) -> None:
        verdict = outcome.event.verdict
        box = _first_bbox(outcome)
        if not verify_model or not outcome.ok or not verdict.is_hazard:
            return
        if spec and not spec.crop_verify:
            return
        detail = verdict.inspection
        lane = (detail.dimension if detail else None) or group_lanes.get(verdict.check_item_code, "open")
        if not box:
            result = VerifyResult(False, 0, "未定位到可裁剪区域，待人工核实", available=False)
        else:
            result = verify_bbox(
                image_bytes, box, client=client, model=verify_model,
                name=spec.sub_name if spec else verdict.check_item_name or "可见疑点",
                criteria=spec.criteria if spec else verdict.reason,
                boundary=spec.boundary if spec else "仅核实局部可见证据",
            )
        evidence_uri = verdict.evidence_crop_uri
        if result.crop_bytes:
            evidence_uri = store.save_bytes(
                frame_ref.task_id, f"{outcome.event.event_id}_verify.jpg",
                result.crop_bytes, sub="crops",
            )
        _trace(trace_sink, "verify", lane=lane, item=verdict.check_item_code,
               sub=verdict.sub_item_code, name=spec.sub_name if spec else verdict.check_item_name,
               evidence_url=store.web_path(evidence_uri) if evidence_uri else None,
               prompt=result.prompt, response=result.response[:4000],
               model=verify_model,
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

    def run_one(spec: SubItemSpec) -> JudgeOutcome:
        event_id = new_event_id()
        trace_fields = dict(lane=group_lanes.get(spec.item_code, "open"), item=spec.item_code,
                            sub=spec.sub_code, name=spec.sub_name)
        prompt = build_sub_item_prompt(
            spec
        )
        if catalog or explain_findings:
            prompt += (
                "\n在上述 JSON 增加 title（面向用户的一句简短结论，写实际对象与一个可见异常，"
                "用自然语言表述，勿照抄清单，不写画面位置、原因推测和复核过程）、"
                "safety_facility（异常发生在安全设施本身）及 severe（可见证据支持潜在严重后果）两个布尔值。"
                "evidence 只写图上部位和可见物理现象。不能确认的现场条件写在 reason 中并标 undecidable。"
            )
        spec_bytes = catalog_image
        prompt += ocr_text
        reference_rows = select_references(
            (references or {}).get(f"{spec.item_code}/{spec.sub_code}", []), signature,
        ) if signature else []
        initial = initial_judgments.get(spec)
        batch_result = batches.get(spec)
        needs_detail = initial is None or (
            spec.meter_range is None and (initial.present or initial.undecidable) and (
                bool(reference_rows) and (
                    initial.undecidable or initial.confidence < rules.conf_review or not initial.bbox
                )
            )
        )
        if not needs_detail:
            reference_rows = []
            spec_bytes = work_bytes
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
            _trace(trace_sink, "samples", **trace_fields, refs=[row["id"] for row in reference_rows])
        evidence_img = work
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
            spec_bytes, evidence_img = work_bytes, work

        detail_conflict = bool(initial and initial.present and not initial.undecidable
                               and (initial.evidence or "").strip() and parsed
                               and (not parsed.present or parsed.undecidable))
        if detail_conflict:
            _trace(trace_sink, "judge_conflict", **trace_fields,
                   initial=initial.model_dump(), detail=parsed.model_dump())
            parsed = initial
            spec_bytes, evidence_img = work_bytes, work

        if res is not None and spec in charged_batch_specs and batch_result is not None:
            res = replace(res, prompt_tokens=res.prompt_tokens + batch_result.prompt_tokens,
                          completion_tokens=res.completion_tokens + batch_result.completion_tokens)
        if res is None or parsed is None:
            _trace(
                trace_sink, "judge_error", **trace_fields,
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
                    prompt_version=prompt_version,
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

        _trace(
            trace_sink,
            "judge",
            **trace_fields,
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

        if not catalog and verify_model and spec.crop_verify and decision.is_hazard and bbox_norm:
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
                prompt_version=prompt_version,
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
        check_meter(spec, event, bbox_norm, trace_fields["lane"])
        return JudgeOutcome(event=event, raw_text=res.text, ok=True)

    coverage: dict[str, str] = {}
    groups: dict[str, str] = {}
    by_group: dict[str, list[SubItemSpec]] = {}

    def submit_batches(pool, grouped):
        return [
            pool.submit(_catalog_select, client, catalog_image, model,
                        group[offset:offset + CATALOG_BATCH_SIZE], ocr_text, trace_sink,
                        rules.conf_negative_min, group_lanes.get(group[0].item_code, "open"),
                        references or {}, signature, bool(verify_model))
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

    workers = max(5, concurrency + 2) if catalog else concurrency
    with ThreadPoolExecutor(max_workers=workers) as pool:
        open_future = None
        region_futures = []
        fallback_futures = []
        if catalog:
            available = catalog
            groups = {spec.item_code: spec.item_name for spec in available if spec.item_code != "ADDITIONAL"}
            lanes = {name: dimension_specs(available, name) for name in DIMENSION_GROUPS}
            common = dict(
                client=client, model=model, prepared=prepared, frame_ref=frame_ref, rules=rules,
                store=store, network_mode=network_mode, trace=trace_sink,
            )
            _trace(trace_sink, "five_way_dispatch", routes=[*lanes, "open"], scoped_codes=scoped_codes)
            scene_future = pool.submit(_scan_dimensions, client, work_bytes, model, trace_sink)
            open_future = pool.submit(
                _open_inspection, **common, image=work_bytes, text="", groups=groups,
                matched_groups=[], specs=available if scoped_codes else (), strict_codes=scoped_codes,
            )
            scan, scene_ok = scene_future.result()
            catalog_image, ocr_text = prepare_text(work_bytes, scan.text)
            group_ok = _match_catalog_groups(client, catalog_image, model, scan, groups, trace_sink)
            states = {
                name: getattr(scan.dimensions, name) for name in lanes
            } if scan.dimensions else {}
            matched_codes = set(groups) if scoped_codes else set(scan.groups)
            scan_ok = scene_ok and group_ok
            for spec in available:
                if spec.item_code in matched_codes:
                    by_group.setdefault(spec.item_code, []).append(spec)
            for name, items in lanes.items():
                for spec in items:
                    if spec.item_code in matched_codes:
                        group_lanes.setdefault(spec.item_code, name)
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
                    region=rect, target=target, specs=available if scoped_codes else related,
                    strict_codes=scoped_codes,
                ))

            specs = collect_batches(group_futures)
            for name, items in lanes.items():
                if scoped_codes and not items:
                    continue
                lane_groups = {spec.item_code: spec.item_name for spec in items}
                matched = {code: title for code, title in lane_groups.items() if code in matched_codes}
                state = states.get(name)
                no_target = state is not None and state.status == "not_visible" and not matched
                _trace(trace_sink, "dimension_route", lane=name, dimension=name,
                       state=state.status if state else "unclear",
                       groups=list(matched), group_names=matched, skipped=no_target)
                if no_target and not scoped_codes:
                    continue
                fallback_futures.append(pool.submit(
                    _open_inspection, **common, image=catalog_image, text=ocr_text,
                    groups=lane_groups, matched_groups=matched, dimension=name,
                    specs=items if scoped_codes else tuple(spec for spec in items if spec.item_code in matched),
                    strict_codes=scoped_codes,
                    checked_findings=[
                        (judgment.title or spec.sub_name, judgment.bbox)
                        for spec in items if (judgment := initial_judgments.get(spec))
                        and judgment.present and not judgment.undecidable
                    ],
                ))

        _trace(
            trace_sink,
            "dispatch",
            sub_items=[spec.sub_code for spec in specs],
            prompt_version=prompt_version,
            concurrency=concurrency,
            verify_model=verify_model,
        )

        outcomes = list(pool.map(run_one, specs))
        if catalog:
            regional = [outcome for future in region_futures for outcome in future.result()]
            open_outcomes = open_future.result()
            for future in fallback_futures:
                open_outcomes.extend(future.result())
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
            metered = {(spec.item_code, spec.sub_code): spec for spec in available if spec.meter_range}
            meter_found = []
            for outcome in (*regional, *open_outcomes):
                verdict = outcome.event.verdict
                spec = metered.get((verdict.check_item_code, verdict.sub_item_code))
                if spec and verdict.is_hazard:
                    lane = verdict.inspection.dimension if verdict.inspection else None
                    meter_found.append((spec, outcome.event, _first_bbox(outcome),
                                        lane or group_lanes.get(spec.item_code, "open")))
            list(pool.map(lambda args: check_meter(*args), meter_found))
            for outcome in outcomes:
                verdict = outcome.event.verdict
                if (verdict.check_item_code, verdict.sub_item_code) in metered:
                    code = f"{verdict.check_item_code}/{verdict.sub_item_code}"
                    coverage[code] = (
                        "hazard" if verdict.is_hazard
                        else "uncertain" if verdict.need_manual_review else "absent"
                    )
            outcomes.extend(regional)
            findings = [
                outcome for outcome in open_outcomes
                if outcome.event.verdict.check_item_name != "未见明显异常"
            ]
            outcomes.extend(findings)
            if verify_model:
                spec_by_code = {(spec.item_code, spec.sub_code): spec for spec in available}
                verification = [
                    pool.submit(verify_outcome, outcome, spec_by_code.get((
                        outcome.event.verdict.check_item_code, outcome.event.verdict.sub_item_code,
                    )))
                    for outcome in outcomes if outcome.ok and outcome.event.verdict.is_hazard
                ]
                for future in verification:
                    future.result()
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
                    "人、机、料、环定位或大项匹配未完成，已继续开放补查。" if not scan_ok
                    else f"目录中有 {len(missing)} 项未完成，请重试或人工核查。"
                )
                outcomes.append(_inspection_notice(
                    store=store, frame_ref=frame_ref, image=work_bytes,
                    model=model, rules=rules, network_mode=network_mode,
                    details=InspectionFinding(origin="catalog_incomplete", route="catalog"),
                    reason=reason, error=reason,
                ))
            if any(state.status == "unclear" for state in states.values()):
                outcomes.append(_inspection_notice(
                    store=store, frame_ref=frame_ref, image=work_bytes,
                    model=model, rules=rules, network_mode=network_mode,
                    details=InspectionFinding(origin="insufficient_evidence", route="catalog"),
                    reason="照片中部分场景看不清，需要核实或补拍。",
                ))
            if not outcomes:
                outcomes.extend(open_outcomes)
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
                    ) or (not scan.focus_regions and 250 <= center_x <= 750 and 250 <= center_y <= 750)
            _trace(trace_sink, "finding_origins", findings=[
                {"event_id": outcome.event.event_id, "origin": outcome.event.verdict.inspection.origin,
                 "route": outcome.event.verdict.inspection.route,
                 "dimension": outcome.event.verdict.inspection.dimension,
                 "group": outcome.event.verdict.check_item_code,
                 "sub": outcome.event.verdict.sub_item_code}
                for outcome in outcomes
                if outcome.event.verdict.inspection is not None
            ])

    if catalog:
        for lane in (*DIMENSION_GROUPS, "open"):
            _trace(trace_sink, "lane_check_done", lane=lane)
    before = sum(1 for o in outcomes if o.ok and o.event.verdict.is_hazard)
    arbitrate_outcomes(
        outcomes,
        prefer_catalog=bool(catalog),
    )
    after = sum(1 for o in outcomes if o.ok and o.event.verdict.is_hazard)
    if before != after:
        _trace(
            trace_sink,
            "arbitrate",
            iou_threshold=0.5,
            contain_threshold=0.7,
            hazards_before=before,
            hazards_after=after,
            demoted=[
                o.event.verdict.sub_item_code
                for o in outcomes
                if o.event.verdict.reason.startswith("[重复判定")
            ],
        )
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
