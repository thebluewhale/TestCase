import base64
import hashlib
import json
import mimetypes
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from review_anomaly_v3.config import Config
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.settings import Settings

PROMPT = (
    "This is a capability smoke test, not a quality certification. Describe only what is visible "
    "or audible in this input. Return a JSON object with summary (string), objects (array of "
    "strings), and limitations (array of strings). Do not infer defects from the test request."
)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str
    objects: list[str]
    limitations: list[str]


def summarize_tracks(response) -> dict:
    tracks = []
    for result_index, annotation in enumerate(response.annotation_results):
        if annotation.error.code:
            raise ValueError(
                f"Video annotation error {annotation.error.code}: {annotation.error.message}"
            )
        for index, track in enumerate(annotation.object_annotations):
            times = [frame.time_offset.total_seconds() for frame in track.frames]
            boxes = [
                [
                    f.normalized_bounding_box.left,
                    f.normalized_bounding_box.top,
                    f.normalized_bounding_box.right,
                    f.normalized_bounding_box.bottom,
                ]
                for f in track.frames
            ]
            tracks.append(
                {
                    "track_id": f"annotation-{result_index}-track-{index}",
                    "entity_id_metadata": track.entity.entity_id,
                    "description": track.entity.description,
                    "confidence": track.confidence,
                    "times_sec": times,
                    "boxes": boxes,
                    "intervals_sec": [b - a for a, b in zip(times, times[1:], strict=False)],
                    "areas": [(b[2] - b[0]) * (b[3] - b[1]) for b in boxes],
                }
            )
    return {
        "track_count": len(tracks),
        "tracks": tracks,
        "shot_count": sum(len(a.shot_annotations) for a in response.annotation_results),
        "quality_gate": "not_evaluated",
        "limitation": "Track counts and intervals are observations, not detection accuracy.",
    }


def run_smoke(provider: str, media: Path, output: Path, config: Config, settings: Settings) -> dict:
    if not settings.project:
        raise ValueError("ANOMALY_V3_PROJECT is required for live smoke tests")
    if not media.is_file() or media.stat().st_size > config.cloud.max_inline_bytes:
        raise ValueError("Smoke media must exist and fit max_inline_bytes")
    output.mkdir(parents=True, exist_ok=False)
    clock = time.perf_counter()
    mime = mimetypes.guess_type(media.name)[0] or "application/octet-stream"
    record = {
        "provider": provider,
        "project": settings.project,
        "source_sha256": sha256_file(media),
        "source_name": media.name,
        "started_at": datetime.now(UTC).isoformat(),
        "status": "running",
        "logical_requests": 0,
        "automatic_retries": 0,
        "config_sha256": config.digest(),
        "cost": None,
        "cost_note": "Unpriced; API usage is recorded, not an estimated bill.",
        "quality_gate": "not_evaluated",
    }
    write_json(output / "config_snapshot.json", config.model_dump(mode="json"))
    write_json(output / "request.json", record)
    try:
        import google.auth

        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        if provider == "video-intelligence":
            from google.cloud import videointelligence_v1 as vi

            record["region"] = settings.video_region
            record["sdk_version"] = version("google-cloud-videointelligence")
            record["features"] = ["SHOT_CHANGE_DETECTION", "OBJECT_TRACKING"]
            client = vi.VideoIntelligenceServiceClient(credentials=credentials)
            try:
                record["logical_requests"] = 1
                operation = client.annotate_video(
                    request={
                        "input_content": media.read_bytes(),
                        "location_id": settings.video_region,
                        "features": [vi.Feature.SHOT_CHANGE_DETECTION, vi.Feature.OBJECT_TRACKING],
                    },
                    retry=None,
                    timeout=config.cloud.request_timeout_sec,
                )
                record["operation_name"] = operation.operation.name
                write_json(output / "request.json", record)
                try:
                    response = operation.result(timeout=config.cloud.operation_timeout_sec)
                except TimeoutError:
                    record["status"] = "pending"
                    record["limitation"] = (
                        "Polling timeout; operation may still run. Do not resubmit."
                    )
                    return record
                write_json(
                    output / "raw_response.json", json.loads(type(response).to_json(response))
                )
                write_json(output / "observations.json", summarize_tracks(response))
            finally:
                client.transport.close()
        elif provider == "gemini":
            from google import genai
            from google.genai import types

            record.update(model=settings.gemini_model, region=settings.vertex_region)
            record["sdk_version"] = version("google-genai")
            record["prompt_sha256"] = hashlib.sha256(PROMPT.encode()).hexdigest()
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
                record["logical_requests"] = 1
                response = client.models.generate_content(
                    model=settings.gemini_model,
                    contents=[
                        types.Part.from_bytes(data=media.read_bytes(), mime_type=mime),
                        PROMPT,
                    ],
                    config=types.GenerateContentConfig(
                        temperature=0,
                        max_output_tokens=config.cloud.max_output_tokens,
                        response_mime_type="application/json",
                    ),
                )
            write_json(output / "raw_response.json", response.model_dump(mode="json"))
            record["usage"] = (
                response.usage_metadata.model_dump(mode="json") if response.usage_metadata else {}
            )
            _check_response(response.text, output)
        elif provider == "claude":
            import anthropic

            if mime not in ("image/png", "image/jpeg", "image/webp"):
                raise ValueError("Claude smoke accepts an extracted image, not a video")
            record.update(model=settings.claude_model, region=settings.vertex_region)
            record["sdk_version"] = version("anthropic")
            record["prompt_sha256"] = hashlib.sha256(PROMPT.encode()).hexdigest()
            with anthropic.AnthropicVertex(
                project_id=settings.project,
                region=settings.vertex_region,
                credentials=credentials,
                timeout=config.cloud.request_timeout_sec,
                max_retries=0,
            ) as client:
                record["logical_requests"] = 1
                response = client.messages.create(
                    model=settings.claude_model,
                    max_tokens=config.cloud.max_output_tokens,
                    tools=[
                        {
                            "name": "record_observation",
                            "description": "Record the visible observations and their limitations.",
                            "input_schema": Observation.model_json_schema(),
                        }
                    ],
                    tool_choice={"type": "tool", "name": "record_observation"},
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image",
                                    "source": {
                                        "type": "base64",
                                        "media_type": mime,
                                        "data": base64.b64encode(media.read_bytes()).decode(
                                            "ascii"
                                        ),
                                    },
                                },
                                {"type": "text", "text": PROMPT},
                            ],
                        }
                    ],
                )
            write_json(output / "raw_response.json", response.model_dump(mode="json"))
            record["usage"] = response.usage.model_dump(mode="json")
            blocks = [b for b in response.content if b.type == "tool_use"]
            if len(blocks) != 1 or blocks[0].name != "record_observation":
                raise ValueError("Missing or ambiguous observation tool result")
            if response.stop_reason != "tool_use":
                raise ValueError(f"Incomplete observation: {response.stop_reason}")
            result = Observation.model_validate(blocks[0].input)
            write_json(output / "observations.json", result.model_dump())
        else:
            raise ValueError("Unknown provider")
        record["status"] = "completed"
    except Exception as exc:
        record.update(status="failed", error_type=type(exc).__name__, error_message=str(exc)[:2500])
    finally:
        record["wall_time_sec"] = time.perf_counter() - clock
        write_json(output / "result.json", record)
    return record


def _check_response(text: str | None, output: Path) -> None:
    # No silent repair or empty-result fallback; malformed model output is a failed smoke.
    result = Observation.model_validate_json(text or "")
    write_json(output / "observations.json", result.model_dump())
