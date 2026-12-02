from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ANOMALY_V3_", extra="forbid")

    project: str = ""
    video_region: str = "asia-east1"
    vertex_region: str = "global"
    gemini_model: str = "gemini-2.5-pro"
    claude_model: str = "claude-opus-4-8"
    structure_model: str = "gemini-3.5-flash"
    texture_model: str = "gemini-3.5-flash"
    object_seed_model: str = "gemini-3.5-flash"
    physical_model: str = "gemini-3.5-flash"
