"""Backfill das logos de todos os ativos (Drive <- Logo.dev).

Busca as logos de todas as classes no Logo.dev, salva na pasta Ícones B3
do Drive e deixa a sincronização registrar tudo no catálogo e no cache.
Uso:
    python -m scripts.backfill_logos [--classe acao|fii|etf|bdr|todas]
        [--limite N] [--dry-run]

``--classe`` filtra uma classe só; ``--limite`` corta o universo (ordem:
acao, fii, etf, bdr) — útil para testar com poucos ativos; ``--dry-run``
mostra o que seria feito sem baixar nem gravar nada.

Precisa das variáveis CLIENT_ID, CLIENT_SECRET e REFRESH_TOKEN (as mesmas
que o robô usa no Render; no GitHub Actions vêm dos secrets do
repositório) e de DATABASE_URL. O token do Logo.dev é lido de uma URL
Logo.dev já existente no Neon, com fallback para LOGO_DEV_TOKEN. Em falha
prévia (token, universo ou catálogo), devolve "ok": false e sai com
código 1. Falhas por ativo vão para o resumo e não derrubam a execução.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from modules.GoogleDriveManager import GoogleDriveManager
from pipeline_dados.conexao import obter_session_factory
from services.backfill_logos import CLASSES, executar_backfill

_CREDENCIAIS_DRIVE = ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")


def _parse_limite(texto):
    if texto is None or not str(texto).strip():
        return None
    try:
        valor = int(str(texto).strip())
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--limite precisa ser um número inteiro, não {texto!r}."
        )
    if valor < 0:
        raise argparse.ArgumentTypeError("--limite não pode ser negativo.")
    return valor


def main(classe="todas", limite=None, dry_run=False):
    ausentes = [
        nome for nome in _CREDENCIAIS_DRIVE if not (os.environ.get(nome) or "").strip()
    ]
    if ausentes:
        return {
            "ok": False,
            "erro": (
                "credenciais do Drive ausentes: "
                + ", ".join(ausentes)
                + ". Defina CLIENT_ID, CLIENT_SECRET e REFRESH_TOKEN."
            ),
        }
    if classe == "todas":
        classes = CLASSES
    elif classe in CLASSES:
        classes = (classe,)
    else:
        return {"ok": False, "erro": f"classe inválida: {classe!r}."}
    try:
        gerente = GoogleDriveManager()
    except Exception as exc:  # pragma: no cover - falha de construção
        return {"ok": False, "erro": f"não foi possível abrir o Drive: {exc}"}
    resultado = executar_backfill(
        gerente,
        obter_session_factory(),
        classes=classes,
        limite=limite,
        dry_run=dry_run,
    )
    return resultado


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Backfill das logos de todos os ativos (Logo.dev -> Drive)."
    )
    parser.add_argument(
        "--classe",
        default="todas",
        choices=["todas", *CLASSES],
        help="Classe de ativos (padrão: todas).",
    )
    parser.add_argument(
        "--limite",
        default=None,
        type=_parse_limite,
        help="Máximo de ativos (ordem: acao, fii, etf, bdr).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Mostra o que seria feito sem baixar nem gravar nada.",
    )
    args = parser.parse_args()
    resultado = main(
        classe=args.classe, limite=args.limite, dry_run=args.dry_run
    )
    print(json.dumps(resultado, ensure_ascii=False, indent=2, default=str))
    sys.exit(0 if resultado.get("ok") else 1)
