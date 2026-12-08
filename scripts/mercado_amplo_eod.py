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
from services.radar_adicionar_ativos import adicionar_ativos_aprovados


def importar(sessao, ativos, cotacoes, referencia, fonte, minimos):
    anterior = sessao.execute(text("""
        SELECT classe,ticker FROM mercado_universo_eod WHERE classe IN ('ACAO','FII','ETF','BDR') AND data_referencia=(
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
    # Descritivos de ativos novos vão para os catálogos em transações
    # próprias, uma por catálogo: se um catálogo falhar (ex.: migration
    # 0034 ou 0035 ainda não aplicada), o fechamento já validado não
    # pode ser perdido. Os descritivos de ETF/BDR que faltarem são
    # completados pela coleta noturna quando visitar o ativo; os de
    # ação/FII entram na próxima importação, depois da migration.
    try:
        _registrar_descritivos_novos(sessao, cotacoes, "IMPORTAR_MERCADO_AMPLO")
        sessao.commit()
    except Exception as exc:
        sessao.rollback()
        print(f"⚠️ Catálogos de descritivos não atualizados ({type(exc).__name__}); "
              f"descritivos ficam para a próxima captura.")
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


INDICES_FECHAMENTO = ("IFIX", "Ibovespa")
# Uma vela mais antiga que isso não é "o último pregão": o feed está
# desatualizado e não há o que importar a partir dele.
PRAZO_MAXIMO_VELA_DIAS = 7


def _dias_completos(registros):
    """Dias em que IFIX e Ibovespa têm vela com fechamento."""
    por_data = {}
    for item in registros or []:
        data_pregao = item.get("data_pregao")
        indice = item.get("indice")
        if (data_pregao is None or item.get("fechamento") is None
                or indice not in INDICES_FECHAMENTO):
            continue
        por_data.setdefault(data_pregao, set()).add(indice)
    return [dia for dia, indices in por_data.items()
            if set(INDICES_FECHAMENTO) <= indices]


def _ultimo_dia_util(hoje):
    """Último dia de semana (seg–sex) antes de ``hoje``.

    Fallback quando o Yahoo não responde: não conhece feriados da B3,
    só evita o erro clássico de "ontem" cair no fim de semana.
    """
    dia = hoje - timedelta(days=1)
    while dia.weekday() >= 5:  # sábado ou domingo
        dia -= timedelta(days=1)
    return dia


def _buscar_indices_b3_ohlc():
    """Importa buscar_indices_b3_ohlc sob demanda.

    modules.utils carrega gspread, pandas e telebot na importação; o
    importar só precisa dele para resolver a referência, então o import
    fica aqui para não pesar a importação do módulo.
    """
    from modules.utils import buscar_indices_b3_ohlc
    return buscar_indices_b3_ohlc


def referencia_importar(hoje, data_explicita=None, buscar_indices=None, agora=None):
    """Data de referência do importar.

    ``--data`` explícito sempre prevalece. Sem ele, tenta primeiro a rota
    por dados: o último pregão confirmado por IFIX e Ibovespa no Yahoo
    (mesma regra de scripts/persistir_fechamento_eod.py), que cobre
    feriados. Se o Yahoo não responder ou não trouxer registros, cai para
    o último dia útil. Se trouxer registros mas nenhum pregão válido nos
    últimos 7 dias, retorna None: o feed está desatualizado e o importar
    deve falhar antes de reservar a tentativa da Brapi, sem adivinhar.
    """
    if data_explicita is not None:
        return data_explicita
    agora = agora or datetime.now(ZoneInfo("America/Sao_Paulo"))
    buscar = buscar_indices or _buscar_indices_b3_ohlc()
    try:
        registros = buscar()
    except Exception:
        registros = None
    if not registros:
        return _ultimo_dia_util(hoje)
    completos = _dias_completos(registros)
    if not completos:
        return _ultimo_dia_util(hoje)
    referencia = max(completos)
    if (agora.date() - referencia).days > PRAZO_MAXIMO_VELA_DIAS:
        return None
    return referencia


def carregar_cotacoes(sessao, referencia):
    linhas = sessao.execute(text("""
        SELECT classe,ticker,data_referencia AS data,fechamento AS preco,
               variacao_dia,volume_financeiro_estimado AS volume
        FROM mercado_cotacoes_eod
        WHERE classe IN ('ACAO','FII','ETF','BDR') AND data_referencia BETWEEN :inicio AND :fim
    """), {"inicio": referencia - timedelta(days=12), "fim": referencia}).mappings().all()
    normalizadas = [{**dict(r), "data": date.fromisoformat(r["data"]) if isinstance(r["data"], str) else r["data"],
                     "preco": Decimal(str(r["preco"])), "variacao_dia": Decimal(str(r["variacao_dia"])),
                     "volume": Decimal(str(r["volume"]))}
                    for r in linhas]
    atual = [r for r in normalizadas if r["data"] == referencia]
    historico = [r for r in normalizadas if r["data"] < referencia]
    return atual, historico


def _registrar_descritivos_novos(sessao, cotacoes, fonte):
    """Grava os descritivos dos ativos novos nos catálogos (4 classes).

    Regra geral "escrever uma vez, só para ativo novo": o importar lê a
    lista completa da Brapi e costuma ser o primeiro a ver um ativo novo,
    então grava nome/setor/categoria/valor de mercado na primeira vez.
    INSERT ... ON CONFLICT DO NOTHING: linhas que já existem nunca são
    tocadas — nem o nome, nem setor, nem categoria. O país não vem na
    lista da Brapi e é completado depois pela coleta noturna (Yahoo),
    só para ETF/BDR.
    - ETF/BDR -> instrumentos_internacionais (migration 0034).
    - ACAO/FII -> catalogo_acoes_fiis (migration 0035). Não há lugar
      adequado no `ativos` (exige CNPJ, que a lista não traz, e não tem
      colunas de nome/setor) nem na planilha (a noturna reescreve B/C
      todo dia a partir do Fundamentus). O Tipo do FII não entra aqui:
      ele não sai da lista Brapi.
    Cada catálogo é gravado na sua própria transação: a falha de um
    (ex.: migration ainda não aplicada) não impede o outro nem perde
    o fechamento já validado.
    """
    def _linhas(classes):
        return [{
            "ticker": item["ticker"], "classe": item["classe"],
            "nome": item.get("nome") or item["ticker"],
            "setor": item.get("setor"), "subsetor": item.get("subsetor"),
            "valor_mercado": (str(item["valor_mercado"])
                              if item.get("valor_mercado") is not None else None),
            "fonte": fonte,
        } for item in cotacoes if item["classe"] in classes]

    catalogos = (
        ("instrumentos_internacionais", _linhas({"ETF", "BDR"}),
         """INSERT INTO instrumentos_internacionais
                (ticker, tipo, nome, simbolo_yahoo_br, setor, subsetor,
                 valor_mercado, fonte_cadastro, ativo)
            VALUES (:ticker, :classe, :nome, :yahoo, :setor, :subsetor,
                    :valor_mercado, :fonte, TRUE)
            ON CONFLICT (ticker) DO NOTHING"""),
        ("catalogo_acoes_fiis", _linhas({"ACAO", "FII"}),
         """INSERT INTO catalogo_acoes_fiis
                (ticker, classe, nome, setor, subsetor, valor_mercado,
                 fonte_cadastro)
            VALUES (:ticker, :classe, :nome, :setor, :subsetor,
                    :valor_mercado, :fonte)
            ON CONFLICT (ticker) DO NOTHING"""),
    )
    total = 0
    for tabela, linhas, sql in catalogos:
        if not linhas:
            continue
        try:
            if tabela == "instrumentos_internacionais":
                linhas = [{**linha, "yahoo": f"{linha['ticker']}.SA"}
                         for linha in linhas]
            sessao.execute(text(sql), linhas)
            sessao.commit()
            total += len(linhas)
        except Exception as exc:
            sessao.rollback()
            print(f"⚠️ Catálogo {tabela} não atualizado ({type(exc).__name__}); "
                  f"descritivos ficam para a próxima captura.")
    return total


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
    # O Radar é somente leitura: o nome vem do catálogo, já guardado na
    # primeira captura do ativo. Sem nome guardado, o evento segue só com
    # o ticker — nenhuma busca de nome, nenhuma escrita no Neon aqui.
    from services.nomes_internacionais import anexar_nomes_cadastrados
    anexar_nomes_cadastrados(sessao, qualificados)
    # A auditoria inclui também os ativos sem fundamentos, que não entram no envio.
    sessao.commit()
    enviados = 0
    if qualificados and enviar and destino and config["global"]["admin_all_market"]:
        enviados = entregar_movimentos_amplos(sessao, qualificados, destino, periodo, referencia, enviar)
    # Auto-adicionar: só no ranking diário e só depois do envio. O semanal
    # não adiciona (o ativo já entra pelo diário seguinte, se confirmar o
    # movimento). A adição nunca derruba o ranking nem o envio: se falhar
    # por completo, o pior caso é o ativo entrar no universo só pela
    # noturna seguinte, via scraper.
    adicionados = {"adicionados": [], "ja_acompanhados": [],
                   "adiados_por_limite": [], "ignorados": [], "falhas": []}
    if periodo == "diario":
        try:
            adicionados = adicionar_ativos_aprovados(sessao, qualificados, referencia)
        except Exception as exc:
            print(f"radar_adicionar_ativos falhou: {exc}")
    return {"eventos": len(eventos), "enviados": enviados,
            "triagem": triagem, "instrumentos": carga[1], "cotacoes": carga[2],
            "adicionados": adicionados}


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
    if args.modo == "importar":
        # A referência é resolvida antes de qualquer reserva: um dispatch
        # sem pregão válido falha aqui, sem consumir a tentativa da Brapi.
        referencia = referencia_importar(hoje, args.data)
        if referencia is None:
            raise RuntimeError("último pregão não confirmado pelos índices; sem importação")
    else:
        referencia = args.data or hoje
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
                       for c, n in (("ACAO", 300), ("FII", 250), ("ETF", 150), ("BDR", 500))}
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
