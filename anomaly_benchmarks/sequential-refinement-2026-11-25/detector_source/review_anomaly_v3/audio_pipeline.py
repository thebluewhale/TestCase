"""Audio candidate review, native timing, and bounded listening evidence."""

import wave
from pathlib import Path

import numpy as np

from review_anomaly_v3.candidates.audio import audio_candidates
from review_anomaly_v3.config import Config
from review_anomaly_v3.ingest.media import MediaError
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.observations.audio import load_pcm, observe_audio, sample_time
from review_anomaly_v3.schemas.models import Coverage, Evidence, Finding, InputManifest, TimeRange

DESCRIPTIONS = {
    "AUDIO_DROPOUT": (
        "짧은 무음으로 끊기는 구간",
        "말 사이 쉼·의도된 음소거·리듬 편집일 수 있습니다.",
    ),
    "AUDIO_CLIPPING": (
        "클리핑 가능성이 있는 피크 구간",
        "리미터·강한 압축·의도된 왜곡일 수 있습니다.",
    ),
    "AUDIO_LEVEL_JUMP": (
        "음량이 급격히 바뀌는 구간",
        "컷 전환·강세·타격음·의도된 믹싱일 수 있습니다.",
    ),
    "AUDIO_NOISE_CHANGE": ("잡음 성분이 증가하는 구간", "효과음·타악기·의도된 잡음일 수 있습니다."),
}


def audio_review(root: Path, source: InputManifest, config: Config):
    if config.audio is None:
        raise MediaError("AUDIO_CONFIG_REQUIRED", "오디오 검사 설정이 필요합니다.")
    audio = source.audio
    assert audio is not None
    observations = observe_audio(root, audio, config.audio)
    proposals = audio_candidates(observations, config.audio)
    write_json(root / "audio_observations.json", observations)
    selected = proposals[: config.audio.max_report_candidates]
    reasons = list(observations["incomplete_reasons"])
    if len(selected) < len(proposals):
        reasons.append("AUDIO_CANDIDATE_LIMIT")
    write_json(
        root / "audio_candidates.json",
        {
            "version": "audio-candidates-v1",
            "proposals": proposals,
            "reported_count": len(selected),
            "incomplete_reasons": reasons,
        },
    )
    pcm = load_pcm(root, audio)
    findings, evidence = [], []
    (root / "evidence").mkdir(exist_ok=True)
    for i, candidate in enumerate(selected):
        segment = observations["segments"][candidate["segment"]]
        # Center a bounded preview on the candidate start. Never cross a PTS gap/overlap.
        limit = max(1, round(config.evidence.max_audio_preview_sec * audio.sample_rate))
        context = min(round(0.25 * audio.sample_rate), limit // 4)
        start = max(segment["sample_start"], candidate["sample_start"] - context)
        end = min(segment["sample_end"], candidate["sample_end"] + context, start + limit)
        channel = candidate["channel"]
        name = f"audio-candidate-{i:03d}"
        target = root / "evidence" / f"{name}.wav"
        with wave.open(str(target), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(audio.sample_rate)
            stream.writeframes(
                (np.clip(pcm[start:end, channel], -1, 1) * 32767).astype("<i2").tobytes()
            )
        preview_range = TimeRange(
            start_sec=sample_time(audio, start), end_sec=sample_time(audio, end, end=True)
        )
        truncated = end < candidate["sample_end"]
        description = (
            f"채널 {channel} ({audio.layout}, 0부터 시작) 청취 사본; "
            "정규화 없이 16-bit로 변환. 측정은 원본 float PCM 기준."
        )
        if truncated:
            description += " 길이 상한으로 후보 앞부분만 포함합니다."
        evidence.append(
            Evidence(
                id=name,
                kind="audio_preview",
                path=target.relative_to(root).as_posix(),
                sha256=sha256_file(target),
                mime_type="audio/wav",
                time_range=preview_range,
                channel=channel,
                description=description,
            )
        )
        title, alternative = DESCRIPTIONS[candidate["code"]]
        findings.append(
            Finding(
                id=f"audio-{i:03d}",
                category="audio",
                code=candidate["code"],
                outcome="uncertain",
                severity="warning",
                description_ko=title,
                time_range=TimeRange(
                    start_sec=candidate["start_sec"], end_sec=candidate["end_sec"]
                ),
                evidence_ids=[name],
                observed=f"채널 {channel} ({audio.layout})에서 정량 조건을 만족했습니다. "
                "원본 시각의 해당 채널을 전후 맥락과 함께 확인해 주세요.",
                expected="주변 활동과 비교하여 음질·음량의 의도 여부를 확인해야 합니다.",
                expected_source="동일 채널의 국소 관측 및 설정 임계값; 정답 원본 없음",
                normal_alternative=alternative,
                stage="candidate",
                metrics={"channel_index": float(channel), **candidate["metrics"]},
            )
        )
    notes = [
        "오디오 초기 검사는 짧은 무음·sample peak 포화·국소 음량/잡음 변화 후보만 생성합니다. "
        "결함 및 의도 여부를 확정하지 않습니다.",
        "RMS dBFS는 LUFS가 아니며 sample peak는 true peak가 아닙니다. "
        "SNR·음성 내용·립싱크·지속적인 저음질/대역 손실은 판정하지 않습니다.",
        "무음만 있거나 앞뒤 활동이 없는 구간은 끊김 후보를 만들지 않습니다. "
        "짧은 결함·페이드가 있는 끊김·임계값 미만 결함은 누락될 수 있습니다.",
        "다채널 후보는 채널별로 보고하므로 동일 사건이 여러 후보로 나타날 수 있습니다.",
    ]
    notes.extend(f"오디오 검사 범위 제한: {reason}" for reason in reasons)
    coverage = Coverage(
        check_id="audio",
        execution="skipped" if reasons else "completed",
        observability="not_verifiable" if reasons else "verifiable",
        reason=";".join(reasons) if reasons else "AUDIO_DSP_CANDIDATES_ONLY",
        inspected_times_sec=sorted({row["start_sec"] for row in observations["rows"]}),
    )
    return findings, evidence, coverage, notes, bool(reasons)
