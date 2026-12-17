from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
import os


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    database_url: str = os.getenv("DATABASE_URL", "")
    port: int = 8000
    debug: bool = False
    aloc_access_token: str = os.getenv("ALOC_ACCESS_TOKEN", "")
    aws_access_key_id: str = os.getenv("AWS_ACCESS_KEY_ID", "")
    aws_secret_key: str = os.getenv("AWS_SECRET_KEY", "")
    aws_region: str = os.getenv("AWS_REGION", "eu-north-1")
    aws_bucket_name: str = os.getenv("AWS_BUCKET_NAME", "ryzly-apps")
    paystack_secret_key: str = os.getenv("PAYSTACK_SECRET_KEY", "")

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        if not isinstance(value, str):
            return value
        if value.startswith("postgres://"):
            return "postgresql+psycopg://" + value[len("postgres://"):]
        if value.startswith("postgresql://"):
            return "postgresql+psycopg://" + value[len("postgresql://"):]
        if value.startswith("postgresql+psycopg2://"):
            return "postgresql+psycopg://" + value[len("postgresql+psycopg2://"):]
        return value


settings = Settings()
