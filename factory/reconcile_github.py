import argparse
import json
import re
import subprocess
import sys


QUERY = """
query($owner: String!, $name: String!, $issue: Int!, $branch: String!, $ref: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    defaultBranchRef { name target { oid } }
    issue(number: $issue) { state }
    ref(qualifiedName: $ref) { target { oid } }
    pullRequests(first: 100, after: $cursor, states: [OPEN], headRefName: $branch) {
      nodes { number url isDraft baseRefName headRefName headRefOid headRepository { nameWithOwner } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


def github_query(variables):
    response = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "graphql", "--method", "POST", "--input", "-"],
        input=json.dumps({"query": QUERY, "variables": variables}),
        capture_output=True, text=True, check=True, timeout=30,
    )
    data = json.loads(response.stdout)
    if data.get("errors"):
        raise ValueError("O GitHub retornou erros na consulta do estado remoto.")
    return data["data"]["repository"]


def commit_sha(ref):
    revision = ref["target"]["oid"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("O GitHub não retornou um SHA completo.")
    return revision


def reconcile(repo, issue, *, query=github_query):
    owner, name = repo.split("/")
    branch = f"factory/issue-{issue}"
    variables = {"owner": owner, "name": name, "issue": issue, "branch": branch,
                 "ref": f"refs/heads/{branch}", "cursor": None}
    seen = set()
    matches = []
    snapshot = None
    while True:
        remote = query(variables)
        if remote is None or remote["nameWithOwner"].lower() != repo.lower():
            raise ValueError("O GitHub não confirmou o repositório solicitado.")
        if remote["issue"] is None:
            raise ValueError(f"#{issue} não é uma issue acessível nesse repositório.")
        default = remote["defaultBranchRef"]
        state = remote["issue"]["state"]
        ref = remote["ref"]
        if state not in ("OPEN", "CLOSED") or not default["name"]:
            raise ValueError("Estado da issue ou branch padrão inconclusivo.")
        current = {"repo": remote["nameWithOwner"], "issue": issue, "issue_state": state,
                   "base_branch": default["name"], "base_sha": commit_sha(default),
                   "branch": branch, "branch_sha": None if ref is None else commit_sha(ref)}
        if snapshot is not None and snapshot != current:
            raise ValueError("O estado remoto mudou durante a consulta. Execute novamente.")
        snapshot = current
        if state == "CLOSED":
            return {**snapshot, "state": "issue_fechada", "pr": None}

        connection = remote["pullRequests"]
        if not isinstance(connection["nodes"], list):
            raise ValueError("Lista de PRs inconclusiva.")
        for pr in connection["nodes"]:
            if pr["headRepository"]["nameWithOwner"].lower() != repo.lower():
                continue
            if (pr["headRefName"] != branch or pr["baseRefName"] != snapshot["base_branch"]
                    or snapshot["branch_sha"] is None or pr["headRefOid"] != snapshot["branch_sha"]):
                raise ValueError(f"PR aberta na branch reservada com base ou head divergente: {pr['url']}.")
            matches.append({key: pr[key] for key in ("number", "url", "isDraft", "headRefOid")})
        page = connection["pageInfo"]
        if page["hasNextPage"] is False:
            break
        cursor = page["endCursor"]
        if page["hasNextPage"] is not True or not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("Paginação de PRs inconclusiva.")
        seen.add(cursor)
        variables["cursor"] = cursor

    if len(matches) > 1:
        raise ValueError("Mais de uma PR aberta usa a branch reservada.")
    if matches:
        return {**snapshot, "state": "pr_aberta", "pr": matches[0]}
    return {**snapshot, "state": "sem_pr_aberta", "pr": None}


def main():
    parser = argparse.ArgumentParser(description="Consulta a issue e a branch reservada no GitHub.")
    parser.add_argument("repo")
    parser.add_argument("issue")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("Informe o repositório no formato owner/repo.")
    if not re.fullmatch(r"0*[1-9][0-9]*", args.issue):
        parser.error("Informe um número de issue positivo escrito com dígitos ASCII.")
    try:
        print(json.dumps(reconcile(args.repo, int(args.issue)), ensure_ascii=False))
    except subprocess.CalledProcessError as error:
        sys.exit(f"Consulta ao GitHub inconclusiva: {error.stderr.strip() or error}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as error:
        sys.exit(f"Consulta ao GitHub inconclusiva: {error}")


if __name__ == "__main__":
    main()
