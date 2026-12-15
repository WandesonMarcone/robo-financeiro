#!/usr/bin/env python3
"""Reaudita a completude dos FIIs unindo Neon + extracao gerencial.

Sem IA nova e sem inventar dado: le snapshots_fiis (P/VP/DY/liquidez),
dados_financeiros_fiis (patrimonio), evidencias_taxonomia_ativos
(tipo/segmento), catalogo (nome) e o resumo_ia do gerencial mais recente,
e mede a cobertura por tipo de fundo (papel/FOF: campos imobiliarios
diretos sao N/A e saem do denominador; alavancagem continua cobrada).

Padrao e somente leitura (simulacao). ``--registrar`` grava uma linha nova
em auditorias_completude_ativos por FII auditado.

Uso:
    python scripts/auditar_completude_fiis.py [TICKER ...] [--registrar]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def resumir(relatorios):
    return {
        "total": len(relatorios),
        "por_status": dict(Counter(r["status"] for r in relatorios)),
        "por_tipo": dict(Counter(r["tipo_fundo"] or "desconhecido"
                                 for r in relatorios)),
        "cobertura_media": round(
            sum(r["cobertura"] for r in relatorios) / len(relatorios), 2
        ) if relatorios else 0.0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tickers", nargs="*", help="FIIs (padrao: todos)")
    parser.add_argument("--registrar", action="store_true",
                        help="grava o resultado no Neon (padrao: so simula)")
    args = parser.parse_args(argv)

    from atualizador_documentos import SessionDB
    from services.auditoria_completude_ativos import auditar_fiis

    sessao = SessionDB()
    try:
        relatorios = auditar_fiis(
            sessao,
            tickers=[t.upper() for t in args.tickers] or None,
            registrar=args.registrar,
        )
    finally:
        sessao.close()
    for relatorio in relatorios:
        print(json.dumps({
            "ticker": relatorio["ticker"],
            "tipo_fundo": relatorio["tipo_fundo"],
            "status": relatorio["status"],
            "cobertura": relatorio["cobertura"],
            "pendentes": relatorio["campos_pendentes"],
            "sem_evidencia": relatorio["campos_sem_evidencia"],
            "nao_aplicaveis": [item["campo"] for item in
                               relatorio["campos_nao_aplicaveis"]],
        }, ensure_ascii=False))
    print(json.dumps({"resumo": resumir(relatorios),
                      "registrado": args.registrar}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
