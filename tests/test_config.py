from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from tests.conftest import JWT_SECRET

# Variables that would leak the developer's shell into these tests.
_ENV_KEYS = [
    "APP_ENV", "SPRING_PROFILES_ACTIVE", "CONTEXT_PATH", "DATABASE_URL", "SPRING_DATASOURCE_URL",
    "SPRING_DATASOURCE_USERNAME", "SPRING_DATASOURCE_PASSWORD", "JWT_SECRET", "FRONTEND_URL",
    "SPRING_EMAIL_USERNAME", "SPRING_EMAIL_PASSWORD", "SMTP_USERNAME", "SMTP_PASSWORD",
    "SPRING_RABBITMQ_HOST", "SPRING_RABBITMQ_PORT", "SPRING_RABBITMQ_USERNAME", "SPRING_RABBITMQ_PASSWORD",
    "RABBITMQ_HOST", "SPRING_SQL_INIT_MODE", "SQL_INIT_MODE", "CORS_ORIGINS",
    "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def make(**kwargs) -> Settings:
    kwargs.setdefault("jwt_secret", JWT_SECRET)
    return Settings(_env_file=None, **kwargs)


# ---------------------------------------------------------------------------------------- database url
def test_legacy_jdbc_settings_are_converted():
    url = make(
        datasource_url="jdbc:postgresql://postgres:5432/spring_db",
        datasource_username="clouda",
        datasource_password="p@ss/word",
    ).sqlalchemy_url()
    assert (url.drivername, url.host, url.port, url.database) == ("postgresql+asyncpg", "postgres", 5432, "spring_db")
    assert (url.username, url.password) == ("clouda", "p@ss/word")
    assert url.render_as_string(hide_password=False) == "postgresql+asyncpg://clouda:p%40ss%2Fword@postgres:5432/spring_db"


def test_jdbc_url_without_port_and_with_ssl_and_inline_credentials():
    url = make(datasource_url="jdbc:postgresql://db.example.com/app?user=bob&password=pw&sslmode=require").sqlalchemy_url()
    assert (url.host, url.port, url.database) == ("db.example.com", None, "app")
    assert (url.username, url.password) == ("bob", "pw")
    assert dict(url.query) == {"ssl": "require"}  # asyncpg spells it "ssl"


@pytest.mark.parametrize(
    "given, expected_driver",
    [
        ("postgres://u:p@h:5432/db", "postgresql+asyncpg"),
        ("postgresql://u:p@h:5432/db", "postgresql+asyncpg"),
        ("postgresql+asyncpg://u:p@h:5432/db", "postgresql+asyncpg"),
        ("sqlite+aiosqlite:///tmp/x.db", "sqlite+aiosqlite"),
    ],
)
def test_database_url_is_normalised_to_an_async_driver(given, expected_driver):
    assert make(database_url=given).sqlalchemy_url().drivername == expected_driver


def test_database_url_wins_over_the_legacy_settings():
    url = make(database_url="postgresql://u:p@new-host/db", datasource_url="jdbc:postgresql://old-host/db").sqlalchemy_url()
    assert url.host == "new-host"


def test_database_can_be_given_as_separate_parts_without_any_escaping():
    url = make(db_host="postgres", db_port=5433, db_name="clouda", db_user="app", db_password="p@ss:w/ord#1").sqlalchemy_url()
    assert (url.drivername, url.host, url.port, url.database, url.username) == (
        "postgresql+asyncpg", "postgres", 5433, "clouda", "app",
    )
    assert url.password == "p@ss:w/ord#1"
    assert url.render_as_string(hide_password=False).endswith("p%40ss%3Aw%2Ford%231@postgres:5433/clouda")


def test_database_parts_have_sensible_defaults_and_precedence():
    defaults = make(db_host="h").sqlalchemy_url()
    assert (defaults.port, defaults.database, defaults.username, defaults.password) == (5432, "spring_db", "postgres", None)
    # parts beat the legacy JDBC variables, a full URL beats the parts
    assert make(db_host="parts-host", datasource_url="jdbc:postgresql://jdbc-host/db").sqlalchemy_url().host == "parts-host"
    assert make(db_host="parts-host", database_url="postgresql://u:p@url-host/db").sqlalchemy_url().host == "url-host"


def test_postgres_container_variables_are_accepted_for_the_parts(monkeypatch):
    for key, value in {"DB_HOST": "pg", "POSTGRES_DB": "mydb", "POSTGRES_USER": "me", "POSTGRES_PASSWORD": "secret"}.items():
        monkeypatch.setenv(key, value)
    url = Settings(_env_file=None, jwt_secret=JWT_SECRET).sqlalchemy_url()
    assert (url.host, url.database, url.username, url.password) == ("pg", "mydb", "me", "secret")
    monkeypatch.setenv("DB_NAME", "preferred")  # the DB_* spelling wins over POSTGRES_*
    assert Settings(_env_file=None, jwt_secret=JWT_SECRET).sqlalchemy_url().database == "preferred"


def test_missing_database_configuration_is_a_clear_error():
    with pytest.raises(ValueError, match="DB_HOST"):
        make().sqlalchemy_url()


# ---------------------------------------------------------------------------------------- environment variables
def test_existing_spring_environment_variables_are_understood(monkeypatch):
    for key, value in {
        "SPRING_PROFILES_ACTIVE": "prod",
        "SPRING_DATASOURCE_URL": "jdbc:postgresql://pg:5432/spring_db",
        "SPRING_DATASOURCE_USERNAME": "dbuser",
        "SPRING_DATASOURCE_PASSWORD": "dbpass",
        "SPRING_EMAIL_USERNAME": "mailer@example.com",
        "SPRING_EMAIL_PASSWORD": "mailpass",
        "SPRING_RABBITMQ_HOST": "rabbit",
        "SPRING_RABBITMQ_PORT": "5673",
        "SPRING_RABBITMQ_USERNAME": "rabbitmq",
        "SPRING_RABBITMQ_PASSWORD": "rabbitpass",
        "SPRING_SQL_INIT_MODE": "always",
        "JWT_SECRET": JWT_SECRET,
        "FRONTEND_URL": "https://clouda.example.com",
    }.items():
        monkeypatch.setenv(key, value)

    settings = Settings(_env_file=None)
    assert settings.app_env == "prod" and settings.resolved_context_path == "/backend"
    assert settings.sqlalchemy_url().host == "pg" and settings.sqlalchemy_url().username == "dbuser"
    assert (settings.smtp_username, settings.smtp_password) == ("mailer@example.com", "mailpass")
    assert (settings.rabbitmq_host, settings.rabbitmq_port) == ("rabbit", 5673)
    assert (settings.rabbitmq_username, settings.rabbitmq_password) == ("rabbitmq", "rabbitpass")
    assert settings.sql_init_mode == "always"
    assert settings.frontend_url == "https://clouda.example.com"


def test_new_variable_names_take_precedence_over_legacy_ones(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("SPRING_RABBITMQ_HOST", "old-rabbit")
    monkeypatch.setenv("RABBITMQ_HOST", "new-rabbit")
    assert Settings(_env_file=None).rabbitmq_host == "new-rabbit"


def test_defaults_match_the_spring_configuration():
    settings = make()
    assert (settings.smtp_host, settings.smtp_port) == ("smtp.gmail.com", 587)
    assert (settings.rabbit_exchange, settings.rabbit_queue, settings.rabbit_routing_key) == (
        "logs", "backend.logs.queue", "logs.jobs.*",
    )
    assert settings.reset_code_expiration_minutes == 3
    assert settings.max_logs_per_job == 1_000_000
    assert settings.sse_timeout_seconds == 5 * 24 * 60 * 60
    assert settings.cookie_secure is True and settings.cookie_samesite == "none"
    assert settings.sql_init_mode == "never"


def test_no_credentials_or_server_addresses_are_built_in():
    settings = make()
    assert settings.root_password is None  # the administrator needs an explicit password
    assert settings.tools_base_url == "http://localhost:8081"
    assert settings.job_log_url == "http://localhost:3000/login"


def test_jwt_secret_must_be_long_enough():
    with pytest.raises(ValidationError, match="at least 32 bytes"):
        Settings(_env_file=None, jwt_secret="too-short")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # and it is required


# ---------------------------------------------------------------------------------------- context path
@pytest.mark.parametrize(
    "profiles, expected",
    [
        ("prod", "/backend"),
        ("dev", "/backend"),
        ("test", "/backend-test"),
        ("dev,prod", "/backend"),
        ("test,dev", "/backend-test"),  # same precedence as the Spring controller: prod, test, dev
        ("PROD", "/backend"),
        ("something-else", ""),
    ],
)
def test_context_path_follows_the_active_profile(profiles, expected):
    assert make(app_env=profiles).resolved_context_path == expected


@pytest.mark.parametrize("given, expected", [("", ""), ("/", ""), ("/api/", "/api"), ("x", "/x"), ("/a/b", "/a/b")])
def test_explicit_context_path_overrides_the_profile(given, expected):
    assert make(app_env="prod", context_path=given).resolved_context_path == expected


def test_cors_origins_are_split_on_commas():
    assert make().cors_origin_list == []
    assert make(cors_origins=" https://a.test , http://localhost:3000,, ").cors_origin_list == [
        "https://a.test", "http://localhost:3000",
    ]
