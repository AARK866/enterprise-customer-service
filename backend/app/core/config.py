from pathlib import Path
from typing import Literal
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    app_name: str = 'Enterprise Customer Service & Ticket Agent'
    mock_mode: bool = True
    database_path: str = './data/customer_service.db'
    cors_origins: str = 'http://localhost:5173,http://localhost:3000'
    deepseek_api_key: str = ''
    deepseek_base_url: str = 'https://api.deepseek.com'
    deepseek_model: str = 'deepseek-v4-flash'
    deepseek_timeout_seconds: int = 60
    embedding_provider: Literal['mock','openai_compatible','disabled'] = 'mock'
    embedding_model: str = 'mock-concepts-v1'
    embedding_base_url: str = ''
    embedding_api_key: str = ''
    embedding_dimensions: int = Field(default=32, ge=1, le=4096)
    embedding_timeout_seconds: int = Field(default=20, ge=1, le=120)
    embedding_min_similarity: float = Field(default=0.55, gt=0, le=1)
    rag_default_mode: Literal['hybrid','semantic_hybrid'] = 'hybrid'
    rag_rerank_enabled: bool = True
    rag_min_evidence_strength: float = Field(default=0.20, ge=0, le=1)
    rag_context_chars: int = Field(default=1200, ge=100, le=10000)
    rag_answer_model_enabled: bool = False
    rag_answer_min_strength: float = Field(default=0.25, gt=0, le=1)
    rag_answer_max_parts: int = Field(default=3, ge=1, le=4)
    model_config = SettingsConfigDict(env_file=('../.env','.env'), env_file_encoding='utf-8', extra='ignore')
    @property
    def cors_origin_list(self): return [x.strip() for x in self.cors_origins.split(',') if x.strip()]
    def ensure_dirs(self): Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
settings = Settings()
