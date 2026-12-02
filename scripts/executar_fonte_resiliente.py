"""Execução resiliente de uma fonte externa em workflows.

Executa um comando com tentativas, timeout por tentativa e um registro curto
para o resumo do GitHub Actions. O comando deve ser idempotente ou ter sua
própria chave de lote, pois pode ser reexecutado após uma falha transitória.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--nome", required=True)
    parser.add_argument("--tentativas", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("informe o comando após --")

    tentativas = max(1, args.tentativas)
    timeout = max(1, args.timeout)
    ultimo_erro = "comando não executado"
    inicio = datetime.now(timezone.utc).isoformat()
    status = "falha"
    tentativa_final = 0

    for tentativa in range(1, tentativas + 1):
        tentativa_final = tentativa
        print(f"::group::Fonte {args.nome} — tentativa {tentativa}/{tentativas}")
        try:
            resultado = subprocess.run(command, check=False, timeout=timeout)
            if resultado.returncode == 0:
                status = "ok"
                ultimo_erro = ""
                print(f"Fonte {args.nome} concluída na tentativa {tentativa}.")
                print("::endgroup::")
                break
            ultimo_erro = f"exit_code={resultado.returncode}"
            print(f"::warning::Fonte {args.nome} retornou {ultimo_erro}.")
        except subprocess.TimeoutExpired:
            ultimo_erro = f"timeout>{timeout}s"
            print(f"::warning::Fonte {args.nome} excedeu {timeout}s.")
        except OSError as exc:
            ultimo_erro = f"{type(exc).__name__}: {exc}"
            print(f"::warning::Fonte {args.nome} não iniciou: {ultimo_erro}.")
        finally:
            print("::endgroup::")
        if tentativa < tentativas:
            espera = min(60, 2 ** tentativa)
            print(f"Aguardando {espera}s antes da próxima tentativa.")
            time.sleep(espera)

    registro = {
        "nome": args.nome,
        "status": status,
        "tentativas": tentativa_final,
        "erro": ultimo_erro,
        "inicio": inicio,
        "fim": datetime.now(timezone.utc).isoformat(),
    }
    status_dir = Path(os.environ.get("WORKFLOW_STATUS_DIR", "workflow-status"))
    status_dir.mkdir(parents=True, exist_ok=True)
    (status_dir / f"{args.nome}.json").write_text(
        json.dumps(registro, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        simbolo = "✅" if status == "ok" else "⚠️"
        with open(summary, "a", encoding="utf-8") as arquivo:
            arquivo.write(
                f"| {simbolo} | {args.nome} | {status.upper()} | "
                f"{tentativa_final}/{tentativas} | {ultimo_erro or '—'} |\n"
            )

    if status != "ok":
        print(f"::error::Fonte {args.nome} falhou após {tentativa_final} tentativa(s): {ultimo_erro}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
