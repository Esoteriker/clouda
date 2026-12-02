from __future__ import annotations

import httpx

from app.services.tools.base import ToolClient
from app.services.tools.clients import BWOptClient, PsionTwoClient, XTalkClient


class UnknownToolError(ValueError):
    """Raised for a tool type without a client (``IllegalArgumentException("Unknown tool type: ...")``)."""


class ToolClientRegistry:
    def __init__(self, clients: list[ToolClient]) -> None:
        self._clients = {client.tool_name: client for client in clients}

    def get_client(self, tool_type: str | None) -> ToolClient:
        client = self._clients.get(tool_type) if tool_type is not None else None
        if client is None:
            raise UnknownToolError(f"Unknown tool type: {tool_type}")
        return client

    @classmethod
    def default(cls, http: httpx.AsyncClient) -> ToolClientRegistry:
        return cls([XTalkClient(http), BWOptClient(http), PsionTwoClient(http)])
