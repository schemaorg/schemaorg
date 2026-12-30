from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from schemaorg.layout import InputLayout
from schemaorg.progress import NullProgressReporter
from schemaorg.release.changelog import (
    ChangelogData,
    CommitChange,
    ReleaseChanges,
    classify_commit,
    collect_changes,
    find_baseline,
    prepare_changelog,
    render_changelog_brief,
    render_default_row,
)
from schemaorg.release.git_repo import GitRepo
from schemaorg.tasks.compare_vocabulary import TermDiff, VocabularyDiffReport


class TestReleaseChangelog(unittest.TestCase):
    def test_classify_commit_splits_schema_infra_and_other(self) -> None:
        self.assertEqual(
            classify_commit([
                "data/schema.ttl",
                "data/releases/next/schemaorg-all-https.ttl",
            ]),
            ("schema", ("data/schema.ttl",)),
        )
        # Mixed schema + test commit still surfaces under schema.
        self.assertEqual(
            classify_commit([
                "data/ext/pending/issue-1.ttl",
                "software/tests/test_basics.py",
            ]),
            ("schema", ("data/ext/pending/issue-1.ttl",)),
        )
        # Exporter edits refreshing data/releases/next/ and CI/template edits stay infra.
        self.assertEqual(
            classify_commit([
                "software/schemaorg/renderers/owl_renderer.py",
                "data/releases/next/schemaorg.owl",
            ]),
            ("infra", ()),
        )
        self.assertEqual(
            classify_commit([".github/workflows/ci_tests.yml"]),
            ("infra", ()),
        )
        # Stats dumps, docs, markdown guides, and generated-only refreshes go to other.
        for files in (
            [
                "data/public_stats/google/2026/11/data_2026_11.csv",
                "data/public_stats/google/2026/11/data_2026_11.json",
            ],
            ["docs/datamodel.html", "README.md"],
            ["software/RELEASING.md"],
            ["data/collab/x.md"],
            ["data/releases/next/schemaorg-all-examples.txt"],
        ):
            self.assertEqual(classify_commit(files), ("other", ()), msg=files)

    def test_baseline_tags_and_three_group_collection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = GitRepo(root)
            repo.run(["init"])
            repo.run(["config", "user.email", "test@example.com"])
            repo.run(["config", "user.name", "Tester"])

            (root / "versions.json").write_text(
                '{"schemaversion": "30.1"}\n', encoding="utf-8"
            )
            repo.run(["add", "versions.json"])
            repo.run(["commit", "-m", "Release 30.1"])

            # Missing tag must raise rather than silently falling back to versions.json.
            with self.assertRaises(RuntimeError):
                find_baseline(repo, "30.1")
            base = repo.run(["rev-parse", "HEAD"]).stdout.strip()

            (root / "data/ext/pending").mkdir(parents=True)
            (root / "data/ext/pending/issue-9.ttl").write_text(
                "# ttl\n", encoding="utf-8"
            )
            (root / "data/releases/next").mkdir(parents=True)
            (root / "data/releases/next/schemaorg-all-https.ttl").write_text(
                "# gen\n", encoding="utf-8"
            )
            repo.run(["add", "data"])
            repo.run(["commit", "-m", "Add JainDiet (#4970) (#4975)"])

            (root / "software/scripts").mkdir(parents=True)
            (root / "software/scripts/build.py").write_text(
                "# tool\n", encoding="utf-8"
            )
            (root / "data/releases/next/schemaorg-all-https.ttl").write_text(
                "# gen2\n", encoding="utf-8"
            )
            repo.run(["add", "software", "data/releases/next"])
            repo.run(["commit", "-m", "Refactor exporters (#4973)"])

            (root / "data/public_stats/google/2026/11").mkdir(parents=True)
            (root / "data/public_stats/google/2026/11/data_2026_11.json").write_text(
                "{}\n", encoding="utf-8"
            )
            repo.run(["add", "data/public_stats"])
            repo.run(["commit", "-m", "Monthly Schema.org Stats Update (#5008)"])

            changes = collect_changes(repo, base)
            self.assertEqual(len(changes.schema_commits), 1)
            # Trailing PR number wins over an earlier issue reference.
            self.assertEqual(changes.schema_commits[0].pr_number, "4975")
            self.assertEqual(
                changes.schema_commits[0].subject, "Add JainDiet (#4970)"
            )
            self.assertEqual(
                changes.schema_commits[0].data_files,
                ("data/ext/pending/issue-9.ttl",),
            )
            self.assertEqual(len(changes.infra_commits), 1)
            self.assertEqual(changes.infra_commits[0].pr_number, "4973")
            self.assertEqual(len(changes.other_commits), 1)
            self.assertEqual(changes.other_commits[0].pr_number, "5008")

            # Legacy v<ver>-release works, and modern v<ver> takes precedence.
            repo.run(["tag", "-a", "v30.1-release", "-m", "legacy", base])
            self.assertEqual(find_baseline(repo, "30.1"), base)
            head = repo.run(["rev-parse", "HEAD"]).stdout.strip()
            repo.run(["tag", "-a", "v30.1", "-m", "modern", head])
            self.assertEqual(find_baseline(repo, "30.1"), head)

    def test_prepare_data_and_jinja2_templates(self) -> None:
        seven_files = tuple(f"data/f{i}.ttl" for i in range(7))
        changes = ReleaseChanges(
            baseline_sha="aaaa111",
            head_sha="bbbb222",
            schema_commits=(
                CommitChange(
                    sha="cccc333",
                    subject="Add JainDiet & <tag>",
                    first_body_line="Adds JainDiet to RestrictedDiet.",
                    pr_number="4975",
                    data_files=seven_files,
                ),
                CommitChange(
                    sha="eeee555",
                    subject="Fix example",
                    first_body_line="",
                    pr_number=None,
                    data_files=("data/examples.txt",),
                ),
            ),
            infra_commits=(
                CommitChange(
                    sha="dddd444",
                    subject="Split exporters",
                    first_body_line="",
                    pr_number="4973",
                    data_files=(),
                ),
                CommitChange(
                    sha="dddd555",
                    subject="Direct infra commit without PR",
                    first_body_line="",
                    pr_number=None,
                    data_files=(),
                ),
            ),
            other_commits=(
                CommitChange(
                    sha="ffff666",
                    subject="Update datamodel docs",
                    first_body_line="",
                    pr_number="4843",
                    data_files=(),
                ),
            ),
        )
        diff = VocabularyDiffReport(
            current_count=3029,
            previous_count=3028,
            added=("https://schema.org/JainDiet",),
            dropped=(),
            changed=tuple(
                TermDiff(f"https://schema.org/Term{i}") for i in range(130)
            ),
        )
        data = ChangelogData(
            previous_version="30.1",
            next_version="30.2",
            release_date="2026-11-20",
            changes=changes,
            vocab_diff=diff,
        )

        brief = render_changelog_brief(data)
        brief_lines = brief.splitlines()
        self.assertIn("https://github.com/schemaorg/schemaorg", brief)
        self.assertIn("Group 1: Schema & Examples Changes", brief)
        self.assertIn("Group 2: Infrastructure & Tooling Changes", brief)
        self.assertIn("Group 3: Documentation, Stats & Other Changes", brief)
        self.assertIn("Vocabulary Term Diff", brief)
        self.assertIn("https://schema.org/JainDiet", brief)
        # Vocab diff is not truncated.
        self.assertIn("  - https://schema.org/Term129", brief_lines)
        self.assertIn("## Instructions", brief)
        # All data files appear untruncated on their own line before Note / next bullet.
        self.assertIn(f"  Files: {', '.join(seven_files)}", brief_lines)
        self.assertIn("  Note: Adds JainDiet to RestrictedDiet.", brief_lines)
        self.assertIn("  Files: data/examples.txt", brief_lines)
        # Infra PR link appears in brief so it can be cited in the summary.
        self.assertIn(
            "- `dddd444` [PR #4973](https://github.com/schemaorg/schemaorg/pull/4973): Split exporters",
            brief_lines,
        )
        # Markdown template must NOT HTML-escape raw HTML snippets.
        self.assertIn('<span id="v30.2"></span>', brief)
        self.assertIn('<a href="/TermName">TermName</a>', brief)

        row = render_default_row(data)
        self.assertTrue(row.startswith("<tr>"))
        self.assertIn("PR #4975</a>", row)
        self.assertIn("PR #4973</a>", row)
        self.assertIn("PR #4843</a>", row)
        self.assertNotIn("PR #None", row)
        # HTML template must autoescape untrusted commit subjects.
        self.assertIn("Add JainDiet &amp; &lt;tag&gt;", row)

    def test_prepare_changelog_vocab_diff_and_missing_previous_release(self) -> None:
        mini_ttl = (
            "@prefix : <https://schema.org/> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            ':Thing a rdfs:Class ; rdfs:label "Thing" .\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = GitRepo(root)
            repo.run(["init", "-b", "main"])
            repo.run(["config", "user.email", "test@example.com"])
            repo.run(["config", "user.name", "Tester"])
            (root / "versions.json").write_text(
                json.dumps(
                    {"schemaversion": "30.1", "releaseLog": {"30.1": "2026-09-16"}}
                ),
                encoding="utf-8",
            )
            (root / "data/releases/30.1").mkdir(parents=True)
            (root / "data/releases/30.1/schemaorg-all-https.ttl").write_text(
                mini_ttl, encoding="utf-8"
            )
            (root / "data/schema.ttl").write_text(mini_ttl, encoding="utf-8")
            repo.run(["add", "."])
            repo.run(["commit", "-m", "Release 30.1"])
            repo.run(["tag", "-a", "v30.1", "-m", "Release 30.1"])

            (root / "data/schema.ttl").write_text(
                mini_ttl + ':Widget a rdfs:Class ; rdfs:label "Widget" .\n',
                encoding="utf-8",
            )
            repo.run(["add", "data/schema.ttl"])
            repo.run(["commit", "-m", "Add Widget (#5001)"])

            layout = InputLayout(root)
            data, note = prepare_changelog(
                repo, layout, "30.2", "2026-11-20", NullProgressReporter()
            )
            self.assertIsNone(note)
            self.assertEqual(len(data.changes.schema_commits), 1)
            self.assertIsNotNone(data.vocab_diff)
            assert data.vocab_diff is not None
            self.assertIn("https://schema.org/Widget", data.vocab_diff.added)

            # Missing previous release TTL yields vocab_diff=None with a skipped note.
            (root / "data/releases/30.1/schemaorg-all-https.ttl").unlink()
            data2, note2 = prepare_changelog(
                repo, layout, "30.2", "2026-11-20", NullProgressReporter()
            )
            self.assertIsNone(data2.vocab_diff)
            self.assertIsNotNone(note2)


if __name__ == "__main__":
    unittest.main()
