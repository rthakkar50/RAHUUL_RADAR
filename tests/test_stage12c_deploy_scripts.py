import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class TestStage12CDeployScripts(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = self.tmpdir.name
        self.remote_dir = os.path.join(self.root, "remote.git")
        self.author_dir = os.path.join(self.root, "author")
        self.work_dir = os.path.join(self.root, "prod_sim")
        self.mock_bin = os.path.join(self.root, "mock_bin")
        self.systemctl_log = os.path.join(self.root, "systemctl.log")
        self.curl_mode_file = os.path.join(self.root, "curl_mode.txt")
        os.makedirs(self.mock_bin, exist_ok=True)

        with open(self.curl_mode_file, "w") as f:
            f.write("healthy")

        # Create bare remote on branch dev
        subprocess.run(["git", "init", "--bare", self.remote_dir], check=True, capture_output=True)
        subprocess.run(["git", "clone", self.remote_dir, self.author_dir], check=True, capture_output=True)
        self._git(self.author_dir, "checkout", "-b", "dev")
        self._git(self.author_dir, "config", "user.email", "qa@example.com")
        self._git(self.author_dir, "config", "user.name", "QA")

        os.makedirs(os.path.join(self.author_dir, "scripts"), exist_ok=True)
        os.makedirs(os.path.join(self.author_dir, "api"), exist_ok=True)
        os.makedirs(os.path.join(self.author_dir, "mobile"), exist_ok=True)
        for s in ("deploy_approved.sh", "auto_update_cron.sh", "deploy.sh", "rollback.sh"):
            shutil.copy2(os.path.join(SCRIPTS_DIR, s), os.path.join(self.author_dir, "scripts", s))
        with open(os.path.join(self.author_dir, "api", "main.py"), "w") as f:
            f.write("x = 1\n")
        with open(os.path.join(self.author_dir, "mobile", "app.dart"), "w") as f:
            f.write("// mobile\n")
        with open(os.path.join(self.author_dir, "requirements_server.txt"), "w") as f:
            f.write("fastapi==0.141.1\n")

        self._git(self.author_dir, "add", ".")
        self._git(self.author_dir, "commit", "-m", "init")
        self._git(self.author_dir, "push", "-u", "origin", "dev")
        self._git(self.remote_dir, "symbolic-ref", "HEAD", "refs/heads/dev")

        subprocess.run(["git", "clone", "-b", "dev", self.remote_dir, self.work_dir], check=True, capture_output=True)
        self._git(self.work_dir, "config", "user.email", "qa@example.com")
        self._git(self.work_dir, "config", "user.name", "QA")

        # Symlink python venv inside simulated work_dir
        os.makedirs(os.path.join(self.work_dir, "venv", "bin"), exist_ok=True)
        os.symlink(sys.executable, os.path.join(self.work_dir, "venv", "bin", "python"))

        # Seed temporary SQLite databases
        data_dir = os.path.join(self.work_dir, "data")
        os.makedirs(data_dir, exist_ok=True)
        self.db_hashes = {}
        for db_name in ("radar.db", "paper_trading.db", "risk_state.db"):
            db_path = os.path.join(data_dir, db_name)
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
            conn.execute("INSERT INTO t (v) VALUES (?)", (db_name,))
            conn.commit()
            conn.close()
            self.db_hashes[db_name] = _sha256(db_path)

        # Unrelated untracked file
        self.unrelated_file = os.path.join(self.work_dir, "unrelated_notes.txt")
        with open(self.unrelated_file, "w") as f:
            f.write("keep-me-intact\n")

        # Fake systemctl, curl, journalctl
        fake_systemctl = os.path.join(self.mock_bin, "fake_systemctl")
        with open(fake_systemctl, "w") as f:
            f.write(
                f"#!/usr/bin/env bash\n"
                f"echo \"$*\" >> \"{self.systemctl_log}\"\n"
                f"exit 0\n"
            )
        os.chmod(fake_systemctl, 0o755)
        self.fake_systemctl = fake_systemctl

        fake_curl = os.path.join(self.mock_bin, "curl")
        with open(fake_curl, "w") as f:
            f.write(
                f"#!/usr/bin/env bash\n"
                f"MODE=$(cat \"{self.curl_mode_file}\")\n"
                f"if [ \"$MODE\" = \"healthy\" ]; then\n"
                f"  echo '{{\"status\":\"online\"}}'\n"
                f"  exit 0\n"
                f"fi\n"
                f"echo '{{\"status\":\"error\"}}'\n"
                f"exit 1\n"
            )
        os.chmod(fake_curl, 0o755)

        fake_journal = os.path.join(self.mock_bin, "journalctl")
        with open(fake_journal, "w") as f:
            f.write("#!/usr/bin/env bash\necho 'mock journalctl ok'\n")
        os.chmod(fake_journal, 0o755)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _git(self, cwd: str, *args: str) -> str:
        res = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
        return res.stdout.strip()

    def _push_commit(self, rel_path: str, content: str, msg: str) -> str:
        full = os.path.join(self.author_dir, rel_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(content)
        self._git(self.author_dir, "add", rel_path)
        self._git(self.author_dir, "commit", "-m", msg)
        self._git(self.author_dir, "push", "origin", "dev")
        return self._git(self.author_dir, "rev-parse", "HEAD")

    def _run_deploy(self, *args: str, extra_env=None):
        env = os.environ.copy()
        env.update({
            "PATH": f"{self.mock_bin}:{env['PATH']}",
            "WORK_DIR": self.work_dir,
            "DEPLOY_LOCK_FILE": os.path.join(self.root, "deploy.lock"),
            "BACKUP_BASE": os.path.join(self.work_dir, "backups"),
            "SYSTEMCTL_CMD": self.fake_systemctl,
            "HEALTH_POLL_ATTEMPTS": "1",
            "HEALTH_POLL_INTERVAL": "0",
        })
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", os.path.join(self.work_dir, "scripts", "deploy_approved.sh"), *args],
            cwd=self.work_dir,
            env=env,
            capture_output=True,
            text=True,
        )

    def _assert_dbs_and_unrelated_unchanged(self):
        for db_name, expected in self.db_hashes.items():
            self.assertEqual(_sha256(os.path.join(self.work_dir, "data", db_name)), expected)
        with open(self.unrelated_file) as f:
            self.assertEqual(f.read(), "keep-me-intact\n")

    def test_01_02_03_sha_validation_blocks_missing_invalid_and_mismatched_sha(self):
        r_none = self._run_deploy()
        self.assertNotEqual(r_none.returncode, 0)
        r_bad = self._run_deploy("not-a-sha")
        self.assertNotEqual(r_bad.returncode, 0)
        r_mismatch = self._run_deploy("0" * 40)
        self.assertNotEqual(r_mismatch.returncode, 0)
        self._assert_dbs_and_unrelated_unchanged()

    def test_04_remote_divergence_blocked(self):
        # Create local-only commit in work_dir and separate commit in remote
        with open(os.path.join(self.work_dir, "mobile", "local_only.dart"), "w") as f:
            f.write("// local\n")
        self._git(self.work_dir, "add", "mobile/local_only.dart")
        self._git(self.work_dir, "commit", "-m", "local diverge")
        sha = self._push_commit("mobile/app.dart", "// remote change\n", "remote change")

        r = self._run_deploy(sha)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not a fast-forward descendant", r.stdout + r.stderr)
        self._assert_dbs_and_unrelated_unchanged()

    def test_05_conflicting_local_changes_blocked(self):
        sha = self._push_commit("mobile/app.dart", "// incoming\n", "incoming mobile")
        with open(os.path.join(self.work_dir, "mobile", "app.dart"), "w") as f:
            f.write("// dirty local edit\n")

        r = self._run_deploy(sha)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("conflicts with local", r.stdout + r.stderr)
        self._assert_dbs_and_unrelated_unchanged()

    def test_06_backup_integrity_failure_blocks_before_merge(self):
        sha = self._push_commit("mobile/app.dart", "// v2\n", "mobile v2")
        before_head = self._git(self.work_dir, "rev-parse", "HEAD")
        # Corrupt radar.db before deploy
        with open(os.path.join(self.work_dir, "data", "radar.db"), "wb") as f:
            f.write(b"corrupt-sqlite-bytes")

        r = self._run_deploy(sha)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("SQLite backup failed", r.stdout + r.stderr)
        self.assertEqual(self._git(self.work_dir, "rev-parse", "HEAD"), before_head)

    def test_07_mobile_only_commit_creates_backup_and_skips_restart(self):
        sha = self._push_commit("mobile/app.dart", "// v2\n", "mobile v2")
        r = self._run_deploy(sha)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self._git(self.work_dir, "rev-parse", "HEAD"), sha)
        self.assertFalse(os.path.exists(self.systemctl_log))
        self.assertIn("Skipping rahuul_radar.service restart", r.stdout)
        self._assert_dbs_and_unrelated_unchanged()

    def test_08_backend_commit_restarts_mock_service_and_checks_health(self):
        sha = self._push_commit("api/main.py", "x = 2\n", "backend v2")
        r = self._run_deploy(sha)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self._git(self.work_dir, "rev-parse", "HEAD"), sha)
        with open(self.systemctl_log) as f:
            log = f.read()
        self.assertIn("restart rahuul_radar.service", log)
        self.assertIn("is-active --quiet rahuul_radar.service", log)
        self.assertNotIn("nginx", log.lower())
        self._assert_dbs_and_unrelated_unchanged()

    def test_09_requirements_change_blocked_without_approval(self):
        sha = self._push_commit("requirements_server.txt", "fastapi==0.142.0\n", "deps bump")
        before_head = self._git(self.work_dir, "rev-parse", "HEAD")
        r = self._run_deploy(sha)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--allow-deps", r.stdout + r.stderr)
        self.assertEqual(self._git(self.work_dir, "rev-parse", "HEAD"), before_head)
        self._assert_dbs_and_unrelated_unchanged()

    def test_10_health_failure_sets_intervention_flag_and_preserves_dbs(self):
        sha = self._push_commit("api/main.py", "x = 3\n", "backend v3")
        with open(self.curl_mode_file, "w") as f:
            f.write("unhealthy")

        r = self._run_deploy(sha)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Local health check failed", r.stdout + r.stderr)
        intervention = os.path.join(self.work_dir, "logs", "deploy_intervention_required")
        self.assertTrue(os.path.exists(intervention))
        self._assert_dbs_and_unrelated_unchanged()

    def test_11_legacy_scripts_fail_closed_without_fetch_merge_docker_or_restart(self):
        env = os.environ.copy()
        env["WORK_DIR"] = self.work_dir
        for script in ("auto_update_cron.sh", "deploy.sh", "rollback.sh"):
            r = subprocess.run(
                ["bash", os.path.join(self.work_dir, "scripts", script)],
                cwd=self.work_dir,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0, f"{script} must fail closed")
        self.assertFalse(os.path.exists(self.systemctl_log))
        self._assert_dbs_and_unrelated_unchanged()

    def test_14_concurrent_deployment_prevented(self):
        import fcntl

        sha = self._push_commit("mobile/app.dart", "// v3\n", "mobile v3")
        lock_path = os.path.join(self.root, "deploy.lock")
        if shutil.which("flock"):
            with open(lock_path, "w") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                r = self._run_deploy(sha)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("already in progress", r.stdout + r.stderr)
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        else:
            lock_dir = f"{lock_path}.lockdir"
            os.makedirs(lock_dir)
            try:
                r = self._run_deploy(sha)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("already in progress", r.stdout + r.stderr)
            finally:
                os.rmdir(lock_dir)
        self._assert_dbs_and_unrelated_unchanged()


if __name__ == "__main__":
    unittest.main()
