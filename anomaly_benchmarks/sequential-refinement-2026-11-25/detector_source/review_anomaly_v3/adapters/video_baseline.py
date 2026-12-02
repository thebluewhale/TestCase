"""One Video Intelligence request per directory, with saved-operation polling on resume."""

import json
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from review_anomaly_v3.io import sha256_file, write_json


def request_video(media: Path, output: Path, project: str, region: str) -> dict:
    if not project or not region or not media.is_file() or media.stat().st_size > 20 * 1024**2:
        raise ValueError("Explicit project/region and media <=20 MiB required")
    digest = sha256_file(media)
    is_new = not output.exists()
    if is_new:
        output.mkdir(parents=True, exist_ok=False)
        record = {
            "status": "prepared",
            "source_sha256": digest,
            "project": project,
            "region": region,
            "model": "builtin/stable",
            "logical_requests": 0,
            "automatic_submission_retries": 0,
            "poll_sessions": 0,
            "features": ["SHOT_CHANGE_DETECTION", "OBJECT_TRACKING"],
            "started_at": datetime.now(UTC).isoformat(),
            "actual_cost_usd": None,
        }
        write_json(output / "request.json", record)
    else:
        record = json.loads((output / "request.json").read_text())
        if (record["source_sha256"], record["project"], record["region"]) != (
            digest,
            project,
            region,
        ):
            raise ValueError("Existing request belongs to different media/project/region")
        if record["status"] == "completed":
            if sha256_file(output / "raw_response.json") != record["response_sha256"]:
                raise ValueError("Saved response changed")
            return record
        if not record.get("operation_name"):
            raise RuntimeError(
                "No saved operation ID; submission may be ambiguous. Never auto-resubmit."
            )
    clock = time.perf_counter()
    client = None
    try:
        import google.auth
        from google.api_core import operation as operations
        from google.cloud import videointelligence_v1 as vi

        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        credentials = credentials.with_quota_project(project)
        client = vi.VideoIntelligenceServiceClient(credentials=credentials)
        record["sdk_version"] = version("google-cloud-videointelligence")
        if is_new:
            record.update(status="submitting", logical_requests=1)
            write_json(output / "request.json", record)
            operation = client.annotate_video(
                request={
                    "input_content": media.read_bytes(),
                    "location_id": region,
                    "features": [vi.Feature.SHOT_CHANGE_DETECTION, vi.Feature.OBJECT_TRACKING],
                    "video_context": {
                        "object_tracking_config": {"model": "builtin/stable"},
                        "shot_change_detection_config": {"model": "builtin/stable"},
                    },
                },
                retry=None,
                timeout=60,
            )
            record["operation_name"] = operation.operation.name
        else:
            state = client.transport.operations_client.get_operation(
                name=record["operation_name"], retry=None, timeout=60
            )
            operation = operations.from_gapic(
                state,
                client.transport.operations_client,
                vi.AnnotateVideoResponse,
                vi.AnnotateVideoProgress,
            )
        record.update(status="pending", poll_sessions=record["poll_sessions"] + 1)
        write_json(output / "request.json", record)
        response = operation.result(timeout=45)
        raw = json.loads(type(response).to_json(response))
        write_json(output / "raw_response.json", raw)
        record["response_sha256"] = sha256_file(output / "raw_response.json")
        for annotation in response.annotation_results:
            if annotation.error.code:
                raise ValueError(
                    f"Annotation error {annotation.error.code}: {annotation.error.message}"
                )
        record["status"] = "completed"
    except TimeoutError:
        record["status"] = "pending" if record.get("operation_name") else "submission_unknown"
    except Exception as exc:
        record.update(
            status="failed" if record.get("operation_name") else "submission_unknown",
            error_type=type(exc).__name__,
            error=str(exc)[:1500],
        )
    finally:
        record["last_session_sec"] = time.perf_counter() - clock
        record["total_session_sec"] = (
            record.get("total_session_sec", 0) + record["last_session_sec"]
        )
        write_json(output / "request.json", record)
        if client:
            client.transport.close()
    return record
