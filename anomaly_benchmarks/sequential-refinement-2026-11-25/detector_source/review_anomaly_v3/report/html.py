import base64
from html import escape
from pathlib import Path

from review_anomaly_v3.io import contained_path
from review_anomaly_v3.schemas.models import Report


def render_html(report: Report, root: Path, max_bytes: int) -> tuple[str, list[str]]:
    omitted = []
    name = report.input.name if report.input else "입력 처리 실패"
    title = {
        "visual_quality": "화질 이상 후보 리포트",
        "audio_quality": "음질 이상 후보 리포트",
        "object_temporal": "객체 소실·급변 후보 리포트",
        "structure": "정적 구조 이상 후보 리포트",
        "texture": "피부·표면 텍스처 이상 후보 리포트",
        "physical_interaction": "물리 상호작용 이상 후보 리포트",
    }.get(report.profile, "Phase 0 근거 리포트")
    notice = (
        "정량 관측으로 찾은 확인 필요 후보입니다. 결함 종류·의도 여부는 확정하지 않았습니다. "
        "후보가 없어도 정상 판정이 아니며, 다른 검수 항목은 검사 범위를 확인해 주세요."
        if report.profile in ("visual_quality", "audio_quality", "object_temporal")
        else "판단 불가 — 미디어 처리·증거 출력 확인용입니다. 결함 검출을 수행하지 않은 결과입니다."
    )
    if report.profile == "structure":
        notice = (
            "시간 표본 프레임의 손·얼굴·신체·문자 형태를 살핀 결과입니다. "
            "모델이 제시한 후보는 결함 확정이 아니며, 미검출도 정상 인증이 아닙니다. "
            "판독 불가·실패 범위는 아래에 별도로 표시합니다."
        )
    if report.profile == "texture":
        notice = (
            "자동 표본의 피부·표면 영역을 원본 크롭과 전체 장면으로 살핀 결과입니다. "
            "미세 질감·반사·표면 연속성을 관찰한 후보이며 결함 확정이 아닙니다. "
            "FFT 수치는 보조 관측이며 미검출도 정상 인증이 아닙니다."
        )
    if report.profile == "physical_interaction":
        notice = (
            "자동으로 찾은 상호작용의 전·중·후 장면을 비교한 결과입니다. "
            "기대 변화와 그 근거는 모델의 관찰/가설이며, 후보는 결함 확정이 아닙니다. "
            "판단 불가·탐색 누락·실패 범위를 함께 확인해 주세요."
        )
    sections = [
        '<!doctype html><html lang="ko"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>Anomaly v3 — {title}</title>",
        "<style>body{font:16px/1.6 sans-serif;max-width:1100px;margin:40px auto;padding:0 20px;"
        "color:#202b39;background:#fff}table{border-collapse:collapse;width:100%}"
        "td,th{padding:10px;border:1px solid #ddd;text-align:left}img{max-width:100%;height:auto}"
        "figure{margin:28px 0}small{color:#555}.notice{background:#fff5d6;padding:18px}</style>",
        f"<h1>{title}</h1><p>{escape(name)}</p>",
        f'<p class="notice">{notice}</p>',
        f"<p>실행: {escape(report.execution.status)} · 결과: {escape(report.review_status)}</p>",
        "<h2>검사 범위</h2><table><tr><th>검사</th><th>실행</th><th>관찰</th><th>사유</th></tr>",
    ]
    for check in report.coverage:
        sections.append(
            "<tr>"
            + "".join(
                f"<td>{escape(v)}</td>"
                for v in (
                    check.check_id,
                    check.execution,
                    check.observability,
                    check.reason,
                )
            )
            + "</tr>"
        )
    sections.append("</table><h2>관찰 한계</h2><ul>")
    for limitation in report.limitations:
        sections.append(f"<li>{escape(limitation)}</li>")
    if report.execution.error_message:
        sections.append(f"<li>{escape(report.execution.error_message)}</li>")
    sections.append("</ul>")
    if report.findings:
        sections.append("<h2>확인 필요 후보</h2>")
        for finding in report.findings:
            interval = finding.time_range
            timing = (
                f"{interval.start_sec:.3f}–{interval.end_sec:.3f}초" if interval else "시각 미상"
            )
            links = " · ".join(
                f'<a href="#{escape(i, quote=True)}">{escape(i)}</a>' for i in finding.evidence_ids
            )
            expectation = (
                f"<p>기대 변화: {escape(finding.expected)}</p>"
                f"<p>기대 근거: {escape(finding.expected_source or '')}</p>"
                if finding.expected
                else ""
            )
            sections.append(
                f"<article><h3>{escape(finding.description_ko)} · {timing}</h3>"
                f"<p>{escape(finding.observed)}</p>{expectation}"
                f"<p>{escape(finding.normal_alternative or '')}</p><p>{links}</p></article>"
            )
    sections.append("<h2>근거</h2>")
    current = sum(len(s.encode()) for s in sections)
    # Candidate crops precede large context frames when embedding reaches its size budget.
    linked = {item for f in report.findings for item in f.evidence_ids}
    ordered = (
        sorted(
            report.evidence,
            key=lambda e: (
                not (e.kind == "crop" or (e.kind == "audio_preview" and e.id in linked)),
                e.id,
            ),
        )
        if report.findings
        else report.evidence
    )
    for item in ordered:
        path = contained_path(root, item.path)
        estimate = (path.stat().st_size + 2) // 3 * 4 + 1500
        if current + estimate > max_bytes - 2048:
            omitted.append(item.id)
            continue
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        uri = f"data:{escape(item.mime_type, quote=True)};base64,{encoded}"
        timing = (
            f"{item.source_time_sec:.6f}초"
            if item.source_time_sec is not None
            else f"{item.time_range.start_sec:.3f}–{item.time_range.end_sec:.3f}초"
        )
        media = (
            f'<audio controls src="{uri}"></audio>'
            if item.kind == "audio_preview"
            else f'<img src="{uri}" alt="{escape(item.description, quote=True)}">'
        )
        geometry = f" · 원본 픽셀 {item.width}×{item.height}" if item.width else ""
        if item.source_box:
            b = item.source_box
            geometry += (
                f" · 원본 정규화 영역 ({b.x_min:.6f}, {b.y_min:.6f})–({b.x_max:.6f}, {b.y_max:.6f})"
            )
        section = (
            f'<figure id="{escape(item.id, quote=True)}">{media}'
            f"<figcaption>{escape(item.description)}"
            f"<br><small>원본 시각: {timing} · {escape(item.id)}{geometry}"
            "</small></figcaption></figure>"
        )
        sections.append(section)
        current += len(section.encode())
    if omitted:
        sections.append(
            "<p>크기 상한으로 HTML 내장을 생략한 근거: "
            + escape(", ".join(omitted))
            + ". 로컬 evidence 디렉터리에 보존됩니다.</p>"
        )
    sections.append("</html>")
    return "\n".join(sections), omitted
