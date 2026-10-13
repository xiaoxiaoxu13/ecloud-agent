"""全局配置。

要点（P0-4 修复）：
1. `.env` 用**绝对路径**加载，与启动时的 cwd 无关 —— 否则从别的目录启动会静默读不到 Key 而退化成 mock。
2. 末尾必须存在 `settings = Settings()` 实例，否则 `from app.core.config import settings` 直接 ImportError。
3. 所有路径类配置都以仓库根为基准，保证脚本/测试/服务三种启动方式看到同一份数据。
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    # ---- LLM ----
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-chat"
    llm_timeout: int = 60
    llm_max_retries: int = 2
    request_timeout: int = 60
    # 强制走 mock（即使配了 Key）：演示断网预案 / 离线联调用
    mock_llm: bool = False

    # ---- 服务 ----
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    app_env: str = "dev"
    log_level: str = "INFO"

    # ---- 数据 ----
    db_path: str = str(BASE_DIR / "data" / "db" / "demo.sqlite")
    schema_file: str = str(BASE_DIR / "data" / "schema_description.json")
    docs_dir: str = str(BASE_DIR / "data" / "docs")
    vector_store_dir: str = str(BASE_DIR / "data" / "vector_store")
    eval_file: str = str(BASE_DIR / "data" / "eval" / "questions.jsonl")
    trace_dir: str = str(BASE_DIR / "data" / "traces")
    save_traces: bool = True
    # trace 落盘保留条数：超出后按修改时间删除最旧的（<=0 表示不限制）
    # 目的：data/traces/ 是只增不减的运行时目录，评测跑几轮就会积累到数千个文件
    trace_keep: int = 100

    # ---- 检索 / SQL ----
    top_k: int = 5
    sql_max_rows: int = 200
    # 检索相关性下限：最高分低于它则判定"知识库未覆盖"，宁可拒答也不硬凑
    # （拒答还有第二道判据："关键信息词在语料里是否存在"，见 rag._key_token_supported）
    rag_min_score: float = 0.25

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @property
    def is_mock_llm(self) -> bool:
        """没配 Key（或被强制 mock）时为 True —— /health 会把它暴露出去，避免'演了个假的'。"""
        return self.mock_llm or not bool(self.llm_api_key.strip())

    @property
    def db_file(self) -> Path:
        return Path(self.db_path)

    @property
    def trace_path(self) -> Path:
        return Path(self.trace_dir)

    @property
    def docs_path(self) -> Path:
        return Path(self.docs_dir)


settings = Settings()          # ← 这一行绝对不能少
