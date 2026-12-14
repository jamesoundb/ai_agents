#!/usr/bin/env python3
"""Unit tests for skills/terraform-gcp-import/scripts/tfimport.py (stdlib only, offline)."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixture"
sys.path.insert(0, str(SCRIPTS_DIR))

import tfimport  # noqa: E402


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = tfimport.main(list(argv))
        except SystemExit as exc:
            rc = int(exc.code) if exc.code is not None else 0
    return rc, out.getvalue(), err.getvalue()


class TestTfImport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self._tmp.name) / "cache"
        rc, out, err = run_cli("--cache", str(self.cache), "build", "--from", str(FIXTURE_DIR), "--json")
        self.assertEqual(rc, 0, msg=err)
        self.build_meta = json.loads(out)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_build_counts_and_multi_resource_iam(self) -> None:
        # compute_address (1) + storage_bucket_iam_{member,binding,policy} (3)
        # + compute_instance_group_manager (1) + sql_ssl_cert (1) = 6 resources, 5 importable
        self.assertEqual(self.build_meta["resource_count"], "6")
        self.assertEqual(self.build_meta["importable_count"], "5")
        self.assertEqual(self.build_meta["datasource_count"], "1")

    def test_status(self) -> None:
        rc, out, err = run_cli("--cache", str(self.cache), "status", "--json")
        self.assertEqual(rc, 0, msg=err)
        data = json.loads(out)
        self.assertTrue(data["indexed"])
        self.assertEqual(data["resource_count"], "6")

    def test_search_resources_and_data_sources(self) -> None:
        rc, out, _ = run_cli("--cache", str(self.cache), "search", "compute address", "--kind", "all", "--json")
        self.assertEqual(rc, 0)
        names = [r["name"] for r in json.loads(out)]
        self.assertIn("google_compute_address", names)
        self.assertIn("data.google_compute_address", names)

    def test_show_canonical_and_short_name(self) -> None:
        rc, out, err = run_cli("--cache", str(self.cache), "show", "compute_address", "--json")
        self.assertEqual(rc, 0, msg=err)
        data = json.loads(out)
        self.assertEqual(data["name"], "google_compute_address")
        self.assertTrue(data["importable"])
        self.assertEqual(
            data["formats"][0],
            "projects/{{project}}/regions/{{region}}/addresses/{{name}}",
        )
        self.assertEqual(data["placeholders"], ["project", "region", "name"])
        self.assertEqual(len(data["import_blocks"]), 1)
        self.assertEqual(len(data["identity_blocks"]), 1)

    def test_show_iam_multi_resource_split(self) -> None:
        for suffix, expected_prefix in (
            ("member", "b/{{bucket}} roles/storage.objectViewer user:jane@example.com"),
            ("binding", "b/{{bucket}} roles/storage.objectViewer"),
            ("policy", "b/{{bucket}}"),
        ):
            rc, out, err = run_cli(
                "--cache", str(self.cache), "show", f"google_storage_bucket_iam_{suffix}", "--json"
            )
            self.assertEqual(rc, 0, msg=err)
            data = json.loads(out)
            self.assertTrue(data["importable"])
            self.assertEqual(data["formats"][0], expected_prefix)

    def test_unclosed_fence_regression(self) -> None:
        rc, out, err = run_cli(
            "--cache", str(self.cache), "show", "google_compute_instance_group_manager", "--json"
        )
        self.assertEqual(rc, 0, msg=err)
        data = json.loads(out)
        self.assertTrue(data["importable"])
        self.assertEqual(
            data["formats"][0],
            "projects/{{project}}/zones/{{zone}}/instanceGroupManagers/{{name}}",
        )

    def test_non_importable_resource(self) -> None:
        rc, out, _ = run_cli("--cache", str(self.cache), "show", "google_sql_ssl_cert", "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertFalse(data["importable"])

        rc2, _, err2 = run_cli(
            "--cache", str(self.cache), "render", "google_sql_ssl_cert", "--to", "google_sql_ssl_cert.main"
        )
        self.assertEqual(rc2, 2)
        self.assertIn("not importable", err2)

    def test_render_id_block_and_out_file(self) -> None:
        out_tf = Path(self._tmp.name) / "imports.tf"
        rc, out, err = run_cli(
            "--cache", str(self.cache),
            "render", "google_compute_address",
            "--to", "module.net.google_compute_address.default",
            "--var", "project=prod-123",
            "--var", "region=us-central1",
            "--var", "name=web-ip",
            "--out", str(out_tf),
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("wrote import block", out)
        content = out_tf.read_text(encoding="utf-8")
        self.assertIn('to = module.net.google_compute_address.default', content)
        self.assertIn('id = "projects/prod-123/regions/us-central1/addresses/web-ip"', content)

    def test_render_identity_block(self) -> None:
        rc, out, err = run_cli(
            "--cache", str(self.cache),
            "render", "google_compute_address",
            "--to", "google_compute_address.default",
            "--identity",
            "--var", "name=web-ip",
            "--var", "region=us-central1",
            "--var", "project=prod-123",
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("identity = {", out)
        self.assertIn('name    = "web-ip"', out)
        self.assertIn("to = google_compute_address.default", out)

    def test_render_rejects_missing_vars_and_bad_to(self) -> None:
        rc, _, err = run_cli(
            "--cache", str(self.cache),
            "render", "google_compute_address",
            "--to", "google_compute_address.default",
            "--var", "project=prod-123",
        )
        self.assertEqual(rc, 2)
        self.assertIn("region", err)
        self.assertIn("name", err)

        rc2, _, err2 = run_cli(
            "--cache", str(self.cache),
            "render", "google_compute_address",
            "--to", "google_storage_bucket.wrong",
            "--var", "project=p", "--var", "region=r", "--var", "name=n",
        )
        self.assertEqual(rc2, 2)
        self.assertIn("does not target resource type", err2)

    def test_provider_and_cache_flags_after_subcommand(self) -> None:
        beta_cache = Path(self._tmp.name) / "beta_cache"
        rc, out, err = run_cli(
            "build", "--from", str(FIXTURE_DIR), "--provider", "google-beta", "--cache", str(beta_cache), "--json"
        )
        self.assertEqual(rc, 0, msg=err)
        meta = json.loads(out)
        self.assertEqual(meta["provider"], "google-beta")
        self.assertTrue((beta_cache / "google-beta" / "docs.db").is_file())

        rc2, out2, err2 = run_cli(
            "show", "google_compute_address", "--provider", "google-beta", "--cache", str(beta_cache), "--json"
        )
        self.assertEqual(rc2, 0, msg=err2)
        self.assertIn("google-beta", json.loads(out2)["doc_url"])

    def test_default_cache_dir(self) -> None:
        orig = os.environ.pop("TFIMPORT_DIR", None)
        try:
            self.assertEqual(tfimport.default_cache_dir(), Path.home() / ".cache" / "terraform-gcp-import")
            os.environ["TFIMPORT_DIR"] = str(self.cache)
            self.assertEqual(tfimport.default_cache_dir(), self.cache)
        finally:
            if orig is None:
                os.environ.pop("TFIMPORT_DIR", None)
            else:
                os.environ["TFIMPORT_DIR"] = orig

    def test_sparse_sync_docs_local_git_repo(self) -> None:
        # Build a local git repo containing website/docs/{r,d} plus an unrelated Go file;
        # verify sparse checkout fetches only website/docs/{r,d} and indexes them.
        origin_repo = Path(self._tmp.name) / "origin_repo"
        shutil.copytree(FIXTURE_DIR / "website", origin_repo / "website")
        (origin_repo / "google").mkdir()
        (origin_repo / "google" / "ignored.go").write_text("package google\n", encoding="utf-8")
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init", "-b", "main", str(origin_repo)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "-C", str(origin_repo), "add", "."], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "-C", str(origin_repo), "commit", "-m", "init"], check=True, env=git_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        sparse_cache = Path(self._tmp.name) / "sparse_cache"
        rc, out, err = run_cli(
            "build", "--repo", origin_repo.as_uri(), "--ref", "main", "--cache", str(sparse_cache), "--json"
        )
        self.assertEqual(rc, 0, msg=err)
        meta = json.loads(out)
        self.assertEqual(meta["resource_count"], "6")
        self.assertEqual(meta["datasource_count"], "1")
        self.assertNotEqual(meta["commit_sha"], "local")
        checked_out = sparse_cache / "google" / "repo"
        self.assertTrue((checked_out / "website" / "docs" / "r" / "compute_address.html.markdown").is_file())
        self.assertFalse((checked_out / "google" / "ignored.go").exists())

    def test_extract_notes_strips_callout_prefixes(self) -> None:
        section = (
            "-> **Note:** Only works with project ID.\n"
            "~> **Warning:** Importing may force replacement.\n"
            "**Note:** Plain note line.\n"
            "-> -flag preserves leading dash.\n"
        )
        got = tfimport._extract_notes(section)
        self.assertEqual(
            got,
            "**Note:** Only works with project ID. | "
            "**Warning:** Importing may force replacement. | "
            "**Note:** Plain note line. | "
            "-flag preserves leading dash.",
        )


if __name__ == "__main__":
    unittest.main()
