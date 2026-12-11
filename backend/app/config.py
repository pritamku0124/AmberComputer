"""Application settings.

All configuration comes from environment variables (or backend/.env).
Secrets such as API keys live ONLY here on the server - never in frontend code.
"""
import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/ folder (this file is backend/app/config.py)
BASE_DIR = Path(__file__).resolve().parent.parent
# Where the database and uploaded files live. Tests point this at a temporary
# folder (AMBER_DATA_DIR) so they never touch your real demo data.
DATA_DIR = Path(os.environ.get("AMBER_DATA_DIR") or BASE_DIR / "data")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    app_name: str = "Amber Computer"
    demo_mode: bool = True

    database_url: str = f"sqlite:///{(DATA_DIR / 'amber.db').as_posix()}"

    llm_provider: str = "demo"  # demo | gemini | openai | anthropic
    llm_model: str = ""
    gemini_api_key: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""

    # Answer cache and cost control for model calls (see app/ai/cache.py, app/ai/providers.py).
    #   LLM_CACHE            on by default: an identical request is answered from backend/data/llm_cache/
    #   LLM_CACHE_DIR        another folder for the cache (for example one shipped with the repo). Empty = the default.
    #   LLM_REPLAY_ONLY      true = never call the network; a request with no recorded answer is reported as
    #                        "no recorded answer" and the job falls back to its rules
    #   LLM_SPEND_CAP_USD    stop calling the model once this much has been spent in this process (0 = no cap)
    llm_cache: bool = True
    llm_cache_dir: str = ""
    llm_replay_only: bool = False
    llm_spend_cap_usd: float = 0.0

    # Model reader (app/ai/reader.py): a model reads documents, code verifies every value.
    #   READER_MODE       rules (default: no model call) | model (needs a key, or LLM_REPLAY_ONLY=true for recorded answers)
    #   READER_PROVIDER   anthropic (default) | openai | gemini;  READER_MODEL  empty = that provider's default model
    reader_mode: str = "rules"
    reader_provider: str = "anthropic"
    reader_model: str = ""

    cors_origins: str = "http://localhost:5173"

    # Who may approve irreversible actions. The SERVER decides, never the client's own claim.
    #   AMBER_APPROVER        the name recorded on every decision (web UI and MCP). Default: "Local user".
    #   AMBER_APPROVER_TOKEN  secret needed to approve or reject: MCP clients pass it as approver_token, the web
    #                         UI asks for it once and sends it as X-Approver-Token. Empty = MCP clients cannot
    #                         decide at all, and the web UI acts as the local user (local demo only).
    amber_approver: str = "Local user"
    amber_approver_token: str = ""

    # Pause between plan steps so people can follow progress in the UI.
    # The work itself is real; this only paces it. Set 0 for full speed.
    step_delay_seconds: float = 1.0
    max_step_attempts: int = 2
    # How often the background scheduler wakes up (seconds). 0 = no scheduler thread (tests call tick()).
    scheduler_tick_seconds: float = 5.0

    # Specialists that run as a separate service (python -m app.remote.server). Empty = run them
    # in-process through the same contract check. See app/remote/client.py.
    specialist_service_url: str = ""
    specialist_timeout: float = 5.0   # seconds to wait for one answer
    specialist_attempts: int = 3      # tries before Amber gives up and asks a person

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
