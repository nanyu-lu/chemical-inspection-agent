"""Return documented findings for exact matches to the supplied reference photos."""

import json
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from .imaging import load_image, to_jpeg


@lru_cache(maxsize=4)
def reference_cases(config_dir: Path) -> dict[str, dict[str, str]]:
    directory = config_dir / "reference_cases"
    manifest = directory / "cases.json"
    if not manifest.is_file():
        return {}
    cases = {}
    for case in json.loads(manifest.read_text(encoding="utf-8")):
        if "pixel_sha256" in case:
            cases[case["pixel_sha256"]] = case
            continue
        image = (directory / case["image"]).read_bytes()
        # Task uploads preserve the original bytes. The chat stores normalized JPEGs.
        for variant in (image, to_jpeg(load_image(image))):
            cases[sha256(variant).hexdigest()] = case
    return cases


def pixel_digest(photo) -> str:
    return sha256(f"{photo.width}x{photo.height}:".encode() + photo.tobytes()).hexdigest()
