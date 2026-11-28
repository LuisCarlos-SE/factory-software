import json
import unittest
from unittest.mock import Mock, patch

from reconcile_github import github_query, reconcile


REPO = "owner/example"
BRANCH = "factory/issue-17"
BASE = "a" * 40
HEAD = "b" * 40


def pull(**changes):
    return {"number": 23, "url": f"https://github.com/{REPO}/pull/23", "isDraft": True,
            "headRefName": BRANCH, "baseRefName": "main", "headRefOid": HEAD,
            "headRepository": {"nameWithOwner": REPO}, **changes}


def page(*prs, branch_sha=HEAD, base_sha=BASE, issue_state="OPEN", cursor=None):
    return {"nameWithOwner": REPO, "issue": {"state": issue_state},
            "defaultBranchRef": {"name": "main", "target": {"oid": base_sha}},
            "ref": {"target": {"oid": branch_sha}} if branch_sha is not None else None,
            "pullRequests": {"nodes": list(prs), "pageInfo": {"hasNextPage": cursor is not None,
                                                           "endCursor": cursor}}}


class ReconcileGitHubTests(unittest.TestCase):
    def test_reports_exact_draft(self):
        result = reconcile(REPO, 17, query=Mock(return_value=page(pull())))
        self.assertEqual(result["state"], "pr_aberta")
        self.assertTrue(result["pr"]["isDraft"])
        self.assertEqual(result["pr"]["headRefOid"], HEAD)
        self.assertEqual(result["base_sha"], BASE)

    def test_distinguishes_missing_branch_and_push_without_pr(self):
        for branch_sha in (None, HEAD):
            with self.subTest(branch_sha=branch_sha):
                result = reconcile(REPO, 17, query=Mock(return_value=page(branch_sha=branch_sha)))
                self.assertEqual(result["state"], "sem_pr_aberta")
                self.assertEqual(result["branch_sha"], branch_sha)
                self.assertIsNone(result["pr"])

    def test_stops_when_issue_is_closed(self):
        result = reconcile(REPO, 17, query=Mock(return_value=page(pull(), issue_state="CLOSED")))
        self.assertEqual(result["state"], "issue_fechada")

    def test_paginates_and_ignores_fork_with_same_branch_name(self):
        fork = pull(headRepository={"nameWithOwner": "other/example"})
        cursors = []
        pages = [page(fork, cursor="next"), page(pull())]

        def query(variables):
            cursors.append(variables["cursor"])
            self.assertEqual(variables["ref"], f"refs/heads/{BRANCH}")
            return pages.pop(0)

        result = reconcile(REPO, 17, query=query)
        self.assertEqual(result["pr"]["url"], f"https://github.com/{REPO}/pull/23")
        self.assertEqual(cursors, [None, "next"])

    def test_rejects_mismatched_or_missing_pr_ref(self):
        for response in (page(pull(baseRefName="release")), page(pull(headRefOid=BASE)),
                         page(pull(headRefName=BRANCH + "0")), page(pull(), branch_sha=None)):
            with self.subTest(response=response):
                with self.assertRaisesRegex(ValueError, "base ou head divergente"):
                    reconcile(REPO, 17, query=Mock(return_value=response))

    def test_rejects_multiple_candidates_across_pages(self):
        second = pull(number=24, url=f"https://github.com/{REPO}/pull/24")
        query = Mock(side_effect=[page(pull(), cursor="next"), page(second)])
        with self.assertRaisesRegex(ValueError, "Mais de uma PR"):
            reconcile(REPO, 17, query=query)

    def test_rejects_pagination_cycle_and_base_change(self):
        for response, message in ((page(cursor="next"), "Paginação"), (page(base_sha=HEAD), "mudou")):
            with self.subTest(message=message):
                query = Mock(side_effect=[page(cursor="next"), response])
                with self.assertRaisesRegex(ValueError, message):
                    reconcile(REPO, 17, query=query)

    def test_requires_issue_and_repository_identity(self):
        for response, message in (({**page(), "issue": None}, "não é uma issue"),
                                  (None, "não confirmou o repositório"),
                                  ({**page(), "nameWithOwner": "other/example"}, "não confirmou o repositório")):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    reconcile(REPO, 17, query=Mock(return_value=response))

    @patch("reconcile_github.subprocess.run")
    def test_rejects_partial_graphql_response(self, run):
        run.return_value.stdout = json.dumps({"data": {"repository": page()}, "errors": [{"message": "denied"}]})
        with self.assertRaisesRegex(ValueError, "retornou erros"):
            github_query({"issue": 17})
        args, options = run.call_args
        self.assertIn("graphql", args[0])
        self.assertEqual(json.loads(options["input"])["variables"], {"issue": 17})


if __name__ == "__main__":
    unittest.main()
