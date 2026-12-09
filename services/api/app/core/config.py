from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    app_name: str = "ITS backend"
    database_url: str = "postgresql+psycopg://its:its@localhost:5432/its"


settings = Settings()
