"""Importa lote autorizado ou calcula ranking a partir do último fechamento."""
from __future__ import annotations

import argparse
import os
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import text

from services.configuracoes_alertas import obter_configuracao_alertas
from services.entrega_movimentos import entregar, mensagem_mercado_amplo, registrar_eventos
from services.mercado_amplo import CLASSES, calcular_ranking, ler_lote, verificar_cobertura


def importar(sessao, conteudo, referencia, fonte, minimos):
    ativos, cotacoes = ler_lote(conteudo, referencia)
    anterior = sessao.execute(text("""
        SELECT classe,ticker FROM mercado_universo_eod WHERE classe IN ('ACAO','FII') AND data_referencia=(
            SELECT MAX(data_referencia) FROM mercado_cargas_eod WHERE data_referencia<:dia)
    """), {"dia": referencia}).all()
    contagens = verificar_cobertura(ativos, set(anterior), minimos)
    # Uma carga validada substitui apenas o próprio dia, em uma transação.
    try:
        sessao.execute(text("DELETE FROM mercado_cotacoes_eod WHERE data_referencia=:dia"), {"dia": referencia})
        sessao.execute(text("DELETE FROM mercado_universo_eod WHERE data_referencia=:dia"), {"dia": referencia})
        sessao.execute(text("DELETE FROM mercado_cargas_eod WHERE data_referencia=:dia"), {"dia": referencia})
        sessao.execute(text("""INSERT INTO mercado_universo_eod
                (data_referencia,classe,ticker,fonte) VALUES (:dia,:classe,:ticker,:fonte)"""),
                [{"dia": referencia, "classe": classe, "ticker": ticker, "fonte": fonte}
                 for classe, ticker in sorted(ativos)])
        sessao.execute(text("""INSERT INTO mercado_cotacoes_eod
                (data_referencia,classe,ticker,fechamento_ajustado,volume_negociado,negocios,fonte)
                VALUES (:data,:classe,:ticker,:preco,:volume,:negocios,:fonte)"""),
                [{**item, "preco": str(item["preco"]), "volume": str(item["volume"]), "fonte": fonte}
                 for item in cotacoes])
        sessao.execute(text("""INSERT INTO mercado_cargas_eod
            (data_referencia,fonte,instrumentos,cotacoes) VALUES (:dia,:fonte,:n,:q)"""),
            {"dia": referencia, "fonte": fonte, "n": len(ativos), "q": len(cotacoes)})
        sessao.commit()
    except Exception:
        sessao.rollback()
        raise
    return {"data": referencia.isoformat(), "instrumentos": contagens,
            "cotacoes": len(cotacoes)}


def carregar_cotacoes(sessao, referencia):
    linhas = sessao.execute(text("""
        SELECT classe,ticker,data_referencia AS data,fechamento_ajustado AS preco,
               volume_negociado AS volume,negocios
        FROM mercado_cotacoes_eod
        WHERE classe IN ('ACAO','FII') AND data_referencia BETWEEN :inicio AND :fim
    """), {"inicio": referencia - timedelta(days=12), "fim": referencia}).mappings().all()
    normalizadas = [{**dict(r), "data": date.fromisoformat(r["data"]) if isinstance(r["data"], str) else r["data"],
                     "preco": Decimal(str(r["preco"])), "volume": Decimal(str(r["volume"]))}
                    for r in linhas]
    atual = [r for r in normalizadas if r["data"] == referencia]
    historico = [r for r in normalizadas if r["data"] < referencia]
    return atual, historico


def executar_ranking(sessao, periodo, referencia, *, enviar=None, destino=None):
    carga = sessao.execute(text("""SELECT data_referencia,instrumentos,cotacoes
        FROM mercado_cargas_eod WHERE data_referencia=:dia"""), {"dia": referencia}).first()
    if not carga or not carga[2]:
        raise RuntimeError("lote de fechamento validado ausente")
    atual, historico = carregar_cotacoes(sessao, referencia)
    if len(atual) != carga[2]:
        raise RuntimeError("fechamento incompleto")
    config = obter_configuracao_alertas(sessao)
    top_n = config["global"]["weekly_top_n"]
    eventos = calcular_ranking(atual, historico, config, periodo, referencia,
        volume_minimo=Decimal(str(config["global"]["min_volume"])),
        negocios_minimos=config["global"]["min_trades"],
        preco_minimo=Decimal(str(config["global"]["min_price"])),
        top_n=top_n)
    registrar_eventos(sessao, eventos)
    if eventos and enviar and destino and config["global"]["admin_all_market"]:
        mensagem = mensagem_mercado_amplo(eventos, periodo, referencia)
        entregar(sessao, [e["chave"] for e in eventos], destino, mensagem, enviar)
    return {"eventos": len(eventos), "instrumentos": carga[1], "cotacoes": carga[2]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--modo", choices=("importar", "diario", "semanal"), required=True)
    parser.add_argument("--data", type=date.fromisoformat)
    args = parser.parse_args()
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    referencia = args.data or (hoje - timedelta(days=1) if args.modo == "importar" else hoje)
    from atualizador_documentos import SessionDB
    sessao = SessionDB()
    try:
        if args.modo == "importar":
            if os.environ.get("MARKET_EOD_LICENSE_CONFIRMED") != "true":
                raise RuntimeError("fonte automatizada ainda sem autorização confirmada")
            url = os.environ.get("MARKET_EOD_URL", "")
            fonte = os.environ.get("MARKET_EOD_SOURCE", "")
            if not url.startswith("https://") or not fonte:
                raise RuntimeError("fonte HTTPS e identificação obrigatórias")
            req = urllib.request.Request(url.replace("{date}", referencia.isoformat()),
                headers={"Authorization": "Bearer " + os.environ.get("MARKET_EOD_TOKEN", "")})
            with urllib.request.urlopen(req, timeout=60) as resposta:
                conteudo = resposta.read(25_000_001)
            minimos = {c: int(os.environ.get(f"MARKET_MIN_{c}", "0")) for c in CLASSES}
            if any(n < 1 for n in minimos.values()):
                raise RuntimeError("mínimos por classe precisam ser configurados")
            print(importar(sessao, conteudo, referencia, fonte, minimos))
        else:
            if not args.data:
                referencia = sessao.execute(text("SELECT MAX(data_referencia) FROM mercado_cargas_eod")).scalar()
            if not referencia or (hoje - referencia).days > (2 if args.modo == "semanal" else 1):
                raise RuntimeError("fechamento indisponível ou desatualizado")
            from services.entrega_movimentos import enviar_telegram
            print(executar_ranking(sessao, args.modo, referencia, enviar=enviar_telegram,
                                  destino=os.environ.get("TELEGRAM_ADMIN_ID")))
    finally:
        sessao.close()


if __name__ == "__main__":
    main()
