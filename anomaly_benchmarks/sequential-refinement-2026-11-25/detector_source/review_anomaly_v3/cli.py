import argparse
import json
import sys
from pathlib import Path

from review_anomaly_v3.config import load_config
from review_anomaly_v3.io import write_json


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Anomaly v3 — evidence and unconfirmed visual/audio-quality candidates"
    )
    root.add_argument("--config", type=Path)
    sub = root.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("inspect", help="Decode original media and write JSON/offline HTML")
    inspect.add_argument("input", type=Path)
    inspect.add_argument("--output", type=Path, required=True)
    inspect.add_argument("--crop", help="Optional normalized x_min,y_min,x_max,y_max")
    inspect.add_argument(
        "--at", help="Comma-separated source times; first frame at/after each time"
    )
    visual = sub.add_parser(
        "analyze-visual", help="Automatically scan original video for visual-quality candidates"
    )
    visual.add_argument("input", type=Path)
    visual.add_argument("--output", type=Path, required=True)
    audio = sub.add_parser(
        "analyze-audio", help="Scan native video audio for unconfirmed candidates"
    )
    audio.add_argument("input", type=Path)
    audio.add_argument("--output", type=Path, required=True)
    tracking = sub.add_parser(
        "track-objects", help="LIVE object/shot API request; resume saved operations"
    )
    tracking.add_argument("input", type=Path)
    tracking.add_argument("--output", type=Path, required=True)
    tracking.add_argument("--project", required=True)
    tracking.add_argument("--region", default="asia-east1")
    objects = sub.add_parser(
        "analyze-objects", help="Object candidates from a saved, verified API run"
    )
    objects.add_argument("input", type=Path)
    objects.add_argument("--api-dir", type=Path, required=True)
    objects.add_argument(
        "--seed-dir", type=Path, help="Optional first-frame discovery for appearance tracking"
    )
    objects.add_argument("--output", type=Path, required=True)
    structure = sub.add_parser(
        "analyze-structure", help="LIVE bounded static structure scan; optional offline replay"
    )
    structure.add_argument("input", type=Path)
    structure.add_argument("--output", type=Path, required=True)
    structure.add_argument("--project")
    structure.add_argument("--model")
    structure.add_argument("--region")
    structure.add_argument("--replay", type=Path, help="Previous structure report directory")
    texture = sub.add_parser(
        "analyze-texture", help="LIVE skin/surface discovery and native-crop review"
    )
    texture.add_argument("input", type=Path)
    texture.add_argument("--output", type=Path, required=True)
    texture.add_argument("--project")
    texture.add_argument("--model")
    texture.add_argument("--region")
    texture.add_argument("--replay", type=Path, help="Previous texture report directory")
    physical = sub.add_parser(
        "analyze-physical", help="LIVE interaction discovery and sequence review"
    )
    physical.add_argument("input", type=Path)
    physical.add_argument("--output", type=Path, required=True)
    physical.add_argument("--project")
    physical.add_argument("--model")
    physical.add_argument("--region")
    physical.add_argument("--replay", type=Path, help="Previous physical report directory")
    audio_fixtures = sub.add_parser("fixtures-audio", help="Generate owned audio regression videos")
    audio_fixtures.add_argument("--output", type=Path, required=True)
    validate = sub.add_parser("validate-artifacts")
    validate.add_argument("directory", type=Path)
    fixtures = sub.add_parser(
        "fixtures", help="Generate owned VFR/rotation/audio-offset test media"
    )
    fixtures.add_argument("--output", type=Path, required=True)
    visual_fixtures = sub.add_parser(
        "fixtures-visual", help="Generate owned visual regression controls"
    )
    visual_fixtures.add_argument("--output", type=Path, required=True)
    schema = sub.add_parser("export-schemas")
    schema.add_argument("--output", type=Path, required=True)
    dataset = sub.add_parser("dataset-check")
    dataset.add_argument("manifest", type=Path)
    add = sub.add_parser("dataset-add", help="Copy a local source and register explicit provenance")
    add.add_argument("input", type=Path)
    add.add_argument("--metadata", type=Path, required=True)
    add.add_argument("--manifest", type=Path, required=True)
    smoke = sub.add_parser(
        "cloud-smoke", help="LIVE one-request capability smoke; may incur API fees"
    )
    smoke.add_argument("provider", choices=["video-intelligence", "gemini", "claude"])
    smoke.add_argument("input", type=Path)
    smoke.add_argument("--output", type=Path, required=True)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command in (
            "inspect",
            "analyze-visual",
            "analyze-audio",
            "analyze-objects",
            "analyze-structure",
            "analyze-texture",
            "analyze-physical",
        ):
            from review_anomaly_v3.config import Config
            from review_anomaly_v3.pipeline import inspect_media
            from review_anomaly_v3.schemas.models import Box
            from review_anomaly_v3.settings import Settings

            structure_settings = None
            texture_settings = None
            physical_settings = None
            if args.command in ("analyze-structure", "analyze-texture", "analyze-physical"):
                overrides = {
                    key: getattr(args, name)
                    for key, name in (
                        ("project", "project"),
                        (
                            {
                                "analyze-texture": "texture_model",
                                "analyze-physical": "physical_model",
                                "analyze-structure": "structure_model",
                            }[args.command],
                            "model",
                        ),
                        ("vertex_region", "region"),
                    )
                    if getattr(args, name) is not None
                }
                selected_settings = Settings(**overrides)
                if args.command == "analyze-physical":
                    physical_settings = selected_settings
                elif args.command == "analyze-texture":
                    texture_settings = selected_settings
                else:
                    structure_settings = selected_settings
                if not selected_settings.project:
                    raise ValueError("VLM scan requires --project or ANOMALY_V3_PROJECT")
            crop = None
            if getattr(args, "at", None):
                values = config.model_dump()
                values["evidence"]["sample_times_sec"] = [float(t) for t in args.at.split(",")]
                config = Config.model_validate(values)
            if getattr(args, "crop", None):
                values = [float(v) for v in args.crop.split(",")]
                crop = Box(**dict(zip(["x_min", "y_min", "x_max", "y_max"], values, strict=True)))
            report = inspect_media(
                args.input,
                args.output,
                config,
                crop,
                profile={
                    "analyze-visual": "visual_quality",
                    "analyze-audio": "audio_quality",
                    "analyze-objects": "object_temporal",
                    "analyze-structure": "structure",
                    "analyze-texture": "texture",
                    "analyze-physical": "physical_interaction",
                }.get(args.command, "foundation"),
                object_api=getattr(args, "api_dir", None),
                object_seed_api=getattr(args, "seed_dir", None),
                physical_settings=physical_settings,
                physical_replay=getattr(args, "replay", None),
                texture_settings=texture_settings,
                texture_replay=getattr(args, "replay", None),
                structure_settings=structure_settings,
                structure_replay=getattr(args, "replay", None),
            )
            print(
                json.dumps(
                    {
                        "status": report.execution.status,
                        "review_status": report.review_status,
                        "candidate_count": len(report.findings),
                        "report": str(args.output / "report.html"),
                    },
                    ensure_ascii=False,
                )
            )
            return 0 if report.execution.status == "succeeded" else 1
        if args.command == "validate-artifacts":
            from review_anomaly_v3.pipeline import validate_artifacts

            report = validate_artifacts(args.directory)
            print(f"Valid: {report.execution.run_id} ({report.review_status})")
        elif args.command == "fixtures":
            from review_anomaly_v3.evaluation.fixtures import generate_fixtures

            print(generate_fixtures(args.output))
        elif args.command == "fixtures-visual":
            from review_anomaly_v3.evaluation.fixtures import generate_visual_fixtures

            print(generate_visual_fixtures(args.output))
        elif args.command == "fixtures-audio":
            from review_anomaly_v3.evaluation.audio_fixtures import generate_audio_fixtures

            print(generate_audio_fixtures(args.output))
        elif args.command == "export-schemas":
            from review_anomaly_v3.evaluation.dataset import Dataset
            from review_anomaly_v3.schemas.models import InputManifest, Report

            for name, model in [
                ("report", Report),
                ("input_manifest", InputManifest),
                ("dataset_manifest", Dataset),
            ]:
                write_json(args.output / f"{name}.schema.json", model.model_json_schema())
            print(args.output)
        elif args.command == "dataset-check":
            from review_anomaly_v3.evaluation.dataset import dataset_summary, load_dataset

            print(
                json.dumps(
                    dataset_summary(load_dataset(args.manifest)), ensure_ascii=False, indent=2
                )
            )
        elif args.command == "dataset-add":
            from review_anomaly_v3.evaluation.dataset import add_asset

            print(add_asset(args.manifest, args.input, args.metadata).id)
        elif args.command == "track-objects":
            from review_anomaly_v3.adapters.video_baseline import request_video
            from review_anomaly_v3.ingest.media import probe, rotation

            metadata = probe(args.input, config)
            videos = [s for s in metadata.get("streams", []) if s["codec_type"] == "video"]
            duration = float(metadata.get("format", {}).get("duration", 0))
            if not videos or not 0 < duration <= config.input.max_duration_sec:
                raise ValueError("Supported video duration required")
            if rotation(videos[0]) or abs(float(videos[0].get("start_time", 0))) > 1e-6:
                raise ValueError("Object tracking currently requires zero origin and no rotation")
            result = request_video(args.input, args.output, args.project, args.region)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["status"] == "completed" else 1
        elif args.command == "cloud-smoke":
            from review_anomaly_v3.adapters.smoke import run_smoke
            from review_anomaly_v3.settings import Settings

            result = run_smoke(args.provider, args.input, args.output, config, Settings())
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "completed" else 1
        return 0
    except (ValueError, OSError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
