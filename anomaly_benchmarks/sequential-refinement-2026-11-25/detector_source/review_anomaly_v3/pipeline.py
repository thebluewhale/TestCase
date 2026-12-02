import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import av

from review_anomaly_v3 import __version__
from review_anomaly_v3.config import Config
from review_anomaly_v3.evidence.build import audio_evidence, crop_evidence
from review_anomaly_v3.ingest.media import MediaError, decode_media
from review_anomaly_v3.io import contained_path, sha256_file, write_json
from review_anomaly_v3.report.html import render_html
from review_anomaly_v3.schemas.models import Box, Coverage, Execution, Report, review_status

CHECKS = [
    "audio",
    "visual_quality",
    "object_temporal",
    "structure",
    "texture",
    "physical_interaction",
]


def inspect_media(
    path: Path,
    output: Path,
    config: Config,
    crop: Box | None = None,
    profile: str = "foundation",
    object_api: Path | None = None,
    object_seed_api: Path | None = None,
    structure_settings=None,
    structure_replay: Path | None = None,
    texture_settings=None,
    texture_replay: Path | None = None,
    physical_settings=None,
    physical_replay: Path | None = None,
) -> Report:
    if profile not in (
        "foundation",
        "visual_quality",
        "audio_quality",
        "object_temporal",
        "structure",
        "texture",
        "physical_interaction",
    ):
        raise ValueError("Unknown analysis profile")
    if profile in (
        "visual_quality",
        "object_temporal",
        "structure",
        "texture",
        "physical_interaction",
    ) and (crop is not None or config.evidence.sample_times_sec is not None):
        raise ValueError("Automatic visual analysis does not accept target boxes or timestamps")
    output.mkdir(parents=True, exist_ok=False)
    started = datetime.now(UTC).isoformat()
    clock = time.perf_counter()
    source, evidence, error_code, error_message = None, [], None, None
    timings = {}
    limitations = [
        "PHASE_0_ONLY: 증거 처리 기반이며 결함 검출·멀티모달 판독을 수행하지 않았습니다.",
        "시간 표본 프레임만 리포트에 포함합니다. 전체 프레임을 검사했다는 의미가 아닙니다.",
    ]
    try:
        decoded = decode_media(path, output, config)
        timings["decode"] = time.perf_counter() - clock
        source, evidence = decoded.manifest, decoded.evidence
        evidence_clock = time.perf_counter()
        if crop:
            evidence += [crop_evidence(output, f, crop) for f in list(evidence)]
        evidence += audio_evidence(output, source, config)
        timings["evidence"] = time.perf_counter() - evidence_clock
        limitations += source.limitations
        if decoded.audio_error:
            error_code, error_message = (
                decoded.audio_error,
                "오디오 처리 실패; 영상 근거는 보존합니다.",
            )
    except (MediaError, av.error.FFmpegError) as exc:
        error_code = getattr(exc, "code", "DECODE_FAILED")
        error_message = str(exc)
    coverage = [
        Coverage(
            check_id=check,
            execution="unsupported",
            observability="not_verifiable",
            reason="DETECTOR_NOT_IMPLEMENTED",
        )
        for check in CHECKS
    ]
    if source and source.audio is None and error_code is None:
        coverage[0] = Coverage(
            check_id="audio",
            execution="completed",
            observability="not_applicable",
            reason="NO_AUDIO_STREAM",
        )
    if error_code:
        coverage.append(
            Coverage(
                check_id="media_ingest",
                execution="failed",
                observability="not_verifiable",
                reason=error_code,
            )
        )
    else:
        coverage.append(
            Coverage(
                check_id="evidence_ingest",
                required=False,
                execution="completed",
                observability="verifiable",
                reason="EVIDENCE_ONLY_NOT_INSPECTION",
                inspected_times_sec=[e.source_time_sec for e in evidence if e.kind == "frame"],
            )
        )
    findings = []
    visual_incomplete = False
    if profile == "visual_quality":
        limitations = [item for item in limitations if not item.startswith("PHASE_0_ONLY")]
        if source is not None:
            visual_clock = time.perf_counter()
            try:
                from review_anomaly_v3.visual_pipeline import visual_review

                if config.visual is None:
                    raise MediaError("VISUAL_CONFIG_REQUIRED", "화질 검사 설정이 필요합니다.")
                findings, visual_evidence, visual_coverage, notes, visual_incomplete = (
                    visual_review(path, output, source, config.visual)
                )
                evidence += visual_evidence
                coverage[1] = visual_coverage
                limitations += notes
            except (MediaError, av.error.FFmpegError, ValueError) as exc:
                visual_incomplete = True
                code = getattr(exc, "code", "VISUAL_ANALYSIS_FAILED")
                coverage[1] = Coverage(
                    check_id="visual_quality",
                    execution="failed",
                    observability="not_verifiable",
                    reason=code,
                )
                error_code = error_code or code
                error_message = str(exc)
                limitations.append(f"화질 검사 실패: {code}")
            timings["visual_analysis"] = time.perf_counter() - visual_clock
        else:
            coverage[1] = Coverage(
                check_id="visual_quality",
                execution="skipped",
                observability="not_verifiable",
                reason="MEDIA_INGEST_FAILED",
            )
    audio_incomplete = False
    if profile == "audio_quality":
        limitations = [item for item in limitations if not item.startswith("PHASE_0_ONLY")]
        if error_code or source is None:
            coverage[0] = Coverage(
                check_id="audio",
                execution="failed",
                observability="not_verifiable",
                reason=error_code or "MEDIA_INGEST_FAILED",
            )
        elif source.audio is not None:
            audio_clock = time.perf_counter()
            try:
                from review_anomaly_v3.audio_pipeline import audio_review

                findings, audio_items, coverage[0], notes, audio_incomplete = audio_review(
                    output, source, config
                )
                evidence += audio_items
                limitations += notes
            except (MediaError, ValueError, OSError) as exc:
                audio_incomplete = True
                error_code = getattr(exc, "code", "AUDIO_ANALYSIS_FAILED")
                error_message = str(exc)
                coverage[0] = Coverage(
                    check_id="audio",
                    execution="failed",
                    observability="not_verifiable",
                    reason=error_code,
                )
            timings["audio_analysis"] = time.perf_counter() - audio_clock
    object_incomplete = False
    if profile == "object_temporal":
        limitations = [item for item in limitations if not item.startswith("PHASE_0_ONLY")]
        object_clock = time.perf_counter()
        try:
            from review_anomaly_v3.object_pipeline import object_review

            if source is None or object_api is None:
                raise ValueError("Decoded media and a hash-bound API directory are required")
            findings, object_items, coverage[2], notes, object_incomplete = object_review(
                path, output, source, config, object_api, object_seed_api
            )
            evidence += object_items
            limitations += notes
        except (ValueError, OSError, KeyError, TypeError, av.error.FFmpegError) as exc:
            object_incomplete = True
            error_code, error_message = "OBJECT_ANALYSIS_FAILED", str(exc)
            coverage[2] = Coverage(
                check_id="object_temporal",
                execution="failed",
                observability="not_verifiable",
                reason=error_code,
            )
        timings["object_analysis"] = time.perf_counter() - object_clock
    structure_incomplete = False
    if profile == "structure":
        limitations = [item for item in limitations if not item.startswith("PHASE_0_ONLY")]
        structure_clock = time.perf_counter()
        try:
            from review_anomaly_v3.settings import Settings
            from review_anomaly_v3.structure_pipeline import structure_review

            if source is None:
                raise ValueError("STRUCTURE_MEDIA_INGEST_FAILED")
            findings, structure_items, coverage[3], notes, structure_incomplete = structure_review(
                path, output, source, config, structure_settings or Settings(), structure_replay
            )
            evidence += structure_items
            limitations += notes
        except (ValueError, OSError, KeyError, TypeError, av.error.FFmpegError) as exc:
            structure_incomplete = True
            error_code, error_message = "STRUCTURE_ANALYSIS_FAILED", str(exc)
            coverage[3] = Coverage(
                check_id="structure",
                execution="failed",
                observability="not_verifiable",
                reason=error_code,
            )
        timings["structure_analysis"] = time.perf_counter() - structure_clock
    texture_incomplete = False
    if profile == "texture":
        limitations = [item for item in limitations if not item.startswith("PHASE_0_ONLY")]
        texture_clock = time.perf_counter()
        try:
            from review_anomaly_v3.settings import Settings
            from review_anomaly_v3.texture_pipeline import texture_review

            if source is None:
                raise ValueError("TEXTURE_MEDIA_INGEST_FAILED")
            findings, texture_items, coverage[4], notes, texture_incomplete = texture_review(
                path, output, source, config, texture_settings or Settings(), texture_replay
            )
            evidence += texture_items
            limitations += notes
        except (ValueError, OSError, KeyError, TypeError, av.error.FFmpegError) as exc:
            texture_incomplete = True
            error_code, error_message = "TEXTURE_ANALYSIS_FAILED", str(exc)
            coverage[4] = Coverage(
                check_id="texture",
                execution="failed",
                observability="not_verifiable",
                reason=error_code,
            )
        timings["texture_analysis"] = time.perf_counter() - texture_clock
    physical_incomplete = False
    if profile == "physical_interaction":
        limitations = [item for item in limitations if not item.startswith("PHASE_0_ONLY")]
        physical_clock = time.perf_counter()
        try:
            from review_anomaly_v3.physical_pipeline import physical_review
            from review_anomaly_v3.settings import Settings

            if source is None:
                raise ValueError("PHYSICAL_MEDIA_INGEST_FAILED")
            findings, physical_items, coverage[5], notes, physical_incomplete = physical_review(
                path, output, source, config, physical_settings or Settings(), physical_replay
            )
            evidence += physical_items
            limitations += notes
        except (ValueError, OSError, KeyError, TypeError, av.error.FFmpegError) as exc:
            physical_incomplete = True
            error_code, error_message = "PHYSICAL_ANALYSIS_FAILED", str(exc)
            coverage[5] = Coverage(
                check_id="physical_interaction",
                execution="failed",
                observability="not_verifiable",
                reason=error_code,
            )
        timings["physical_analysis"] = time.perf_counter() - physical_clock
    report = Report(
        profile=profile,
        input=source,
        findings=findings,
        evidence=evidence,
        coverage=coverage,
        review_status=review_status(coverage, findings),
        limitations=limitations,
        execution=Execution(
            run_id=uuid.uuid4().hex,
            pipeline_version=__version__,
            config_sha256=config.digest(),
            started_at=started,
            status=("partial" if source else "failed")
            if error_code
            or visual_incomplete
            or audio_incomplete
            or object_incomplete
            or structure_incomplete
            or texture_incomplete
            or physical_incomplete
            else "succeeded",
            timings_sec=timings,
            error_code=error_code,
            error_message=error_message,
        ),
    )
    html_clock = time.perf_counter()
    html, omitted = render_html(report, output, config.evidence.max_html_bytes)
    if len(html.encode()) > config.evidence.max_html_bytes:
        raise MediaError("HTML_LIMIT_TOO_SMALL", "HTML 최소 메타데이터가 설정 상한을 초과했습니다.")
    (output / "report.html").write_text(html)
    if omitted:
        report.limitations.append("HTML_EMBED_LIMIT: " + ", ".join(omitted))
    report.execution.timings_sec["render"] = time.perf_counter() - html_clock
    report.execution.timings_sec["total_before_publication"] = time.perf_counter() - clock
    write_json(output / "config_snapshot.json", config.model_dump(mode="json"))
    write_json(output / "coverage.json", [c.model_dump(mode="json") for c in coverage])
    write_json(output / "execution.json", report.execution.model_dump(mode="json"))
    write_json(output / "report.json", report.model_dump(mode="json"))
    publish_manifest(output, report)
    return report


