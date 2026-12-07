"""Importa o mercado amplo da brapi e calcula os alertas administrativos."""
from __future__ import annotations

import argparse
import os
import urllib.error
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import text

from services.configuracoes_alertas import obter_configuracao_alertas
from services.entrega_movimentos import entregar_movimentos_amplos, registrar_eventos
from services.brapi_mercado_amplo import buscar_lote
from services.mercado_amplo import calcular_ranking, verificar_cobertura
from services.qualidade_mercado_amplo import filtrar_por_oportunidade


def importar(sessao, ativos, cotacoes, referencia, fonte, minimos):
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
                (data_referencia,classe,ticker,fechamento,variacao_dia,volume_financeiro_estimado,fonte)
                VALUES (:data,:classe,:ticker,:preco,:variacao_dia,:volume,:fonte)"""),
                [{**item, "preco": str(item["preco"]), "variacao_dia": str(item["variacao_dia"]),
                  "volume": str(item["volume"]), "fonte": fonte}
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


def reservar_consulta(sessao, hoje, referencia):
    """Serializa a reserva e limita a duas tentativas/dia e sessenta no mês."""
    if referencia > hoje or (hoje - referencia).days > 4:
        raise ValueError("consulta fora da janela recente de pregão")
    # Evita que duas execuções simultâneas leiam o mesmo contador e excedam
    # a cota local antes da chamada remota.
    if sessao.get_bind().dialect.name == "postgresql":
        sessao.execute(text(
            "SELECT pg_advisory_xact_lock(hashtext('brapi_mercado_amplo_consultas'))"
        ))
    inicio = hoje.replace(day=1)
    total = sessao.execute(text("SELECT COALESCE(SUM(tentativas),0) FROM mercado_consultas_brapi WHERE dia>=:inicio AND dia<=:hoje"),
                           {"inicio": inicio, "hoje": hoje}).scalar()
    if total >= 60:
        raise RuntimeError("teto mensal interno da brapi atingido; conferir quota da conta")
    sessao.execute(text("INSERT INTO mercado_consultas_brapi (dia,tentativas) VALUES (:dia,0) ON CONFLICT DO NOTHING"),
                   {"dia": hoje})
    atual = sessao.execute(text("SELECT tentativas FROM mercado_consultas_brapi WHERE dia=:dia"),
                           {"dia": hoje}).scalar()
    if atual >= 2:
        sessao.rollback()
        raise RuntimeError("teto de duas tentativas brapi por dia atingido")
    sessao.execute(text("UPDATE mercado_consultas_brapi SET tentativas=tentativas+1 WHERE dia=:dia"),
                   {"dia": hoje})
    sessao.commit()  # a reserva é devolvida por reembolsar_consulta se a fonte falhar


def _falha_sem_resposta(exc):
    """True quando a Brapi falhou antes de devolver uma resposta utilizável."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    if isinstance(exc, urllib.error.URLError):
        return True
    if isinstance(exc, TimeoutError):
        return True
    return isinstance(exc, RuntimeError) and str(exc).startswith("brapi HTTP")


def reembolsar_consulta(sessao, hoje):
    """Devolve uma tentativa quando a Brapi falha antes de responder.

    A reserva é feita antes da chamada remota para serializar as execuções;
    sem reembolso, duas falhas transitórias consumiriam o teto de 2/dia e
    bloqueariam qualquer nova tentativa no mesmo dia. Nunca zera abaixo de 0.
    """
    sessao.execute(text(
        "UPDATE mercado_consultas_brapi SET tentativas = CASE "
        "WHEN tentativas > 0 THEN tentativas - 1 ELSE 0 END WHERE dia=:dia"),
        {"dia": hoje})
    sessao.commit()


def carregar_cotacoes(sessao, referencia):
    linhas = sessao.execute(text("""
        SELECT classe,ticker,data_referencia AS data,fechamento AS preco,
               variacao_dia,volume_financeiro_estimado AS volume
        FROM mercado_cotacoes_eod
        WHERE classe IN ('ACAO','FII') AND data_referencia BETWEEN :inicio AND :fim
    """), {"inicio": referencia - timedelta(days=12), "fim": referencia}).mappings().all()
    normalizadas = [{**dict(r), "data": date.fromisoformat(r["data"]) if isinstance(r["data"], str) else r["data"],
                     "preco": Decimal(str(r["preco"])), "variacao_dia": Decimal(str(r["variacao_dia"])),
                     "volume": Decimal(str(r["volume"]))}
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
    eventos = calcular_ranking(atual, historico, config, periodo, referencia,
        volume_minimo=Decimal(str(config["global"]["min_volume"])),
        negocios_minimos=0,  # a lista brapi não entrega número de negócios
        preco_minimo=Decimal(str(config["global"]["min_price"])),
        top_n=None)
    registrar_eventos(sessao, eventos)
    qualificados, triagem = filtrar_por_oportunidade(sessao, eventos, referencia)
    # A auditoria inclui também os ativos sem fundamentos, que não entram no envio.
    sessao.commit()
    enviados = 0
    if qualificados and enviar and destino and config["global"]["admin_all_market"]:
        enviados = entregar_movimentos_amplos(sessao, qualificados, destino, periodo, referencia, enviar)
    return {"eventos": len(eventos), "enviados": enviados,
            "triagem": triagem, "instrumentos": carga[1], "cotacoes": carga[2]}


def destino_administrativo():
    """Usa a configuração existente do bot quando o secret do Actions falta."""
    from config import TELEGRAM_ADMIN_ID
    return os.environ.get("TELEGRAM_ADMIN_ID", "").strip() or TELEGRAM_ADMIN_ID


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
            if sessao.execute(text("SELECT 1 FROM mercado_cargas_eod WHERE data_referencia=:dia"),
                              {"dia": referencia}).scalar():
                print({"data": referencia.isoformat(), "status": "já importada; sem chamadas à brapi"})
                return
            token = os.environ.get("BRAPI_TOKEN", "").strip()
            if not token:
                raise RuntimeError("BRAPI_TOKEN ausente")
            reservar_consulta(sessao, hoje, referencia)
            try:
                ativos, cotacoes = buscar_lote(referencia, token=token)
            except Exception as exc:
                # A fonte falhou antes de responder: a tentativa não foi
                # consumida, então devolve a reserva para não bloquear o dia.
                if _falha_sem_resposta(exc):
                    reembolsar_consulta(sessao, hoje)
                raise
            minimos = {c: int(os.environ.get(f"MARKET_MIN_{c}") or n)
                       for c, n in (("ACAO", 300), ("FII", 250))}
            if any(n < 1 for n in minimos.values()):
                raise RuntimeError("mínimos por classe precisam ser configurados")
            print(importar(sessao, ativos, cotacoes, referencia, "BRAPI_LIST", minimos))
        else:
            if not args.data:
                referencia = sessao.execute(text("SELECT MAX(data_referencia) FROM mercado_cargas_eod")).scalar()
            if not referencia or (hoje - referencia).days > (2 if args.modo == "semanal" else 1):
                raise RuntimeError("fechamento indisponível ou desatualizado")
            from services.entrega_movimentos import enviar_telegram
            print(executar_ranking(sessao, args.modo, referencia, enviar=enviar_telegram,
                                  destino=destino_administrativo()))
    finally:
        sessao.close()


if __name__ == "__main__":
    main()
