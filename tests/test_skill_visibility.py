import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANTIGRAVITY_BODY_LIMIT = 24_000


def frontmatter(skill: Path) -> list[str]:
    lines = (skill / "SKILL.md").read_text(encoding="utf-8").splitlines()
    return lines[1:lines.index("---", 1)]


class SkillVisibility(unittest.TestCase):
    """The visible list in the catalogue is the only list; every other skill carries both host flags."""

    def setUp(self):
        selection = json.loads((ROOT / "catalogue" / "selected-skills.json").read_text(encoding="utf-8"))
        self.visible = set(selection["commonly_advertised"])
        self.skills = sorted(path for path in (ROOT / "skills").iterdir() if path.is_dir())

    def test_every_skill_is_visible_or_carries_both_flags(self):
        self.assertTrue(self.visible <= {path.name for path in self.skills}, "visible list names a missing skill")
        for skill in self.skills:
            claude = "disable-model-invocation: true" in (line.strip() for line in frontmatter(skill))
            policy = skill / "agents" / "openai.yaml"
            codex = policy.is_file() and re.search(
                r"^policy:\s*\n(?:[ \t]+.*\n)*?[ \t]+allow_implicit_invocation:\s*false\s*$",
                policy.read_text(encoding="utf-8"), re.M) is not None
            with self.subTest(skill=skill.name):
                if skill.name in self.visible:
                    self.assertFalse(claude or codex, "a visible skill must carry neither flag")
                else:
                    self.assertTrue(claude, "add 'disable-model-invocation: true' to the SKILL.md frontmatter")
                    self.assertTrue(codex, "add 'policy:\\n  allow_implicit_invocation: false' to agents/openai.yaml")

    def test_no_skill_body_exceeds_the_antigravity_limit(self):
        for skill in self.skills:
            text = (skill / "SKILL.md").read_text(encoding="utf-8").split("\n---\n", 1)[1]
            with self.subTest(skill=skill.name):
                self.assertLessEqual(len(text.encode("utf-8")), ANTIGRAVITY_BODY_LIMIT,
                                     "move sections into references/ with a pointer line")


if __name__ == "__main__":
    unittest.main()
