from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
from typing import Any
import unittest

from schemaorg.release.gcloud_deploy import (
    TARGETS,
    appengine_version_id,
    deploy,
    version_url,
)


class TestGcloudDeploy(unittest.TestCase):
    def _make_site(
        self,
        *,
        with_yaml: bool = True,
        same_releases: bool = False,
    ) -> tuple[Path, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        site_dir = root / "site"
        (site_dir / "gcloud").mkdir(parents=True)
        if with_yaml:
            (site_dir / "gcloud/schemaorg.yaml").write_text(
                "service: default\n", encoding="utf-8"
            )
            (site_dir / "gcloud/handlers-template.yaml").write_text(
                "handlers: []\n", encoding="utf-8"
            )
        releases_src = site_dir / "releases" if same_releases else root / "data/releases"
        (releases_src / "30.2").mkdir(parents=True)
        (releases_src / "30.2/schemaorg.owl").write_text(
            "<owl/>", encoding="utf-8"
        )
        return site_dir, releases_src

    def test_appengine_version_id_and_version_url(self) -> None:
        self.assertEqual(appengine_version_id("30.2"), "30-2")
        self.assertEqual(appengine_version_id(" 31.0 "), "31-0")
        self.assertEqual(appengine_version_id("30.2-RC1"), "30-2-rc1")
        self.assertEqual(
            version_url(TARGETS["staging"], "30.2"),
            "https://30-2-dot-schemaorg-staging.uc.r.appspot.com",
        )
        for bad in ("", ".30", "30.", "30_2", "a" * 64):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    appengine_version_id(bad)

    def test_deploy_stages_runs_and_cleans_up_even_on_error(self) -> None:
        site_dir, releases_src = self._make_site()
        calls: list[list[str]] = []
        call_kwargs: list[dict[str, Any]] = []

        def ok_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            call_kwargs.append(kwargs)
            if "deploy" in cmd:
                self.assertTrue((site_dir / "schemaorg.yaml").is_file())
                self.assertFalse((site_dir / "handlers-template.yaml").exists())
                self.assertTrue(
                    (site_dir / "releases/30.2/schemaorg.owl").is_file()
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        deployed = deploy(
            target=TARGETS["prod"],
            site_dir=site_dir,
            releases_src_dir=releases_src,
            version="30.2",
            migrate=True,
            confirm_overwrite=lambda _msg: True,
            run_cmd=ok_runner,
        )
        self.assertTrue(deployed)
        self.assertEqual(len(calls), 3)
        self.assertIn("--service=default", calls[0])
        self.assertIn("--format=value(version.id)", calls[0])
        self.assertIn("--version=30-2", calls[1])
        self.assertIn("default", calls[2])
        self.assertIn("--splits=30-2=1", calls[2])
        for kw in call_kwargs:
            self.assertEqual(kw["stdin"], subprocess.DEVNULL)
            self.assertEqual(kw["encoding"], "utf-8")
        self.assertFalse((site_dir / "schemaorg.yaml").exists())
        self.assertFalse((site_dir / "releases").exists())
        self.assertEqual(
            (releases_src / "30.2/schemaorg.owl").read_text(encoding="utf-8"),
            "<owl/>",
        )

        # migrate=False skips set-traffic.
        calls.clear()
        self.assertTrue(
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=False,
                confirm_overwrite=lambda _msg: True,
                run_cmd=ok_runner,
            )
        )
        self.assertEqual(len(calls), 2)

        def failing_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            if "deploy" in cmd:
                raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with self.assertRaises(subprocess.CalledProcessError):
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=True,
                confirm_overwrite=lambda _msg: True,
                run_cmd=failing_runner,
            )
        self.assertFalse((site_dir / "schemaorg.yaml").exists())
        self.assertFalse((site_dir / "releases").exists())

    def test_deploy_preserves_in_place_releases_dir(self) -> None:
        site_dir, releases_src = self._make_site(same_releases=True)

        def ok_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            if "deploy" in cmd:
                self.assertTrue(
                    (site_dir / "releases/30.2/schemaorg.owl").is_file()
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        self.assertTrue(
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=False,
                confirm_overwrite=lambda _msg: True,
                run_cmd=ok_runner,
            )
        )
        self.assertTrue((releases_src / "30.2/schemaorg.owl").is_file())
        self.assertFalse((site_dir / "schemaorg.yaml").exists())

    def test_deploy_aborts_on_unconfirmed_live_conflict(self) -> None:
        site_dir, releases_src = self._make_site()
        calls: list[list[str]] = []

        def live_conflict_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            self.assertFalse((site_dir / "releases").exists())
            return subprocess.CompletedProcess(
                cmd, 0, stdout="30-2\n", stderr=""
            )

        deployed = deploy(
            target=TARGETS["prod"],
            site_dir=site_dir,
            releases_src_dir=releases_src,
            version="30.2",
            migrate=True,
            confirm_overwrite=lambda _msg: False,
            run_cmd=live_conflict_runner,
        )
        self.assertFalse(deployed)
        self.assertEqual(len(calls), 1)
        self.assertFalse((site_dir / "schemaorg.yaml").exists())
        self.assertFalse((site_dir / "releases").exists())

    def test_deploy_validates_target_yaml_and_surfaces_list_stderr(self) -> None:
        site_dir, releases_src = self._make_site(with_yaml=False)

        with self.assertRaises(FileNotFoundError):
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=False,
                confirm_overwrite=lambda _msg: True,
            )

        (site_dir / "gcloud/schemaorg.yaml").write_text(
            "service: default\n", encoding="utf-8"
        )

        def auth_error_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="ERROR: credentials expired\n"
            )

        with self.assertRaises(RuntimeError) as ctx:
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=False,
                confirm_overwrite=lambda _msg: True,
                run_cmd=auth_error_runner,
            )
        self.assertIn("credentials expired", str(ctx.exception))

    def test_deploy_rejects_overlapping_or_preexisting_releases(self) -> None:
        site_dir, _ = self._make_site(same_releases=True)
        for bad_src in (site_dir / "releases/30.2", site_dir):
            with self.subTest(bad_src=bad_src):
                with self.assertRaises(ValueError):
                    deploy(
                        target=TARGETS["prod"],
                        site_dir=site_dir,
                        releases_src_dir=bad_src,
                        version="30.2",
                        migrate=False,
                        confirm_overwrite=lambda _msg: True,
                    )
        self.assertTrue((site_dir / "releases/30.2/schemaorg.owl").is_file())

        site_dir, releases_src = self._make_site()
        existing = site_dir / "releases/keep.txt"
        existing.parent.mkdir()
        existing.write_text("keep", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=False,
                confirm_overwrite=lambda _msg: True,
            )
        self.assertTrue(existing.is_file())

        site_dir, releases_src = self._make_site()
        broken_link = site_dir / "releases"
        broken_link.symlink_to(site_dir / "nonexistent")
        with self.assertRaises(FileExistsError):
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=False,
                confirm_overwrite=lambda _msg: True,
            )
        self.assertTrue(broken_link.is_symlink())


if __name__ == "__main__":
    unittest.main()
