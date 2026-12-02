"""运行时配置。所有密钥与模型名只从 .env / 环境变量进入，代码内不硬编码。"""

from __future__ import annotations

import uuid
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .contracts import NetworkMode
from .paths import app_home, frontend_dist, is_frozen, resources_root

DEFAULT_BASE_URL = (
    "https://ws-8cl1ej8elduuovea.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
)

# opencode-go 订阅网关要求固定会话头；进程内复用一个即可
_OPENCODE_SESSION = uuid.uuid4().hex


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # 千炼（MaaS）网关 / opencode-go 订阅网关（OpenAI 兼容）
    maas_api_key: str = ""
    maas_base_url: str = DEFAULT_BASE_URL
    # maas = 千炼原生；opencode = opencode-go（需额外请求头，见 llm_extra_headers）
    llm_provider: str = "maas"

    # opencode-go 订阅网关（与千炼变量分开，避免环境变量串味）
    opencode_api_key: str = ""
    opencode_base_url: str = "https://opencode.ai/zen/go/v1"
    opencode_vision_model: str = ""
    opencode_verify_model: str = ""
    opencode_ocr_model: str = ""

    # 模型（详见 产品代码/数据与知识/config/models.yaml）
    maas_vision_model: str = "qwen3-vl-plus"
    maas_ocr_model: str = "qwen-vl-ocr"
    maas_text_model: str = "qwen3.8-flash"

    # 运行模式：online | degraded | offline | airgap
    network_mode: NetworkMode = NetworkMode.ONLINE

    # 判定阈值（与 产品代码/数据与知识/config/hazard_rules.yaml 保持一致）
    conf_drop: float = 0.45
    conf_review: float = 0.75

    # 请求
    request_timeout_s: int = 90
    max_retries: int = 2

    # 后台 worker（DB 任务表轮询）
    worker_enabled: bool = True
    worker_concurrency: int = 2
    worker_poll_interval: float = 1.0

    # 45 项试点（产品代码/数据与知识/config/pilot_check_items.yaml）
    check_items_pilot: bool = True

    # 图像质量门禁：模糊/过暗/过曝/对比度过低/分辨率过低 → 直接「需重拍」，不调用模型
    quality_gate_enabled: bool = True

    # ROI 裁剪复判：命中 产品代码/数据与知识/config/point_roi.yaml 时从原图裁出区域放大后再判
    roi_enabled: bool = True

    # OCR 读表（HZ-03）：命中 产品代码/数据与知识/config/meter_ranges.yaml 的点位才额外调一次 OCR
    meter_enabled: bool = True

    # crop-and-verify：对已判隐患且有 bbox 的子项，换模型复核一次
    verify_enabled: bool = True
    verify_model: str = "qwen3.5-omni-plus"

    # 图像/视频
    max_long_side: int = 1280   # 小目标（安全帽）需要足够分辨率，别压太狠
    video_fps: float = 0.5      # 视频抽帧频率（帧/秒）

    # 前端托管（单端口交付）
    serve_web: bool = True
    web_dist: Path = Field(default_factory=frontend_dist)
    port: int = 8000

    # 路径：数据写用户目录（打包后可写），配置与前端从资源目录读
    data_dir: Path = Field(default_factory=lambda: app_home() / "data")
    config_dir: Path = Field(default_factory=lambda: resources_root() / ("config" if is_frozen() else "产品代码/数据与知识/config"))

    def model_post_init(self, __context: object, /) -> None:
        # Key 优先级：环境变量/.env（已由 BaseSettings 读入）> 用户目录 config.json
        from .credentials import load_api_key, load_config

        cfg = load_config()
        provider = str(cfg.get("provider") or "").strip()
        if provider and self.llm_provider == "maas":
            self.llm_provider = provider
        if provider == "opencode":
            self.opencode_base_url = str(cfg.get("base_url") or self.opencode_base_url)
            self.opencode_vision_model = str(cfg.get("vision_model") or "")
            self.opencode_verify_model = str(cfg.get("verify_model") or "")
            self.opencode_ocr_model = str(cfg.get("ocr_model") or "")
            if not self.opencode_api_key:
                self.opencode_api_key = str(cfg.get("api_key") or "")
        if not self.maas_api_key:
            key = load_api_key()
            if key:
                self.maas_api_key = key

        # Explicit desktop preferences override defaults and environment on restart.
        import json
        path = self.data_dir / "api-settings.json"
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            allowed = {"llm_provider", "maas_api_key", "maas_base_url", "maas_vision_model",
                       "maas_ocr_model", "verify_model", "verify_enabled", "opencode_base_url",
                       "opencode_api_key", "opencode_vision_model", "opencode_ocr_model",
                       "opencode_verify_model"}
            for name in allowed & saved.keys():
                setattr(self, name, saved[name])

    @property
    def has_key(self) -> bool:
        return bool(self.active_key.strip())

    @property
    def use_opencode(self) -> bool:
        return self.llm_provider.strip().lower() == "opencode"

    @property
    def active_key(self) -> str:
        return (self.opencode_api_key if self.use_opencode else self.maas_api_key).strip()

    @property
    def active_base_url(self) -> str:
        return (self.opencode_base_url if self.use_opencode else self.maas_base_url).strip()

    @property
    def active_vision_model(self) -> str:
        if self.use_opencode and self.opencode_vision_model.strip():
            return self.opencode_vision_model.strip()
        return self.maas_vision_model

    @property
    def active_verify_model(self) -> str:
        if self.use_opencode and self.opencode_verify_model.strip():
            return self.opencode_verify_model.strip()
        return self.verify_model

    @property
    def active_ocr_model(self) -> str:
        if self.use_opencode and self.opencode_ocr_model.strip():
            return self.opencode_ocr_model.strip()
        return self.maas_ocr_model

    @property
    def llm_extra_headers(self) -> dict[str, str]:
        """opencode-go 网关要求 UA + 会话头，否则 Cloudflare 403 / 400。"""
        if self.llm_provider.strip().lower() != "opencode":
            return {}
        return {
            "User-Agent": "opencode/0.15.0",
            "x-opencode-session": _OPENCODE_SESSION,
            "HTTP-Referer": "http://127.0.0.1:8000",
        }

    @property
    def masked_key(self) -> str:
        key = self.maas_api_key.strip()
        if len(key) < 12:
            return "***"
        return f"{key[:7]}***{key[-4:]}"

    def require_key(self) -> str:
        if not self.has_key:
            raise RuntimeError(
                "未配置 MAAS_API_KEY。请复制 .env.example 为 .env 并填入密钥。"
            )
        return self.maas_api_key.strip()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
