from typing import Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # The root .env is shared with Docker Compose, so it also holds variables
    # (e.g. POSTGRES_USER) that are not application settings; ignore those.
    # PoC branch: .env.poc is loaded after .env and its values take priority.
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.poc"),
        extra="ignore",
    )

    app_name: str = "ITS backend"
    database_url: str = "postgresql+psycopg://its:its@127.0.0.1:5432/its"

    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""

    valkey_url: str = "redis://localhost:6379/0"

    # --- PoC (poc/kg-draft-crud) settings -----------------------------------
    # A separate key so that a DATABASE_URL injected into the shell (e.g. by
    # VS Code's python.terminal.useEnvFile) can never redirect the PoC to "its".
    poc_database_url: str | None = None
    poc_test_database_url: str | None = None
    # Exposes /dev/traces (Request Journey). Local experiment only.
    poc_trace_enabled: bool = False
    rate_limit_per_minute: int = 300
    # Largest accepted request body (bytes). 5 MiB holds a V2 graph of roughly
    # 10,000 nodes with modest metadata; raise it via MAX_REQUEST_BYTES if needed.
    max_request_bytes: int = 5 * 1024 * 1024

    @model_validator(mode="after")
    def _prefer_poc_database(self) -> Self:
        if self.poc_database_url:
            self.database_url = self.poc_database_url
        return self


settings = Settings()
