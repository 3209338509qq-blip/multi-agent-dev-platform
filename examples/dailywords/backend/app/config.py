from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    database_url: str = "sqlite:///./dailywords.db"
    default_daily_count: int = 10
    max_daily_count: int = 50
    min_daily_count: int = 1
    max_import_rows: int = 5000
    max_upload_size: int = 2 * 1024 * 1024  # 2MB

settings = Settings()
