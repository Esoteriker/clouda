from __future__ import annotations

from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class TerminateMessage(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    exit_state: int = Field(0, validation_alias=AliasChoices("exitState", "exit_state"))
    elapsed_time: int = Field(0, validation_alias=AliasChoices("elapsedTime", "elapsed_time"))
    num_log_entries: int = Field(0, validation_alias=AliasChoices("numLogEntries", "num_log_entries"))


class GelfLogEntry(BaseModel):
    """One log record as published to RabbitMQ (GELF fields + our optional ``terminateMessage``).

    Unknown fields are ignored and numbers are accepted where text is expected, like the lenient
    Jackson mapper of the Spring app.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True, coerce_numbers_to_str=True)

    created: str | None = None
    at_version: str | None = Field(None, validation_alias=AliasChoices("at_version", "@version"))
    message: str | None = None
    version: str | None = None
    at_timestamp: str | None = Field(None, validation_alias=AliasChoices("at_timestamp", "@timestamp"))
    container_id: str | None = None
    tag: str | None = None
    container_name: str | None = None
    image_id: str | None = None
    host: str | None = None
    level: int = 0
    source_host: str | None = None
    command: str | None = None
    image_name: str | None = None
    terminate_message: TerminateMessage | None = Field(
        None, validation_alias=AliasChoices("terminateMessage", "terminate_message")
    )

    @field_validator("level", mode="before")
    @classmethod
    def _null_level(cls, value: Any) -> Any:
        return 0 if value is None else value
