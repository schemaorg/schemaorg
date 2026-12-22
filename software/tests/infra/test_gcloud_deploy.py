from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from typing import Any
import unittest
from unittest import mock

from rich.console import Console

from gcloud.deploy import (
    TARGETS,
    AppEngineTarget,
    DeployOutcome,
    PreflightResult,
    TrafficMigrationError,
    appengine_version_id,
    deploy,
    deploy_interactive,
    describe_deploy,
    is_official_repo_url,
    parse_args,
    preflight,
    preflight_interactive,
    prompt_staging_target,
    prompt_target,
    retry_command,
    run_cli,
    staging_target,
    version_url,
)


def _make_console(width: int = 120) -> tuple[Console, io.StringIO]:
    buf = io.StringIO()
    return Console(file=buf, force_terminal=False, width=width), buf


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

        def failing_migrate_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            if "set-traffic" in cmd:
                raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with self.assertRaises(TrafficMigrationError):
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=True,
                confirm_overwrite=lambda _msg: True,
                run_cmd=failing_migrate_runner,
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

        # Pre-existing root YAML file or symlink must not be overwritten or deleted.
        site_dir, releases_src = self._make_site()
        existing_yaml = site_dir / "schemaorg.yaml"
        existing_yaml.write_text("custom: true\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=False,
                confirm_overwrite=lambda _msg: True,
            )
        self.assertEqual(
            existing_yaml.read_text(encoding="utf-8"), "custom: true\n"
        )
        existing_yaml.unlink()
        yaml_target = site_dir.parent / "keep.yaml"
        yaml_target.write_text("precious: true\n", encoding="utf-8")
        existing_yaml.symlink_to(yaml_target)
        with self.assertRaises(FileExistsError):
            deploy(
                target=TARGETS["prod"],
                site_dir=site_dir,
                releases_src_dir=releases_src,
                version="30.2",
                migrate=False,
                confirm_overwrite=lambda _msg: True,
            )
        self.assertTrue(existing_yaml.is_symlink())
        self.assertEqual(
            yaml_target.read_text(encoding="utf-8"), "precious: true\n"
        )

    def test_staging_target_is_production_and_describe_deploy(self) -> None:
        self.assertFalse(TARGETS["staging"].is_production)
        self.assertTrue(TARGETS["prod"].is_production)
        self.assertIs(staging_target(" schemaorg-staging "), TARGETS["staging"])

        custom = staging_target("my-staging")
        self.assertEqual(custom.project, "my-staging")
        self.assertEqual(custom.yaml_file, "other.yaml")
        self.assertEqual(custom.url, "https://my-staging.uc.r.appspot.com")
        self.assertFalse(custom.is_production)

        legacy = staging_target("example.com:my-staging")
        self.assertEqual(legacy.project, "example.com:my-staging")

        for bad in (
            "",
            "   ",
            "bad project",
            "schemaorgae",
            "-flag",
            "--help",
            "BadCase",
            "my_proj",
            "foo;rm",
            "foo[/red]",
            "abc",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    staging_target(bad)

        self.assertEqual(
            describe_deploy("30.2", release_mode=False, staging=custom),
            "Would deploy software/site/ to my-staging as version 30-2",
        )
        self.assertEqual(
            describe_deploy("30.2", release_mode=True, staging=custom),
            "Would deploy software/site/ to schemaorgae as version 30-2",
        )
        self.assertEqual(
            retry_command(custom, "30.2"),
            "gcloud_deploy --project my-staging --version 30.2",
        )
        self.assertEqual(
            retry_command(TARGETS["prod"], "30.2"),
            "gcloud_deploy --prod --version 30.2",
        )

    def test_preflight_checks_config_auth_and_app_engine_access(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gcloud_dir = Path(tmp) / "gcloud"
            gcloud_dir.mkdir()

            # Missing target YAML fails before invoking gcloud.
            res_missing_yaml = preflight(TARGETS["staging"], gcloud_dir)
            self.assertFalse(res_missing_yaml.ok)
            self.assertIn("stagingschemaorg.yaml", res_missing_yaml.error or "")

            (gcloud_dir / "stagingschemaorg.yaml").write_text(
                "service: default\n", encoding="utf-8"
            )
            (gcloud_dir / "schemaorg.yaml").write_text(
                "service: default\n", encoding="utf-8"
            )

            def missing_gcloud(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                raise FileNotFoundError(2, "No such file", "gcloud")

            res_no_cli = preflight(
                TARGETS["staging"], gcloud_dir, run_cmd=missing_gcloud
            )
            self.assertFalse(res_no_cli.ok)
            self.assertIn("not found on PATH", res_no_cli.error or "")

            def unexec_gcloud(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                raise PermissionError(13, "Permission denied", "gcloud")

            res_perm_cli = preflight(
                TARGETS["staging"], gcloud_dir, run_cmd=unexec_gcloud
            )
            self.assertFalse(res_perm_cli.ok)
            self.assertIn("Permission denied", res_perm_cli.error or "")

            def no_account(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(cmd, 0, stdout="\n", stderr="")

            res_no_acct = preflight(
                TARGETS["staging"], gcloud_dir, run_cmd=no_account
            )
            self.assertFalse(res_no_acct.ok)
            self.assertIn("No active gcloud account", res_no_acct.error or "")
            self.assertIn("gcloud auth login", res_no_acct.hint or "")

            def expired_token(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[1] == "auth":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="dev@example.com\n", stderr=""
                    )
                return subprocess.CompletedProcess(
                    cmd,
                    1,
                    stdout="",
                    stderr="ERROR: Reauthentication failed. Run gcloud auth login.\n",
                )

            res_expired = preflight(
                TARGETS["staging"], gcloud_dir, run_cmd=expired_token
            )
            self.assertFalse(res_expired.ok)
            self.assertEqual(res_expired.account, "dev@example.com")
            self.assertIn("gcloud auth login", res_expired.hint or "")

            def staging_perm_denied(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[1] == "auth":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="dev@example.com\n", stderr=""
                    )
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="ERROR: PERMISSION_DENIED\n"
                )

            res_perm = preflight(
                TARGETS["staging"], gcloud_dir, run_cmd=staging_perm_denied
            )
            self.assertFalse(res_perm.ok)
            self.assertIn("--staging-project", res_perm.hint or "")

            # Happy path checks active account + lightweight App Engine probe.
            seen_cmds: list[list[str]] = []

            def ok_runner(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                seen_cmds.append(cmd)
                if cmd[1] == "auth":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="dev@example.com\n", stderr=""
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout="30-1\n", stderr="")

            res_ok = preflight(TARGETS["prod"], gcloud_dir, run_cmd=ok_runner)
            self.assertEqual(res_ok, PreflightResult(ok=True, account="dev@example.com"))
            self.assertEqual(len(seen_cmds), 2)
            self.assertIn("--limit=1", seen_cmds[1])
            self.assertIn("schemaorgae", seen_cmds[1])

    def test_preflight_interactive_retry_continue_and_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gcloud_dir = Path(tmp) / "gcloud"
            gcloud_dir.mkdir()
            (gcloud_dir / "stagingschemaorg.yaml").write_text(
                "service: default\n", encoding="utf-8"
            )

            attempts = 0

            def flaky_auth(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                nonlocal attempts
                if cmd[1] == "auth":
                    attempts += 1
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="dev@example.com\n", stderr=""
                    )
                if attempts == 1:
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="ERROR: token expired\n"
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout="30-1\n", stderr="")

            # [r]etry succeeds on second attempt.
            console, buf = _make_console()
            with mock.patch("sys.stdin", io.StringIO("r\n")):
                self.assertTrue(
                    preflight_interactive(
                        TARGETS["staging"], gcloud_dir, console, run_cmd=flaky_auth
                    )
                )
            self.assertEqual(attempts, 2)
            self.assertIn(
                "GCloud preflight failed ([r]etry / [c]ontinue without GCloud check / [a]bort)",
                buf.getvalue(),
            )
            self.assertIn("GCloud preflight OK: dev@example.com", buf.getvalue())

            # [c]ontinue proceeds without blocking.
            def always_expired(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[1] == "auth":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="dev@example.com\n", stderr=""
                    )
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="ERROR: token expired\n"
                )

            console2, buf2 = _make_console()
            with mock.patch("sys.stdin", io.StringIO("c\n")):
                self.assertTrue(
                    preflight_interactive(
                        TARGETS["staging"], gcloud_dir, console2, run_cmd=always_expired
                    )
                )
            self.assertIn("Continuing without GCloud preflight", buf2.getvalue())

            # [a]bort returns False.
            console3, _ = _make_console()
            with mock.patch("sys.stdin", io.StringIO("a\n")):
                self.assertFalse(
                    preflight_interactive(
                        TARGETS["staging"], gcloud_dir, console3, run_cmd=always_expired
                    )
                )

    def test_prompt_staging_and_target_selection(self) -> None:
        # Bracketed default preserved verbatim and returned directly on Enter.
        bracketed = AppEngineTarget(
            project="foo[/red]",
            yaml_file="other.yaml",
            url="https://example.com",
        )
        console, buf = _make_console()
        with mock.patch("sys.stdin", io.StringIO("\n")):
            picked = prompt_staging_target(bracketed, console)
        self.assertIs(picked, bracketed)
        self.assertIn("Staging GCP project (foo[/red]): ", buf.getvalue())

        # Prod project rejected during staging prompt, then custom accepted.
        console2, buf2 = _make_console()
        with mock.patch("sys.stdin", io.StringIO("schemaorgae\nmy-staging\n")):
            picked2 = prompt_staging_target(TARGETS["staging"], console2)
        self.assertEqual(picked2.project, "my-staging")
        self.assertIn("Refusing to use production project 'schemaorgae'", buf2.getvalue())

        # prompt_target omits prod when release_mode=False; offers prod when True.
        console3, _ = _make_console()
        with mock.patch("sys.stdin", io.StringIO("2\n")):
            self.assertIsNone(prompt_target(console3, release_mode=False))

        console4, _ = _make_console()
        with mock.patch("sys.stdin", io.StringIO("1\n")):
            self.assertEqual(
                prompt_target(console4, release_mode=True), TARGETS["prod"]
            )

    def test_deploy_interactive_gates_and_errors(self) -> None:
        site_dir, releases_src = self._make_site()
        (site_dir / "gcloud/stagingschemaorg.yaml").write_text(
            "service: default\n", encoding="utf-8"
        )

        def ok_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        # Prod target is hard-blocked without release_mode=True.
        console0, _ = _make_console()
        with mock.patch("sys.stdin", io.StringIO("y\n")):
            with self.assertRaises(RuntimeError):
                deploy_interactive(
                    TARGETS["prod"],
                    site_dir,
                    releases_src,
                    "30.2",
                    console0,
                    ok_runner,
                    release_mode=False,
                )

        # Unmigrated deploy prints NOT LIVE + preview QA URL + intact migrate command at 55 cols.
        cmds: list[list[str]] = []

        def recording_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        console, buf = _make_console(width=55)
        with mock.patch("sys.stdin", io.StringIO("n\n")):
            outcome = deploy_interactive(
                TARGETS["staging"],
                site_dir,
                releases_src,
                "30.2",
                console,
                recording_runner,
                release_mode=False,
            )
        self.assertEqual(
            outcome,
            DeployOutcome(
                returncode=0,
                deployed=True,
                live=False,
                is_production=False,
                url="https://30-2-dot-schemaorg-staging.uc.r.appspot.com",
            ),
        )
        self.assertIn("NOT LIVE", buf.getvalue())
        self.assertIn("Point https://staging.schema.org to 30-2 after upload?", buf.getvalue())
        self.assertIn("https://30-2-dot-schemaorg-staging.uc.r.appspot.com", buf.getvalue())
        lines = [line.strip() for line in buf.getvalue().splitlines()]
        self.assertIn(
            "QA: https://30-2-dot-schemaorg-staging.uc.r.appspot.com/docs/qa.html",
            lines,
        )
        self.assertIn(
            "gcloud --project schemaorg-staging app services set-traffic default --splits=30-2=1",
            lines,
        )
        self.assertFalse(any("set-traffic" in c for c in cmds))

        # Declined live overwrite stops cleanly without reporting "Deployed".
        def conflict_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 0, stdout="30-2\n", stderr="")

        console2, buf2 = _make_console()
        with mock.patch("sys.stdin", io.StringIO("y\nn\n")):
            outcome2 = deploy_interactive(
                TARGETS["prod"],
                site_dir,
                releases_src,
                "30.2",
                console2,
                conflict_runner,
                release_mode=True,
            )
        self.assertEqual(
            outcome2,
            DeployOutcome(returncode=0, deployed=False, live=False, is_production=True),
        )
        self.assertIn("Skipped deploy to schemaorgae.", buf2.getvalue())
        self.assertNotIn("Deployed 30-2", buf2.getvalue())

        # Missing gcloud binary returns 1 cleanly via FileNotFoundError.
        def missing_gcloud(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError(2, "No such file", "gcloud")

        console3, buf3 = _make_console()
        with mock.patch("sys.stdin", io.StringIO("y\n")):
            outcome3 = deploy_interactive(
                TARGETS["prod"],
                site_dir,
                releases_src,
                "30.2",
                console3,
                missing_gcloud,
                release_mode=True,
            )
        self.assertEqual(outcome3.returncode, 1)
        self.assertIn("'gcloud' CLI not found on PATH", buf3.getvalue())

        # gcloud permission error preserves bracketed tokens cleanly under Rich.
        def perm_error(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="",
                stderr="ERROR: [user@example.com] denied on [schemaorg-staging] [/red]",
            )

        console4, buf4 = _make_console()
        with mock.patch("sys.stdin", io.StringIO("n\n")):
            outcome4 = deploy_interactive(
                TARGETS["staging"],
                site_dir,
                releases_src,
                "30.2",
                console4,
                perm_error,
                release_mode=False,
            )
        self.assertEqual(outcome4.returncode, 1)
        self.assertIn("[schemaorg-staging]", buf4.getvalue())
        self.assertIn("[/red]", buf4.getvalue())

        # Pre-existing site_dir/releases returns 1 via FileExistsError.
        existing = site_dir / "releases/keep.txt"
        existing.parent.mkdir(parents=True)
        existing.write_text("keep", encoding="utf-8")
        console5, buf5 = _make_console()
        with mock.patch("sys.stdin", io.StringIO("n\n")):
            outcome5 = deploy_interactive(
                TARGETS["staging"],
                site_dir,
                releases_src,
                "30.2",
                console5,
                ok_runner,
                release_mode=False,
            )
        self.assertEqual(outcome5.returncode, 1)
        self.assertIn("Deploy failed:", buf5.getvalue())
        self.assertTrue(existing.is_file())

        # set-traffic failure after upload reports deployed=True, live=False + retry command.
        site_dir6, releases_src6 = self._make_site()
        (site_dir6 / "gcloud/other.yaml").write_text(
            "service: default\n", encoding="utf-8"
        )

        def partial_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            if "set-traffic" in cmd:
                raise subprocess.CalledProcessError(1, cmd)
            if "describe" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="my-eu-proj.ew.r.appspot.com\n", stderr=""
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        console6, buf6 = _make_console(width=120)
        with mock.patch("sys.stdin", io.StringIO("y\n")):
            outcome6 = deploy_interactive(
                staging_target("my-eu-proj"),
                site_dir6,
                releases_src6,
                "30.2",
                console6,
                partial_runner,
                release_mode=False,
            )
        self.assertEqual(
            outcome6,
            DeployOutcome(
                returncode=1,
                deployed=True,
                live=False,
                is_production=False,
                url="https://30-2-dot-my-eu-proj.ew.r.appspot.com",
            ),
        )
        out6 = buf6.getvalue()
        self.assertIn("Point https://my-eu-proj.ew.r.appspot.com to 30-2 after upload?", out6)
        self.assertIn("WAS uploaded to my-eu-proj", out6)
        self.assertIn("https://30-2-dot-my-eu-proj.ew.r.appspot.com/docs/qa.html", out6)
        self.assertIn(
            "gcloud --project my-eu-proj app services set-traffic default --splits=30-2=1",
            out6,
        )

        # Custom project resolves regional defaultHostname on success, falling back on error.
        def eu_ok_runner(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            if "describe" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="my-eu-proj.ew.r.appspot.com\n", stderr=""
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        console7, buf7 = _make_console()
        outcome7 = deploy_interactive(
            staging_target("my-eu-proj"),
            site_dir6,
            releases_src6,
            "30.2",
            console7,
            eu_ok_runner,
            migrate=True,
        )
        self.assertEqual(outcome7.returncode, 0)
        self.assertEqual(outcome7.url, "https://my-eu-proj.ew.r.appspot.com")
        self.assertIn("https://my-eu-proj.ew.r.appspot.com", buf7.getvalue())

        # Auth failure mid-deploy prints auth hint and succeeds when user retries.
        existing.unlink()
        (site_dir / "releases").rmdir()
        deploy_attempts = 0

        def flaky_deploy(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            nonlocal deploy_attempts
            if "list" in cmd:
                deploy_attempts += 1
                if deploy_attempts == 1:
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="ERROR: Reauthentication needed\n"
                    )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        console8, buf8 = _make_console()
        with mock.patch("sys.stdin", io.StringIO("y\ny\n")):
            outcome8 = deploy_interactive(
                TARGETS["prod"],
                site_dir,
                releases_src,
                "30.2",
                console8,
                flaky_deploy,
                release_mode=True,
            )
        self.assertEqual(
            outcome8,
            DeployOutcome(
                returncode=0,
                deployed=True,
                live=True,
                is_production=True,
                url="https://schema.org",
            ),
        )
        self.assertEqual(deploy_attempts, 2)
        self.assertIn("Switch LIVE https://schema.org to 30-2 immediately", buf8.getvalue())
        self.assertIn("gcloud auth login", buf8.getvalue())
        self.assertIn("Deployed 30-2 to schemaorgae", buf8.getvalue())

        # Uncaptured CalledProcessError from gcloud app deploy still prints the auth hint.
        def deploy_fails(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            if "deploy" in cmd:
                raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        console9, buf9 = _make_console()
        with mock.patch("sys.stdin", io.StringIO("n\n")):
            outcome9 = deploy_interactive(
                TARGETS["staging"],
                site_dir,
                releases_src,
                "30.2",
                console9,
                deploy_fails,
                migrate=False,
            )
        self.assertEqual(outcome9.returncode, 1)
        self.assertIn("gcloud auth login", buf9.getvalue())

    def test_parse_args_and_standalone_cli(self) -> None:
        default_args = parse_args([])
        self.assertFalse(default_args.prod)
        self.assertIsNone(default_args.target)

        custom_args = parse_args(["-p", "my-preview", "-v", "30.2", "--no-migrate"])
        self.assertEqual(custom_args.target.project, "my-preview")
        self.assertEqual(custom_args.target.yaml_file, "other.yaml")
        self.assertTrue(custom_args.no_migrate)

        prod_args = parse_args(["--prod", "-y", "custom.yaml"])
        self.assertTrue(prod_args.target.is_production)
        self.assertEqual(prod_args.target.project, "schemaorgae")
        self.assertEqual(prod_args.target.yaml_file, "custom.yaml")

        for bad_argv in (
            ["-p", "schemaorgae"],
            ["-p=-flag"],
            ["-v", "bad_ver"],
            ["-y", "../evil.yaml"],
            ["-y=-flag.yaml"],
            ["-y", ".yaml"],
            ["-y", "notyaml.txt"],
        ):
            with self.subTest(bad_argv=bad_argv):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        parse_args(bad_argv)

        # Standalone run_cli with -p, --no-migrate, and default version from versions.json.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / "software/site/gcloud").mkdir(parents=True)
            (repo / "software/site/gcloud/other.yaml").write_text(
                "service: default\n", encoding="utf-8"
            )
            (repo / "data/releases/30.1").mkdir(parents=True)
            (repo / "versions.json").write_text(
                '{"schemaversion": "30.1", "releaseLog": {"30.1": "2026-01-01"}}\n',
                encoding="utf-8",
            )
            cmds: list[list[str]] = []

            def ok_runner(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                cmds.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            console, buf = _make_console()
            rc = run_cli(
                parse_args(["-p", "my-preview", "--no-migrate"]),
                repo_root=repo,
                console=console,
                run_cmd=ok_runner,
            )
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertEqual(len(cmds), 3)
            self.assertIn("other.yaml", cmds[1])
            self.assertIn("--version=30-1", cmds[1])
            self.assertIn("describe", cmds[2])
            self.assertIn("Deployed 30-1 to my-preview", buf.getvalue())

            # handlers-template.yaml is absent from site/gcloud and rejected before gcloud runs.
            cmds.clear()
            console_tpl, buf_tpl = _make_console()
            with mock.patch("sys.stdin", io.StringIO("n\n")):
                rc_tpl = run_cli(
                    parse_args(["-p", "my-preview", "-y", "handlers-template.yaml", "--no-migrate"]),
                    repo_root=repo,
                    console=console_tpl,
                    run_cmd=ok_runner,
                )
            self.assertEqual(rc_tpl, 1)
            self.assertEqual(cmds, [])
            self.assertIn("handlers-template.yaml", buf_tpl.getvalue())

            # Built 'next' site is blocked from production; version mismatch warns.
            (repo / "software/site/gcloud/schemaorg.yaml").write_text(
                "service: default\n", encoding="utf-8"
            )
            (repo / "software/site/docs").mkdir(parents=True)
            counts_file = repo / "software/site/docs/jsoncounts.json"
            counts_file.write_text('{"schemaorgversion": "next"}\n', encoding="utf-8")
            cmds.clear()
            console_next, buf_next = _make_console()
            rc_next = run_cli(
                parse_args(["--prod", "--no-migrate"]),
                repo_root=repo,
                console=console_next,
                run_cmd=ok_runner,
            )
            self.assertEqual(rc_next, 1)
            self.assertEqual(cmds, [])
            self.assertIn("unreleased 'next'", buf_next.getvalue())

            # Standalone --prod --no-migrate requires confirmation; decline skips, confirm deploys.
            counts_file.write_text('{"schemaorgversion": "30.0"}\n', encoding="utf-8")
            console_no, buf_no = _make_console()
            with mock.patch("sys.stdin", io.StringIO("n\n")):
                rc_no = run_cli(
                    parse_args(["--prod", "--no-migrate"]),
                    repo_root=repo,
                    console=console_no,
                    run_cmd=ok_runner,
                )
            self.assertEqual(rc_no, 0)
            self.assertEqual(cmds, [])
            self.assertIn("Warning:", buf_no.getvalue())
            self.assertIn("Skipped deploy to schemaorgae.", buf_no.getvalue())

            console_yes, buf_yes = _make_console()
            with mock.patch("sys.stdin", io.StringIO("y\n")):
                rc_yes = run_cli(
                    parse_args(["--prod", "--no-migrate"]),
                    repo_root=repo,
                    console=console_yes,
                    run_cmd=ok_runner,
                )
            self.assertEqual(rc_yes, 0, buf_yes.getvalue())
            self.assertEqual(len(cmds), 2)

            # Interactive run_cli skip returns 0 cleanly without invoking gcloud.
            cmds.clear()
            console_skip, buf_skip = _make_console()
            with mock.patch("sys.stdin", io.StringIO("2\n")):
                rc_skip = run_cli(
                    parse_args([]),
                    repo_root=repo,
                    console=console_skip,
                    run_cmd=ok_runner,
                )
            self.assertEqual(rc_skip, 0)
            self.assertEqual(cmds, [])
            self.assertIn("Skipped GCloud upload.", buf_skip.getvalue())

    def test_deploy_real_subprocess_with_fake_gcloud_on_path(self) -> None:
        site_dir, releases_src = self._make_site()
        (site_dir / "gcloud/other.yaml").write_text(
            "service: default\n", encoding="utf-8"
        )
        with tempfile.TemporaryDirectory() as bin_dir:
            log_file = Path(bin_dir) / "gcloud.log"
            fake_gcloud = Path(bin_dir) / "gcloud"
            fake_gcloud.write_text(
                "#!/bin/sh\n"
                "set -e\n"
                f'printf "%s|%s\\n" "$PWD" "$*" >> "{log_file}"\n'
                'if [ "$1" = "app" ] && [ "$2" = "deploy" ]; then\n'
                '  test -f other.yaml\n'
                '  test -f releases/30.2/schemaorg.owl\n'
                "fi\n",
                encoding="utf-8",
            )
            fake_gcloud.chmod(fake_gcloud.stat().st_mode | stat.S_IXUSR)

            env = dict(os.environ)
            env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
            with mock.patch.dict(os.environ, env, clear=True):
                deployed = deploy(
                    target=staging_target("my-sandbox"),
                    site_dir=site_dir,
                    releases_src_dir=releases_src,
                    version="30.2",
                    migrate=False,
                    confirm_overwrite=lambda _msg: True,
                )

            self.assertTrue(deployed)
            entries = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(entries), 2)
            self.assertIn("app versions list --hide-no-traffic", entries[0])
            self.assertTrue(entries[1].startswith(f"{site_dir}|"))
            self.assertIn(
                "app deploy --no-promote --version=30-2 other.yaml --quiet --project my-sandbox",
                entries[1],
            )
        self.assertFalse((site_dir / "other.yaml").exists())
        self.assertFalse((site_dir / "releases").exists())

    def test_is_official_repo_url(self) -> None:
        for url in (
            "https://github.com/schemaorg/schemaorg",
            "https://github.com/schemaorg/schemaorg/",
            "https://github.com/schemaorg/schemaorg.git",
            "https://github.com:443/schemaorg/schemaorg.git",
            "https://user@github.com/schemaorg/schemaorg.git",
            "https://x-access-token:tok@github.com/schemaorg/schemaorg.git",
            "  HTTPS://GITHUB.COM/SchemaOrg/SchemaOrg.git\n",
            "git@github.com:schemaorg/schemaorg.git",
            "git@github.com:/schemaorg/schemaorg.git",
            "ssh://git@github.com/SchemaOrg/SchemaOrg.git",
            "ssh://git@github.com:22/schemaorg/schemaorg.git",
            "ssh://git@ssh.github.com:443/schemaorg/schemaorg.git",
        ):
            self.assertTrue(is_official_repo_url(url), url)
        for bad_url in (
            None,
            "",
            "   ",
            "https://github.com/fleury/schemaorg.git",
            "https://github.com/schemaorg/schemaorg-fork.git",
            "https://evil-github.com/schemaorg/schemaorg.git",
            "https://evil.com/github.com/schemaorg/schemaorg.git",
            "https://evil.com/repo?u=https://github.com/schemaorg/schemaorg.git",
            "evil.com:github.com/schemaorg/schemaorg.git",
            "file:///tmp/github.com/schemaorg/schemaorg.git",
            "/home/user/go/src/github.com/schemaorg/schemaorg",
            "github.com/schemaorg/schemaorg",
            "git@github.com/schemaorg/schemaorg.git",
            "git@github.com:22/schemaorg/schemaorg.git",
            "https://github.com:schemaorg/schemaorg.git",
            "https://github.com:8443/schemaorg/schemaorg.git",
            "https://@github.com/schemaorg/schemaorg.git",
            "ssh://git@ssh.github.com/schemaorg/schemaorg.git",
            "http://github.com/schemaorg/schemaorg.git",
            "git://github.com/schemaorg/schemaorg.git",
            "https://evil.com/\nhttps://github.com/schemaorg/schemaorg.git",
        ):
            self.assertFalse(is_official_repo_url(bad_url), repr(bad_url))


if __name__ == "__main__":
    unittest.main()
