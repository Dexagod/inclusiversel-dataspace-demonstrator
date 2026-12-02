import asyncio
import hashlib

import pytest
import yaml
from mcp.shared.exceptions import MCPError

import skill


def test_skill_md_has_frontmatter_and_matching_digest():
    text = skill.skill_md("# Rules\nCompare sources: \"quoted\": yes")
    front = yaml.safe_load(text.split("---")[1])
    assert front == {"name": skill.NAME, "description": skill.DESCRIPTION}
    assert skill.URI.split("/")[-2] == front["name"]  # the spec requires the path to end in the skill name
    file = skill.entry(text)["resources"][0]
    assert file["size"] == len(text.encode()) and file["digest"] == "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def test_get_rejects_unknown_skill():
    async def load(): return skill.skill_md("x")
    ext = skill.Skills(load)
    assert asyncio.run(ext._get(None, skill.GetSkillParams(uri=skill.URI)))["skill"]["uri"] == skill.URI
    with pytest.raises(MCPError):
        asyncio.run(ext._get(None, skill.GetSkillParams(uri="skill://other/SKILL.md")))