def publish_manifest(root: Path, report: Report) -> None:
    files = [
        {
            "path": p.relative_to(root).as_posix(),
            "sha256": sha256_file(p),
            "size_bytes": p.stat().st_size,
        }
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name != "manifest.json"
    ]
    write_json(
        root / "manifest.json",
        {
            "schema_version": "1.0",
            "run_id": report.execution.run_id,
            "source_sha256": report.input.sha256 if report.input else None,
            "files": files,
            "report": "report.json",
            "status": report.execution.status,
        },
    )


def validate_artifacts(root: Path) -> Report:
    import json

    manifest = json.loads((root / "manifest.json").read_text())
    listed = set()
    for item in manifest["files"]:
        path = contained_path(root, item["path"])
        if item["path"] in listed:
            raise ValueError("Duplicate manifest path")
        listed.add(item["path"])
        if (
            not path.is_file()
            or sha256_file(path) != item["sha256"]
            or path.stat().st_size != item["size_bytes"]
        ):
            raise ValueError(f"Artifact hash mismatch: {item['path']}")
    if not {"report.json", "report.html", "execution.json", "coverage.json"}.issubset(listed):
        raise ValueError("Manifest is missing required report artifacts")
    report = Report.model_validate_json((root / "report.json").read_text())
    if (
        manifest["run_id"] != report.execution.run_id
        or manifest["status"] != report.execution.status
        or manifest["source_sha256"] != (report.input.sha256 if report.input else None)
    ):
        raise ValueError("Manifest identity does not match the report")
    for item in report.evidence:
        if item.path not in listed or sha256_file(contained_path(root, item.path)) != item.sha256:
            raise ValueError(f"Unresolved or modified evidence: {item.id}")
    return report
