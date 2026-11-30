import argparse
import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile


def common_git_directory(repo):
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    )
    return Path(os.fsdecode(result.stdout.removesuffix(b"\n"))).resolve()


def read_claim(path):
    try:
        claim = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise ValueError(f"Registro de execução ilegível em {path}.") from error
    if isinstance(claim, dict):
        token, mode, issue, started_at = (claim.get(key) for key in ("token", "mode", "issue", "started_at"))
        valid_mode = (mode == "run" and issue is None) or (mode == "build" and type(issue) is int and issue > 0)
        valid_token = isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token)
        if valid_token and valid_mode and isinstance(started_at, str) and started_at.strip():
            return claim
    raise ValueError(f"Registro de execução inválido em {path}.")


def write_claim(path, claim):
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(claim, temporary)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def manage(repo, args):
    common = common_git_directory(repo)
    path = common / "factory-build.json"
    with (common / "factory-build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        claim = read_claim(path)
        if args.action == "status":
            return {"path": str(path), "active": claim is not None,
                    "execution": {key: claim[key] for key in ("mode", "issue", "started_at")} if claim else None}
        if args.action == "acquire":
            if claim is not None:
                workflow = "run" if claim["mode"] == "run" else f"build #{claim['issue']}"
                raise ValueError(f"Execução já reservada por {workflow} desde {claim['started_at']} ({path}).")
            claim = {"token": secrets.token_hex(16), "mode": args.mode, "issue": args.issue,
                     "started_at": datetime.now(timezone.utc).isoformat()}
            write_claim(path, claim)
            return claim
        if claim is None or not secrets.compare_digest(claim["token"], args.token):
            if args.action == "release" and claim is None:
                return {"released": False}
            raise ValueError(f"O identificador não corresponde à execução ativa em {path}.")
        if args.action == "release":
            path.unlink()
            return {"released": True}
        return {"active": True, "mode": claim["mode"], "issue": claim["issue"]}


def main():
    parser = argparse.ArgumentParser(description="Reserva uma execução da Factory no checkout Git.")
    parser.add_argument("--repo", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    acquire = actions.add_parser("acquire")
    acquire.add_argument("mode", choices=("run", "build"))
    acquire.add_argument("issue", nargs="?")
    actions.add_parser("status")
    for action in ("check", "release"):
        actions.add_parser(action).add_argument("token")
    args = parser.parse_args()
    if args.action == "acquire":
        if args.mode == "run" and args.issue is not None:
            parser.error("O modo run recebe a fila e não aceita um número de issue.")
        if args.mode == "build":
            if not args.issue or not re.fullmatch(r"0*[1-9][0-9]*", args.issue):
                parser.error("O modo build exige um número de issue positivo em dígitos ASCII.")
            args.issue = int(args.issue)
    if args.action in ("check", "release") and not re.fullmatch(r"[0-9a-f]{32}", args.token):
        parser.error("Informe o identificador retornado por acquire.")
    try:
        print(json.dumps(manage(args.repo, args), ensure_ascii=False))
    except subprocess.CalledProcessError as error:
        sys.exit(f"Reserva da Factory pendente: {os.fsdecode(error.stderr).strip() or error}")
    except (OSError, ValueError) as error:
        sys.exit(f"Reserva da Factory pendente: {error}")


if __name__ == "__main__":
    main()
