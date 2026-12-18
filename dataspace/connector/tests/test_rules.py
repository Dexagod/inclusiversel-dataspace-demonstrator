"""The rules for searching and answering come from dataspace/config and travel where models expect directions:
the vochub_search description, the server instructions and the skill. Not in tool answers."""
import asyncio
import json
from pathlib import Path

from starlette.testclient import TestClient

import server
import skill

CONFIG = Path(__file__).resolve().parent.parent.parent / "config"
SEARCH = (CONFIG / "search-rules.md").read_text(encoding="utf-8")
ANSWER = (CONFIG / "answer-rules.md").read_text(encoding="utf-8")


def tools():
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def test_search_rules_in_vochub_search_description():
    assert SEARCH.strip() in tools()["vochub_search"].description


def test_answer_rules_in_instructions_and_skill():
    assert ANSWER.strip() in server.mcp.instructions
    assert asyncio.run(server._skill_md()) == skill.skill_md(ANSWER)


def test_vochub_search_answer_has_no_rules(monkeypatch):
    asked = []

    async def get_json(url, **params):
        asked.append(url)
        return [{"text": "passage"}]

    monkeypatch.setattr(server, "_get_json", get_json)
    out = json.loads(asyncio.run(server.vochub_search(question="level A")).text)
    assert out == {"results": [{"text": "passage"}]} and not any(u.endswith("/context") for u in asked)


def test_rules_route_shows_what_agents_get():
    with TestClient(server.mcp.streamable_http_app(stateless_http=True), base_url="http://127.0.0.1:8800") as c:
        r = c.get("/rules")
    data = r.json()
    assert r.status_code == 200 and data["instructions"] == server.mcp.instructions
    assert data["skill"] == skill.skill_md(ANSWER)
    assert data["tools"]["vochub_search"] == tools()["vochub_search"].description and len(data["tools"]) == 5
