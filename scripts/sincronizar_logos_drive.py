"""Sincroniza as logos da pasta Ícones B3 (Drive) com o catálogo no Neon.

Contexto (item 76, 09/12/2026): a pasta Ícones B3 no Drive é onde as logos
vivem, mas o catálogo ``carteira_api.logo_drive_catalog`` só era alimentado
pelo script manual ``scripts/aquecer_logos_web_carteira.py`` e pelo endpoint
da PR #151 (sob demanda). Um arquivo colocado na pasta (ex.: ITUB4.png,
enviado em 07/12/2026) ficava invisível até alguém lembrar de registrar.

Este script espelha a pasta no catálogo: arquivos novos entram (pela raiz
B3 para ações, pelo ticker cheio para FIIs), arquivos removidos do Drive
saem do catálogo. Não busca no Logo.dev — isso é papel do endpoint.

Uso:
    python -m scripts.sincronizar_logos_drive
    python -m scripts.sincronizar_logos_drive --dry-run

Precisa das variáveis CLIENT_ID, CLIENT_SECRET e REFRESH_TOKEN (as mesmas
que o robô usa no Render; no GitHub Actions vêm dos secrets do
repositório) e de DATABASE_URL. Em falha, devolve "ok": false e sai com
código 1, sem ter escrito nada no catálogo.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from modules.GoogleDriveManager import GoogleDriveManager
from pipeline_dados.conexao import obter_session_factory
from services.sincronizacao_logos import (
    SincronizacaoLogosError,
    sincronizar_logos,
)

_CREDENCIAIS_DRIVE = ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")


def main(dry_run=False):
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
    try:
        gerente = GoogleDriveManager()
    except Exception as exc:  # pragma: no cover - falha de construção
        return {"ok": False, "erro": f"não foi possível abrir o Drive: {exc}"}
    try:
        resumo = sincronizar_logos(
            gerente, obter_session_factory(), dry_run=dry_run
        )
    except SincronizacaoLogosError as exc:
        return {"ok": False, "erro": str(exc)}
    return {"ok": True, "dry_run": bool(dry_run), **resumo}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Sincroniza as logos do Drive com o catálogo no Neon."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Mostra o que mudaria sem escrever no catálogo.",
    )
    args = parser.parse_args()
    resultado = main(dry_run=args.dry_run)
    print(json.dumps(resultado, ensure_ascii=False, indent=2, default=str))
    sys.exit(0 if resultado.get("ok") else 1)
