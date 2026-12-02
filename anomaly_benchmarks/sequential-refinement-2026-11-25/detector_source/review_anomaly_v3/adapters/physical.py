"""Bounded chronological interaction requests, raw evidence and hash-bound replay."""

import hashlib
import json
import time
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from review_anomaly_v3.config import Config
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.observations.physical import (
    DISCOVER_PROMPT,
    PROMPT_VERSION,
    REVIEW_PROMPT,
    Discovery,
    PhysicalObservation,
    parse_response,
)
from review_anomaly_v3.settings import Settings


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def generate(images: list[Path], request: dict, prompt: str, schema: dict) -> dict:
    import google.auth
    from google import genai
    from google.genai import types

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    with genai.Client(
        vertexai=True,
        project=request["project"],
        location=request["region"],
        credentials=credentials,
        http_options=types.HttpOptions(
            timeout=int(request["timeout_sec"] * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    ) as client:
        contents = []
        for path, frame in zip(images, request["context"]["frames"], strict=True):
            contents += [
                json.dumps({"frame_index": frame["index"], "time_sec": frame["time_sec"]}),
                types.Part.from_bytes(data=path.read_bytes(), mime_type="image/png"),
            ]
        contents.append(json.dumps(request["context"], ensure_ascii=False))
        response = client.models.generate_content(
            model=request["model"],
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=prompt,
                max_output_tokens=request["max_output_tokens"],
                response_mime_type="application/json",
                response_json_schema=schema,
            ),
        )
    return response.model_dump(mode="json")


def request_physical(
    images: list[Path],
    output: Path,
    identity: dict,
    context: dict,
    stage: str,
    config: Config,
    settings: Settings,
    replay: Path | None = None,
) -> dict:
    if stage not in ("discover", "review") or not images or len(images) != len(context["frames"]):
        raise ValueError("PHYSICAL_INVALID_REQUEST")
    output.mkdir(parents=True, exist_ok=False)
    prompt = DISCOVER_PROMPT if stage == "discover" else REVIEW_PROMPT
    schema = (Discovery if stage == "discover" else PhysicalObservation).model_json_schema()
    request = {
        "identity": identity,
        "context": context,
        "stage": stage,
        "images_sha256": [sha256_file(p) for p in images],
        "provider": "vertex-gemini",
        "project": settings.project,
        "region": settings.vertex_region,
        "model": settings.physical_model,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": digest(prompt),
        "schema_sha256": digest(schema),
        "max_output_tokens": config.physical.max_output_tokens,
        "timeout_sec": config.cloud.request_timeout_sec,
        "automatic_retries": 0,
    }
    write_json(output / "request.json", request)
    (output / "prompt.txt").write_text(prompt)
    write_json(output / "response.schema.json", schema)
    record = {
        "status": "failed",
        "stage": stage,
        "request_sha256": digest(request),
        "started_at": datetime.now(UTC).isoformat(),
        "replayed": replay is not None,
        "logical_requests": 0,
        "actual_cost": None,
    }
    clock = time.perf_counter()
    try:
        if sum(p.stat().st_size for p in images) > config.cloud.max_inline_bytes:
            raise ValueError("PHYSICAL_INLINE_LIMIT")
        if replay is not None:
            prior = json.loads((replay / "result.json").read_text())
            saved = json.loads((replay / "request.json").read_text())
            if saved != request or prior["request_sha256"] != digest(request):
                raise ValueError("PHYSICAL_REPLAY_REQUEST_MISMATCH")
            if prior["status"] != "completed":
                raise ValueError("PHYSICAL_REPLAY_NOT_COMPLETED")
            raw_path = replay / "raw_response.json"
            if sha256_file(raw_path) != prior["raw_sha256"]:
                raise ValueError("PHYSICAL_REPLAY_HASH_MISMATCH")
            raw = json.loads(raw_path.read_text())
            record["original_sdk_version"] = prior.get(
                "sdk_version", prior.get("original_sdk_version")
            )
        else:
            if not settings.project or not settings.physical_model:
                raise ValueError("PHYSICAL_PROJECT_MODEL_REQUIRED")
            try:
                record["sdk_version"] = version("google-genai")
            except PackageNotFoundError:
                record["sdk_version"] = None
            record["logical_requests"] = 1
            write_json(output / "result.json", {**record, "status": "submitting"})
            raw = generate(images, request, prompt, schema)
        write_json(output / "raw_response.json", raw)
        record["raw_sha256"] = sha256_file(output / "raw_response.json")
        record["model_version"] = raw.get("model_version")
        record["usage_metadata"] = raw.get("usage_metadata")
        observation = parse_response(raw, stage, context["frames"])
        record.update(status="completed", observation=observation.model_dump(mode="json"))
    except Exception as exc:
        record["error_type"] = type(exc).__name__
        code = getattr(exc, "code", None)
        record["provider_status_code"] = code if isinstance(code, (int, str)) else None
        record["error_code"] = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc).startswith("PHYSICAL_")
            else "PHYSICAL_REQUEST_OR_SCHEMA_FAILED"
        )
    record["elapsed_sec"] = time.perf_counter() - clock
    write_json(output / "result.json", record)
    return record
