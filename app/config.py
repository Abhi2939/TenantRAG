from pydantic_settings import BaseSettings,SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    admin_database_url: str | None = None
    database_url: str = "postgresql://tenantrag:tenantrag@db:5432/tenantrag"

    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384

    chunk_size: int = 300
    chunk_overlap: int = 50
    top_k: int = 5

    llm_model: str = "openai/gpt-oss-120b"
    llm_reasoning_effort: str = "low"
    llm_max_tokens: int = 1024
    groq_api_key: str = ""

    redis_url: str = "redis://localhost:6379/0"

settings = Settings()