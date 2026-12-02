"""One bounded image request, with hash-bound offline replay and no retry/fallback."""

import hashlib
import json
import time
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from review_anomaly_v3.config import Config
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.observations.structure import (
    PROMPT,
    PROMPT_VERSION,
    contract_schema,
    parse_response,
)
from review_anomaly_v3.settings import Settings


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def generate(image: Path, config: Config, settings: Settings) -> dict:
    import google.auth
    from google import genai
    from google.genai import types

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    with genai.Client(
        vertexai=True,
        project=settings.project,
        location=settings.vertex_region,
        credentials=credentials,
        http_options=types.HttpOptions(
            timeout=int(config.cloud.request_timeout_sec * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    ) as client:
        response = client.models.generate_content(
            model=settings.structure_model,
            contents=[types.Part.from_bytes(data=image.read_bytes(), mime_type="image/png")],
            config=types.GenerateContentConfig(
                system_instruction=PROMPT,
                max_output_tokens=config.structure.max_output_tokens,
                response_mime_type="application/json",
                response_json_schema=contract_schema(),
            ),
        )
    return response.model_dump(mode="json")


def request_frame(
    image: Path,
    output: Path,
    identity: dict,
    config: Config,
    settings: Settings,
    replay: Path | None = None,
) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    request = {
        "identity": identity,
        "image_sha256": sha256_file(image),
        "provider": "vertex-gemini",
        "project": settings.project,
        "region": settings.vertex_region,
        "model": settings.structure_model,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": digest(PROMPT),
        "schema_sha256": digest(contract_schema()),
        "max_output_tokens": config.structure.max_output_tokens,
        "timeout_sec": config.cloud.request_timeout_sec,
        "automatic_retries": 0,
    }
    write_json(output / "request.json", request)
    (output / "prompt.txt").write_text(PROMPT)
    write_json(output / "response.schema.json", contract_schema())
    record = {
        "status": "failed",
        "request_sha256": digest(request),
        "started_at": datetime.now(UTC).isoformat(),
        "replayed": replay is not None,
        "logical_requests": 0,
        "actual_cost": None,
    }
    clock = time.perf_counter()
    try:
        if image.stat().st_size > config.cloud.max_inline_bytes:
            raise ValueError("STRUCTURE_INLINE_LIMIT")
        if replay is not None:
            prior = json.loads((replay / "result.json").read_text())
            saved_request = json.loads((replay / "request.json").read_text())
            if saved_request != request or prior["request_sha256"] != digest(request):
                raise ValueError("STRUCTURE_REPLAY_REQUEST_MISMATCH")
            if prior["status"] != "completed":
                raise ValueError("STRUCTURE_REPLAY_NOT_COMPLETED")
            raw_path = replay / "raw_response.json"
            if sha256_file(raw_path) != prior["raw_sha256"]:
                raise ValueError("STRUCTURE_REPLAY_HASH_MISMATCH")
            raw = json.loads(raw_path.read_text())
            record["original_sdk_version"] = prior.get("sdk_version")
        else:
            if not settings.project or not settings.structure_model:
                raise ValueError("STRUCTURE_PROJECT_MODEL_REQUIRED")
            try:
                record["sdk_version"] = version("google-genai")
            except PackageNotFoundError:
                record["sdk_version"] = None  # Core-only offline tests need no cloud SDK.
            record["logical_requests"] = 1
            # Preserve submission intent before network I/O. An interrupted call is never retried.
            write_json(output / "result.json", {**record, "status": "submitting"})
            raw = generate(image, config, settings)
        write_json(output / "raw_response.json", raw)
        record["raw_sha256"] = sha256_file(output / "raw_response.json")
        record["model_version"] = raw.get("model_version")
        record["usage_metadata"] = raw.get("usage_metadata")
        parsed = parse_response(raw)
        record.update(status="completed", observation=parsed.model_dump(mode="json"))
    except Exception as exc:
        # Provider failures must survive as explicit per-frame failures; don't log credentials.
        record["error_type"] = type(exc).__name__
        record["provider_status_code"] = getattr(exc, "code", None)
        if not isinstance(record["provider_status_code"], (int, str, type(None))):
            record["provider_status_code"] = None
        record["error_code"] = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc).startswith("STRUCTURE_")
            else "STRUCTURE_REQUEST_OR_SCHEMA_FAILED"
        )
    record["elapsed_sec"] = time.perf_counter() - clock
    write_json(output / "result.json", record)
    return record
