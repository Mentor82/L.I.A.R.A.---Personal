"""Core configuration for Liara application."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings."""
    
    app_name: str = "Liara"
    app_version: str = "1.0.0"
    debug: bool = False
    log_level: str = "INFO"
    
    # Database settings
    database_url: str = "sqlite:///./liara.db"
    
    # API settings
    api_host: str = "0.0.0.0"
    api_port: int = 8100

    # Experimental LiNeP transport switch (see the LiNeP-switch plan) - off
    # by default; the static host/port point at the linep-server already
    # running locally on this same machine, not a remote/dynamic cluster.
    linep_enabled: bool = False
    recall_shadow_enabled: bool = False
    clef_shadow_enabled: bool = False
    clef_chat_shadow_enabled: bool = False
    clef_shadow_cloud_enabled: bool = False
    clef_shadow_revision: str = ""
    clef_shadow_key_file: str = ""
    clef_shadow_probe_case: str = ""
    linep_host: str = "127.0.0.1"
    linep_port: int = 11435
    linep_timeout_seconds: float = 180.0
    # Cluster trunk (Personal#29 B1): when linep_trunk_host is set, chat goes
    # through linepd on the cluster (lease on linep_trunk_control_port + SL1
    # signed session, key file with key_id/key lines, mode 0600) instead of the
    # local linep-server above. No silent fallback to it: health() just turns
    # false and the caller decides (Ollama-HTTP today).
    linep_trunk_host: str = ""
    linep_trunk_port: int = 9000
    linep_trunk_control_port: int = 9001
    linep_sl1_key_file: str = ""

    # Direct accelerator hosts that no longer exist (Personal#29 B6-B8):
    # off, so nothing dials a dead host. See services/accelerators.py.
    hailo_enabled: bool = False
    edgetpu_enabled: bool = False

    # The shared .env carries ~13 other keys (smtp_*, *_password,
    # ollama_base_url, ...) that were never declared as fields here -
    # pydantic-settings rejects any undeclared key by default
    # (extra_forbidden), which had gone unnoticed only because nothing
    # actually imported/instantiated this Settings class before (see the
    # LiNeP-switch plan/commit history for the outage this caused).
    # Ignoring them is correct: this class only needs to own ITS OWN
    # declared fields, not validate every key that happens to live in
    # the same .env file for unrelated code.
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()
