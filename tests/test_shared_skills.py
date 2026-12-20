import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from freehand import session
from freehand.runtime import auth


class TestSharedSkills(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.shared = self.home / ".agents" / "skills"
        self.shared.mkdir(parents=True)
        self.managed = self.home / "custom" / "skills"
        for target, attribute, path in ((Path, "home", self.home), (auth, "home", self.managed.parent)):
            mocked = patch.object(target, attribute, autospec=True, return_value=path)
            mocked.start()
            self.addCleanup(mocked.stop)

    def test_linked_skill__keeps_alias_and_skips_broken_links(self) -> None:
        library = self.home / "library"
        library.mkdir()
        (library / "SKILL.md").write_text("---\ndescription: Shared notes\n---\n", encoding="utf-8")
        alias = self.shared / "notes"
        try:
            alias.symlink_to(library, target_is_directory=True)
            (self.shared / "missing").symlink_to(self.home / "absent", target_is_directory=True)
            (self.shared / "loop").symlink_to(self.shared / "loop", target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Directory symlinks unavailable: {exc}")
        skills = session.skills(self.home, project=False)
        self.assertEqual([("notes", str(alias / "SKILL.md"))], [(s["name"], s["path"]) for s in skills])

    def test_trusted_home_with_custom_freehand_home__managed_skill_still_wins(self) -> None:
        for root in (self.shared, self.managed):
            skill = root / "notes" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("---\nname: release-notes\n---\n", encoding="utf-8")
        with patch.object(session, "git_root", autospec=True, return_value=None):
            skills = session.skills(self.home, project=True)
        self.assertEqual([str(self.managed / "notes" / "SKILL.md")], [s["path"] for s in skills])
