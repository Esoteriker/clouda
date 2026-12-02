from __future__ import annotations

from app.services.tools.base import GenericSchematicMixin, SvgFileMixin, ToolClient

# Tool identifiers (``ToolConstants``). Only the three below have a client; "pplus" and "general"
# were reserved in the Spring code but never implemented.
X_TALK = "xtalk"
BANDWIDTH_OPT = "bw-opt"
PSION_TWO = "p2"


class XTalkClient(ToolClient):
    tool_name = X_TALK


class BWOptClient(GenericSchematicMixin, ToolClient):
    tool_name = BANDWIDTH_OPT


class PsionTwoClient(GenericSchematicMixin, SvgFileMixin, ToolClient):
    tool_name = PSION_TWO
