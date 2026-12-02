"""Application settings.

All configuration comes from environment variables (optionally via a ``.env`` file).
The legacy Spring Boot variable names (``SPRING_DATASOURCE_URL``, ``SPRING_EMAIL_USERNAME``,
``SPRING_RABBITMQ_HOST`` ...) are accepted as aliases, so the existing ``.env`` / ``stack.env``
of the Spring Boot deployment can be reused unchanged.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

# Same precedence as the Spring controller: prod -> test -> dev.
_PROFILE_CONTEXT_PATHS = (("prod", "/backend"), ("test", "/backend-test"), ("dev", "/backend"))


def _env(*names: str) -> AliasChoices:
    return AliasChoices(*names)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        case_sensitive=False,
    )

    # --- general ---------------------------------------------------------------------------
    app_env: str = Field("dev", validation_alias=_env("APP_ENV", "SPRING_PROFILES_ACTIVE"))
    context_path: str | None = Field(None, validation_alias=_env("CONTEXT_PATH"))
    log_level: str = Field("INFO", validation_alias=_env("LOG_LEVEL"))
    cors_origins: str = Field("", validation_alias=_env("CORS_ORIGINS"))

    # --- database --------------------------------------------------------------------------
    # Three ways to say where PostgreSQL is, in order of precedence:
    #   DATABASE_URL  >  DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD  >  the Spring SPRING_DATASOURCE_* variables
    database_url: str | None = Field(None, validation_alias=_env("DATABASE_URL"))
    db_host: str | None = Field(None, validation_alias=_env("DB_HOST"))
    db_port: int = Field(5432, validation_alias=_env("DB_PORT"))
    db_name: str = Field("spring_db", validation_alias=_env("DB_NAME", "POSTGRES_DB"))
    db_user: str = Field("postgres", validation_alias=_env("DB_USER", "POSTGRES_USER"))
    db_password: str | None = Field(None, validation_alias=_env("DB_PASSWORD", "POSTGRES_PASSWORD"))
    datasource_url: str | None = Field(None, validation_alias=_env("SPRING_DATASOURCE_URL"))
    datasource_username: str | None = Field(None, validation_alias=_env("SPRING_DATASOURCE_USERNAME"))
    datasource_password: str | None = Field(None, validation_alias=_env("SPRING_DATASOURCE_PASSWORD"))
    sql_init_mode: str = Field("never", validation_alias=_env("SQL_INIT_MODE", "SPRING_SQL_INIT_MODE"))
    root_email: str = Field("root@example.com", validation_alias=_env("ROOT_EMAIL"))
    # No default: the administrator is only created when a password is given (see db/init_db.py).
    root_password: str | None = Field(None, validation_alias=_env("ROOT_PASSWORD"))

    # --- security --------------------------------------------------------------------------
    jwt_secret: str = Field(..., validation_alias=_env("JWT_SECRET"))
    cookie_secure: bool = Field(True, validation_alias=_env("COOKIE_SECURE"))
    cookie_samesite: str = Field("none", validation_alias=_env("COOKIE_SAMESITE"))

    # --- application -----------------------------------------------------------------------
    frontend_url: str = Field("", validation_alias=_env("FRONTEND_URL"))
    reset_code_expiration_minutes: int = Field(3, validation_alias=_env("RESET_CODE_EXPIRATION_MINUTES"))
    job_log_url: str = Field("http://localhost:3000/login", validation_alias=_env("JOB_LOG_URL"))
    tools_base_url: str = Field("http://localhost:8081", validation_alias=_env("TOOLS_BASE_URL"))
    tools_timeout_seconds: float = Field(60.0, validation_alias=_env("TOOLS_TIMEOUT_SECONDS"))
    max_logs_per_job: int = Field(1_000_000, validation_alias=_env("MAX_LOGS_PER_JOB"))
    sse_timeout_seconds: int = Field(5 * 24 * 60 * 60, validation_alias=_env("SSE_TIMEOUT_SECONDS"))
    # The log stream is public by default (as in Spring): the browser's EventSource cannot refresh the 30-minute
    # access token, so requiring a login can cut a long job's log view off on reconnect. See the README.
    log_stream_requires_login: bool = Field(False, validation_alias=_env("LOG_STREAM_REQUIRES_LOGIN"))

    # --- email -----------------------------------------------------------------------------
    smtp_host: str = Field("smtp.gmail.com", validation_alias=_env("SMTP_HOST"))
    smtp_port: int = Field(587, validation_alias=_env("SMTP_PORT"))
    smtp_username: str | None = Field(None, validation_alias=_env("SMTP_USERNAME", "SPRING_EMAIL_USERNAME"))
    smtp_password: str | None = Field(None, validation_alias=_env("SMTP_PASSWORD", "SPRING_EMAIL_PASSWORD"))
    smtp_from: str | None = Field(None, validation_alias=_env("SMTP_FROM"))

    # --- rabbitmq --------------------------------------------------------------------------
    rabbitmq_enabled: bool = Field(True, validation_alias=_env("RABBITMQ_ENABLED"))
    rabbitmq_host: str = Field("localhost", validation_alias=_env("RABBITMQ_HOST", "SPRING_RABBITMQ_HOST"))
    rabbitmq_port: int = Field(5672, validation_alias=_env("RABBITMQ_PORT", "SPRING_RABBITMQ_PORT"))
    rabbitmq_username: str = Field("guest", validation_alias=_env("RABBITMQ_USERNAME", "SPRING_RABBITMQ_USERNAME"))
    rabbitmq_password: str = Field("guest", validation_alias=_env("RABBITMQ_PASSWORD", "SPRING_RABBITMQ_PASSWORD"))
    rabbit_exchange: str = Field("logs", validation_alias=_env("RABBIT_EXCHANGE"))
    rabbit_queue: str = Field("backend.logs.queue", validation_alias=_env("RABBIT_QUEUE"))
    rabbit_routing_key: str = Field("logs.jobs.*", validation_alias=_env("RABBIT_ROUTING_KEY"))
    # Declared for parity with the Spring app (it has no consumer there either).
    rabbit_finished_queue: str = Field("finished", validation_alias=_env("RABBIT_FINISHED_QUEUE"))
    rabbit_finished_routing_key: str = Field("logs.finished", validation_alias=_env("RABBIT_FINISHED_ROUTING_KEY"))

    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_long_enough(cls, value: str) -> str:
        # jjwt (used by the Spring app) refuses HS256 keys shorter than 256 bits; keep that guarantee.
        if len(value.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET must be at least 32 bytes long")
        return value

    # ---------------------------------------------------------------------------------------
    @property
    def profiles(self) -> list[str]:
        return [p.strip().lower() for p in self.app_env.split(",") if p.strip()]

    @property
    def resolved_context_path(self) -> str:
        """URL prefix every route lives under (Spring's ``server.servlet.context-path``)."""
        if self.context_path is not None:
            path = self.context_path.strip().strip("/")
            return f"/{path}" if path else ""
        for profile, prefix in _PROFILE_CONTEXT_PATHS:
            if profile in self.profiles:
                return prefix
        return ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def sqlalchemy_url(self) -> URL:
        """Build the async SQLAlchemy URL (see the precedence note on the database settings)."""
        if self.database_url:
            url = make_url(self.database_url)
            if url.drivername in ("postgres", "postgresql"):
                url = url.set(drivername="postgresql+asyncpg")
            return url

        if self.db_host:
            # built from parts, so a password with "@", "/" or ":" needs no escaping
            return URL.create(
                "postgresql+asyncpg",
                username=self.db_user,
                password=self.db_password,
                host=self.db_host,
                port=self.db_port,
                database=self.db_name,
            )

        if self.datasource_url:
            parts = urlsplit(self.datasource_url.removeprefix("jdbc:"))
            query = parse_qs(parts.query)
            ssl_mode = query.get("sslmode", [None])[0]
            return URL.create(
                "postgresql+asyncpg",
                username=self.datasource_username or query.get("user", [None])[0] or parts.username,
                password=self.datasource_password or query.get("password", [None])[0] or parts.password,
                host=parts.hostname,
                port=parts.port,
                database=parts.path.lstrip("/") or None,
                query={"ssl": ssl_mode} if ssl_mode else {},
            )

        raise ValueError(
            "Database is not configured: set DB_HOST (+ DB_PORT, DB_NAME, DB_USER, DB_PASSWORD), "
            "or DATABASE_URL (e.g. postgresql+asyncpg://user:pass@host:5432/db), "
            "or the legacy SPRING_DATASOURCE_* variables"
        )
