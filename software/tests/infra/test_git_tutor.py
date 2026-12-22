from __future__ import annotations

import unittest

from schemaorg.release.git_tutor import GitTutor


class TestGitTutor(unittest.TestCase):
    def test_command_formatters(self) -> None:
        self.assertEqual(
            GitTutor.commit(["a.txt", "b c.txt"], "Release 30.2"),
            (
                "git add -- a.txt 'b c.txt'",
                'git commit -m "Release 30.2" --only -- a.txt \'b c.txt\'',
            ),
        )
        self.assertEqual(
            GitTutor.commit(["a.txt"], 'Release $ver "quoted"'),
            (
                "git add -- a.txt",
                """git commit -m 'Release $ver "quoted"' --only -- a.txt""",
            ),
        )
        self.assertEqual(
            GitTutor.commit(["a.txt"], "Release 30.2!"),
            ("git add -- a.txt", "git commit -m 'Release 30.2!' --only -- a.txt"),
        )
        with self.assertRaises(ValueError):
            GitTutor.commit([], "Release 30.2")
        self.assertEqual(
            GitTutor.push_branch("main", "upstream"),
            "git push upstream main",
        )
        self.assertEqual(
            GitTutor.tag("v30.2", "Release 30.2"),
            'git tag -a v30.2 -m "Release 30.2"',
        )
        self.assertEqual(
            GitTutor.push_tag("v30.2", "upstream"),
            "git push upstream refs/tags/v30.2",
        )
        self.assertEqual(
            GitTutor.revert_tracked(["versions.json"], ("data/releases/30.2",)),
            "git reset --quiet HEAD -- versions.json data/releases/30.2 "
            "&& git checkout -- versions.json",
        )
        with self.assertRaises(ValueError):
            GitTutor.revert_tracked([])
        self.assertEqual(GitTutor.status(), "git status")
        self.assertEqual(
            GitTutor.cherry_pick_recovery(),
            ("git cherry-pick --continue", "git cherry-pick --abort"),
        )
        self.assertEqual(
            GitTutor.delete_branch("release/30.2"),
            "git checkout main && git branch -D release/30.2",
        )
        self.assertEqual(
            GitTutor.delete_branch("release/30.2", remote="origin"),
            "git checkout main && git branch -D release/30.2 "
            "&& git push --delete -- origin refs/heads/release/30.2",
        )


if __name__ == "__main__":
    unittest.main()
