import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import check_demo
import intake


class IntakeStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.jobs = Path(directory.name)
        self.job_path = self.jobs / "42.json"
        self.plan_path = self.jobs / "42-fase0.md"
        self.ticket = {"title": "Corrigir a página", "body": "Exibir um título"}
        self.issue = {"number": 42, **self.ticket}
        self.ready = {"status": "ready", "detail": "O título aparece na página"}
        self.blocked = {"status": "needs-human", "detail": "Qual título deve aparecer?"}
        self.patch_intake("JOBS", self.jobs)
        self.list_issues = self.patch_intake("list_issues", return_value=[self.issue])
        self.classify = self.patch_intake("classify", return_value=self.ready)
        self.plan = self.patch_intake("plan", return_value="Verificar título no HTML")

    def patch_intake(self, name, *args, **kwargs):
        patcher = patch.object(intake, name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def job(self):
        return json.loads(self.job_path.read_text(encoding="utf-8"))

    def refresh(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            intake.update(intake.REPO, self.jobs)
        return output.getvalue()

    def test_writes_checkpoints_before_model_calls_and_regenerates_plan(self):
        def classify(ticket):
            self.assertEqual(self.job(), {"ticket": ticket, "state": "intake"})
            return self.ready

        def plan(ticket, criterion):
            self.assertEqual(self.job(), {"ticket": ticket, "state": "planning", "result": self.ready})
            return "Verificar título no HTML"

        self.classify.side_effect = classify
        self.plan.side_effect = plan
        self.assertIn("Issues prontas nesta execução: 42", self.refresh())
        self.assertEqual(self.job()["state"], "planned")
        self.plan_path.unlink()
        self.refresh()
        self.assertIn("Verificar título no HTML", self.plan_path.read_text(encoding="utf-8"))
        self.classify.assert_called_once_with(self.ticket)
        self.plan.assert_called_once_with(self.ticket, self.ready["detail"])

    def test_resumes_planning_after_failure_without_reclassifying(self):
        self.plan.side_effect = ValueError("planejamento interrompido")
        with self.assertRaisesRegex(ValueError, "planejamento interrompido"):
            self.refresh()
        self.assertEqual(self.job()["state"], "planning")
        self.assertEqual(self.job()["result"], self.ready)
        self.assertFalse(self.plan_path.exists())
        self.plan.side_effect = None
        self.assertIn("Issues prontas nesta execução: 42", self.refresh())
        self.assertEqual(self.job()["state"], "planned")
        self.classify.assert_called_once_with(self.ticket)
        self.assertEqual(self.plan.call_count, 2)

    def test_ambiguous_issue_waits_until_ticket_changes(self):
        self.classify.return_value = self.blocked
        for _ in range(2):
            self.assertIn("Issues prontas nesta execução: nenhuma", self.refresh())
            self.assertEqual(self.job()["state"], "blocked")
        self.classify.assert_called_once_with(self.ticket)
        self.plan.assert_not_called()

        self.issue["body"] = "Exibir título Olá, fábrica!"
        self.classify.return_value = self.ready
        self.assertIn("Issues prontas nesta execução: 42", self.refresh())
        self.assertEqual(self.job()["ticket"]["body"], self.issue["body"])
        self.assertEqual(self.job()["state"], "planned")
        self.assertEqual(self.classify.call_count, 2)
        self.plan.assert_called_once()

    def test_migrates_legacy_planned_job_and_keeps_acceptance_visible(self):
        self.job_path.write_text(json.dumps({"ticket": self.ticket, "result": self.ready,
                                             "plan": "Plano da versão anterior"}), encoding="utf-8")
        (self.jobs / "42-aceite.json").write_text(json.dumps({"ticket": self.ticket,
                                                             "message": "Aceite passou"}), encoding="utf-8")
        self.refresh()
        self.assertEqual(self.job()["state"], "planned")
        self.assertEqual(self.job()["ticket"], self.ticket)
        self.assertIn("Plano da versão anterior", self.plan_path.read_text(encoding="utf-8"))
        self.assertIn("Aceite passou", (self.jobs / "index.html").read_text(encoding="utf-8"))
        self.classify.assert_not_called()
        self.plan.assert_not_called()

    def test_resumes_legacy_job_with_classification_only(self):
        self.job_path.write_text(json.dumps({"ticket": self.ticket, "result": self.ready}), encoding="utf-8")
        self.refresh()
        self.assertEqual(self.job()["state"], "planned")
        self.classify.assert_not_called()
        self.plan.assert_called_once_with(self.ticket, self.ready["detail"])

    def test_cannot_skip_planning(self):
        job = {"ticket": self.ticket, "state": "intake"}
        with self.assertRaisesRegex(ValueError, "Transição inválida"):
            intake.transition(self.job_path, job, "planned", result=self.ready, plan="Plano válido")
        self.assertFalse(self.job_path.exists())

    def test_rejects_checkpoint_without_required_plan(self):
        invalid = json.dumps({"ticket": self.ticket, "result": self.ready, "state": "planned"})
        self.job_path.write_text(invalid, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "issue #42.*Estado do job"):
            self.refresh()
        self.assertEqual(self.job_path.read_text(encoding="utf-8"), invalid)
        self.assertFalse(self.plan_path.exists())
        self.classify.assert_not_called()
        self.plan.assert_not_called()

    def run_cli(self, *args):
        with patch("sys.argv", ["intake.py", *args]), contextlib.redirect_stdout(io.StringIO()) as output:
            intake.main()
        return output.getvalue()

    def test_cli_separates_equal_issue_numbers_and_panels(self):
        self.run_cli()
        original = self.job_path.read_bytes()
        demo_evidence = {"ticket": self.ticket, "message": "Aceite da demonstração"}
        (self.jobs / "42-aceite.json").write_text(json.dumps(demo_evidence), encoding="utf-8")
        self.plan.return_value = "Plano para o outro repositório"
        repo = "Other-Team/Project.Name"
        external = self.jobs / "repos" / "other-team" / "project.name"
        output = self.run_cli("--repo", repo)
        self.list_issues.assert_called_with(repo)
        self.assertIn((external / "index.html").as_uri(), output)
        self.assertIn("Plano para o outro repositório", (external / "42-fase0.md").read_text(encoding="utf-8"))
        self.assertTrue((external / ".lock").is_file())
        self.assertTrue((self.jobs / ".lock").is_file())
        for name in ("index.html", "esteira.html"):
            dashboard = (external / name).read_text(encoding="utf-8")
            self.assertIn(f"https://github.com/{repo}/issues/42", dashboard)
            self.assertNotIn(demo_evidence["message"], dashboard)
        self.assertEqual(self.job_path.read_bytes(), original)
        self.run_cli("--repo", repo.lower())
        self.assertEqual(self.plan.call_count, 2)
        self.run_cli("--repo", intake.REPO.lower())
        self.assertEqual(self.job_path.read_bytes(), original)
        self.assertIn(demo_evidence["message"], (self.jobs / "index.html").read_text(encoding="utf-8"))

    def test_target_rejects_invalid_paths_before_using_github(self):
        for repo in (".git/issue", "owner/.", "owner/..", "a/b/c", "https://github.com/owner/repo"):
            with self.subTest(repo=repo), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    self.run_cli("--repo", repo)
                self.assertEqual(error.exception.code, 2)
        self.list_issues.assert_not_called()
        self.assertEqual(list(self.jobs.iterdir()), [])

    def test_demo_acceptance_rejects_same_number_from_other_target(self):
        with patch("sys.argv", ["check_demo.py", "26", "--repo", "other/project"]), \
                patch.dict(check_demo.ACCEPTANCE_CHECKS, {26: self.plan}):
            with self.assertRaisesRegex(SystemExit, "testes da demonstração"):
                check_demo.main()
        self.plan.assert_not_called()


class GitHubIssuesTests(unittest.TestCase):
    @patch("intake.run_text")
    def test_reads_paginated_json_lines_and_pins_hostname(self, run):
        issues = [{"number": 1, "title": "Título", "body": "Quebra\u0085"}, {"number": 2}]
        run.return_value = "\n".join(json.dumps(issue, ensure_ascii=False) for issue in issues) + "\n"
        self.assertEqual(intake.list_issues("owner/repo"), issues)
        run.assert_called_once_with(["gh", "api", "--hostname", "github.com", "--paginate", "--jq", ".[]",
                                     "repos/owner/repo/issues?state=open&labels=factory&per_page=100"])
