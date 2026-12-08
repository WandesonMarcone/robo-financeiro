"""Backfill manual dos dados de ETFs/BDRs já cadastrados.

Percorre instrumentos_internacionais com nome igual ao ticker (ou vazio)
ou com setor nulo e completa nome real, setor, categoria, país e valor de
mercado com o mesmo resolvedor do cadastro (Brapi /quote com token, depois
Yahoo). Só preenche campos vazios; nunca apaga dado já existente.

Uso:
    python -m scripts.enriquecer_instrumentos_internacionais --dry-run
    python -m scripts.enriquecer_instrumentos_internacionais --limite 20
    python -m scripts.enriquecer_instrumentos_internacionais --ticker NVDC34

Não há workflow para este script: o Wandeson decide quando rodar. O
resolvedor preguiçoso de services/nomes_internacionais.py continua como
fallback para tickers que ainda não estão no catálogo.
"""
from __future__ import annotations

import argparse
import json
import os

from sqlalchemy import text

from atualizador_documentos import SessionDB
from services.nomes_internacionais import enriquecer_dados


def _campo_vazio(valor, ticker=None):
    if valor is None:
        return True
    if isinstance(valor, str):
        vazio = not valor.strip()
        if ticker and valor.strip().upper() == ticker:
            return True
        return vazio
    return False


def _selecionar_pendentes(sessao, ticker=None, limite=20):
    return sessao.execute(text("""
        SELECT ticker, tipo, nome, setor, subsetor, pais, valor_mercado
        FROM instrumentos_internacionais
        WHERE ativo=TRUE
          AND (nome IS NULL OR nome = ticker OR setor IS NULL)
          AND (:ticker = '' OR ticker = :ticker)
        ORDER BY atualizado_em NULLS FIRST, ticker
        LIMIT :limite
    """), {"ticker": (ticker or "").strip().upper(),
           "limite": max(1, min(int(limite), 100))}).mappings().all()


def executar(ticker=None, limite=20, dry_run=False, session_factory=None,
             enriquecer=None, token=None):
    resolver = enriquecer or enriquecer_dados
    token = token if token is not None else (os.getenv("BRAPI_TOKEN") or "").strip() or None
    sessao = session_factory() if session_factory else SessionDB()
    resumo = {"processados": 0, "gravados": 0, "sem_dados": 0, "erros": 0, "itens": []}
    try:
        linhas = _selecionar_pendentes(sessao, ticker=ticker, limite=limite)
        for linha in linhas:
            ticker_linha = str(linha["ticker"]).strip().upper()
            tipo = str(linha.get("tipo") or "").strip().upper()
            resumo["processados"] += 1
            try:
                dados = resolver(ticker_linha, tipo, token=token) or {}
            except Exception as exc:  # noqa: BLE001 - segue para o próximo ticker
                resumo["erros"] += 1
                resumo["itens"].append({"ticker": ticker_linha, "status": "ERRO",
                                       "erro": type(exc).__name__})
                continue
            preenchidos = {}
            for campo in ("nome", "setor", "subsetor", "pais", "valor_mercado"):
                valor = dados.get(campo)
                if valor is None:
                    continue
                if _campo_vazio(linha.get(campo), ticker_linha):
                    preenchidos[campo] = valor
            if not preenchidos:
                resumo["sem_dados"] += 1
                resumo["itens"].append({"ticker": ticker_linha, "status": "SEM_DADO"})
                continue
            if dry_run:
                resumo["itens"].append({"ticker": ticker_linha, "status": "PLANEJADO",
                                       "preenchidos": preenchidos})
                continue
            try:
                atribuicoes = ", ".join(f"{campo}=:{campo}" for campo in preenchidos)
                sessao.execute(text(f"""
                    UPDATE instrumentos_internacionais
                    SET {atribuicoes}, atualizado_em=NOW()
                    WHERE ticker=:ticker
                """), {**preenchidos, "ticker": ticker_linha})
                sessao.commit()
            except Exception as exc:  # noqa: BLE001 - segue para o próximo ticker
                sessao.rollback()
                resumo["erros"] += 1
                resumo["itens"].append({"ticker": ticker_linha, "status": "ERRO",
                                       "erro": type(exc).__name__})
                continue
            resumo["gravados"] += 1
            resumo["itens"].append({"ticker": ticker_linha, "status": "GRAVADO",
                                   "preenchidos": preenchidos})
    finally:
        sessao.close()
    return resumo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticker", default="", help="Enriquecer só este ticker")
    parser.add_argument("--limite", type=int, default=20, help="Máximo por execução")
    parser.add_argument("--dry-run", action="store_true",
                        help="Mostra o que mudaria sem gravar nada")
    args = parser.parse_args()
    resumo = executar(ticker=args.ticker or None, limite=args.limite,
                      dry_run=args.dry_run)
    print(json.dumps(resumo, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
