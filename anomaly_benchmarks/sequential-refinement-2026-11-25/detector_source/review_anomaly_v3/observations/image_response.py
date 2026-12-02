"""Reject incomplete/blocked provider replies before exposing model text."""


def response_text(raw: dict, prefix: str) -> str:
    # Refusal/block/truncation checks precede reading any model text.
    feedback = raw.get("prompt_feedback") or {}
    if feedback.get("block_reason") not in (None, "BLOCK_REASON_UNSPECIFIED"):
        raise ValueError(f"{prefix}_PROMPT_BLOCKED")
    candidates = raw.get("candidates") or []
    if len(candidates) != 1:
        raise ValueError(f"{prefix}_RESPONSE_MISSING")
    candidate = candidates[0]
    if candidate.get("finish_reason") != "STOP":
        raise ValueError(f"{prefix}_RESPONSE_NOT_FINISHED")
    if any(r.get("blocked") for r in candidate.get("safety_ratings") or []):
        raise ValueError(f"{prefix}_RESPONSE_BLOCKED")
    parts = (candidate.get("content") or {}).get("parts") or []
    if any(p.get("function_call") or p.get("inline_data") for p in parts):
        raise ValueError(f"{prefix}_UNEXPECTED_RESPONSE_PART")
    content = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return content
