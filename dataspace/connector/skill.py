"""The hub's permanent context as one MCP skill (skills extension, SEP-2640).

Clients that load skills read it once; others still get the same text with every vochub_search.
The text is read from the hub on each request, so the hub stays the only copy.
"""
import hashlib
import json
from collections.abc import Awaitable, Callable

from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp_types import PaginatedRequestParams, RequestParams

NAME = "accessibility-answers"
URI = f"skill://{NAME}/SKILL.md"
DESCRIPTION = ("Rules for answering with this accessibility data space: which sources to trust first, how to "
               "compare sources and say how strong the backing of each fact is, how to cite and lay out the "
               "answer. Load before answering a question about accessible places, trips or travel.")


def skill_md(context: str) -> str:
    # json.dumps gives a valid YAML string, whatever the description contains
    return f"---\nname: {NAME}\ndescription: {json.dumps(DESCRIPTION)}\n---\n\n{context}"


def entry(text: str) -> dict:
    data = text.encode("utf-8")
    return {"uri": URI, "frontmatter": {"name": NAME, "description": DESCRIPTION},
            "resources": [{"uri": URI, "mimeType": "text/markdown", "size": len(data),
                           "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}


class GetSkillParams(RequestParams):
    uri: str


class Skills(Extension):
    identifier = "io.modelcontextprotocol/skills"

    def __init__(self, load: Callable[[], Awaitable[str]]):
        self._load = load  # returns the full SKILL.md text

    def methods(self):
        return (MethodBinding("skills/list", PaginatedRequestParams, self._list),
                MethodBinding("skills/get", GetSkillParams, self._get))

    async def _list(self, ctx, params):
        return {"resultType": "complete", "skills": [entry(await self._load())], "ttlMs": 3_600_000,
                "cacheScope": "public"}

    async def _get(self, ctx, params):
        if params.uri != URI:
            raise MCPError(-32602, f"Unknown skill: {params.uri}")
        return {"skill": entry(await self._load())}
