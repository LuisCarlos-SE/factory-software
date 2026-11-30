import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory


SCRIPT = Path(__file__).with_name("build_claim.py")


class BuildClaimTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "checkout principal"
        self.linked = self.root / "checkout da issue"
        self.git("init", "--quiet", str(self.repo))
        self.git("-C", str(self.repo), "-c", "user.name=Factory", "-c", "user.email=factory@example.test",
                 "-c", "commit.gpgsign=false", "commit", "--allow-empty", "--quiet", "-m", "Fixture")
        self.git("-C", str(self.repo), "worktree", "add", "--quiet", "--detach", str(self.linked), "HEAD")

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True, text=True)

    def command(self, *args, repo=None):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), "--repo", str(repo or self.repo), *args],
                              capture_output=True, text=True, timeout=15)

    def read_result(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_competing_run_and_build_share_a_claim_between_worktrees(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            run = pool.submit(self.command, "acquire", "run")
            build = pool.submit(self.command, "acquire", "build", "12", repo=self.linked)
            first, second = run.result(), build.result()
        winner, rejected = sorted((first, second), key=lambda result: result.returncode)
        claim = self.read_result(winner)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("Execução já reservada", rejected.stderr)
        status = self.read_result(self.command("status", repo=self.linked))
        self.assertTrue(status["active"])
        self.assertEqual(status["execution"]["mode"], claim["mode"])
        self.assertNotIn("token", status["execution"])
        self.assertEqual(Path(status["path"]).parent, self.repo / ".git")
        self.assertTrue(self.read_result(self.command("check", claim["token"], repo=self.linked))["active"])

    def test_release_requires_the_current_token_and_allows_a_new_run(self):
        first = self.read_result(self.command("acquire", "build", "012"))
        self.assertEqual(first["issue"], 12)
        self.assertNotEqual(self.command("check", "a" * 32).returncode, 0)
        self.assertNotEqual(self.command("release", "a" * 32).returncode, 0)
        self.assertTrue(self.read_result(self.command("release", first["token"], repo=self.linked))["released"])
        self.assertFalse(self.read_result(self.command("release", first["token"]))["released"])
        self.assertNotEqual(self.command("check", first["token"]).returncode, 0)

        second = self.read_result(self.command("acquire", "run"))
        self.assertNotEqual(second["token"], first["token"])
        self.assertNotEqual(self.command("release", first["token"]).returncode, 0)
        self.assertTrue(self.read_result(self.command("check", second["token"]))["active"])

    def test_bad_record_is_preserved_and_blocks_all_actions(self):
        path = self.repo / ".git" / "factory-build.json"
        for contents in ("{", json.dumps({"token": "a" * 32})):
            with self.subTest(contents=contents):
                path.write_text(contents, encoding="utf-8")
                for args in (("acquire", "run"), ("status",), ("release", "a" * 32)):
                    result = self.command(*args)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(str(path), result.stderr)
                self.assertEqual(path.read_text(encoding="utf-8"), contents)

    def test_invalid_issue_does_not_create_a_claim(self):
        for args in (("acquire", "run", "12"), ("acquire", "build"), ("acquire", "build", "0"),
                     ("acquire", "build", "１２"), ("acquire", "build", "../12")):
            with self.subTest(args=args):
                self.assertEqual(self.command(*args).returncode, 2)
        self.assertFalse((self.repo / ".git" / "factory-build.json").exists())

    def test_an_unrelated_clone_can_reserve_its_own_execution(self):
        other = self.root / "segundo clone"
        self.git("clone", "--quiet", str(self.repo), str(other))
        first = self.read_result(self.command("acquire", "build", "12"))
        second = self.read_result(self.command("acquire", "build", "12", repo=other))
        self.assertNotEqual(first["token"], second["token"])


if __name__ == "__main__":
    unittest.main()
