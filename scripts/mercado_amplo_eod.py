"""Importa o mercado amplo da brapi e calcula os alertas administrativos."""
from __future__ import annotations

import argparse
import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import text

from modules.calendario_pregao import (
    eh_dia_pregao,
    motivo_sem_pregao,
    ultimo_pregao_antes,
)
from services.configuracoes_alertas import obter_configuracao_alertas
from services.cotahist_b3 import ler_cotahist
from services.entrega_movimentos import entregar_movimentos_amplos, registrar_eventos
from services.brapi_mercado_amplo import buscar_lote
from services.mercado_amplo import calcular_ranking, verificar_cobertura
from services.qualidade_mercado_amplo import filtrar_por_oportunidade
from services.radar_adicionar_ativos import adicionar_ativos_aprovados
from services.limites_qualidade_mercado import (
    JANELA_MEDIA_VOLUME_DIAS,
    PRECO_MINIMO_INSTRUMENTO,
    VOLUME_MINIMO_BDR,
    VOLUME_MINIMO_ETF,
)

# Filtro de qualidade do cadastro de ETF/BDR (2026-12-10, decisão do usuário:
# só os 10 mais líquidos de cada classe ficam no catálogo; um ETF/BDR novo
# só entra se passar no piso de liquidez e de preço). Os valores vivem na
# fonte única services/limites_qualidade_mercado.py, compartilhada com o
# Radar (services/qualidade_mercado_amplo.py, PR #166) — nunca redefinir
# aqui (tests/test_limites_qualidade_mercado.py trava isso). O filtro só
# vale para o registro de descritivos de ETF/BDR novo: o fechamento EOD
# continua com o mercado inteiro e ação/FII não passam por ele.


def _universo_anterior(sessao, referencia):
    return sessao.execute(text("""
        SELECT classe,ticker FROM mercado_universo_eod WHERE classe IN ('ACAO','FII','ETF','BDR') AND data_referencia=(
            SELECT MAX(data_referencia) FROM mercado_cargas_eod WHERE data_referencia<:dia)
    """), {"dia": referencia}).all()


def _gravar_carga(sessao, ativos, cotacoes, referencia, fonte, contagens):
    """Substitui apenas o próprio dia, em uma transação."""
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
    return {"data": referencia.isoformat(), "fonte": fonte,
            "instrumentos": contagens, "cotacoes": len(cotacoes)}


def importar(sessao, ativos, cotacoes, referencia, fonte, minimos):
    contagens = verificar_cobertura(
        ativos, set(_universo_anterior(sessao, referencia)), minimos)
    resultado = _gravar_carga(sessao, ativos, cotacoes, referencia, fonte, contagens)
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


FONTE_COTAHIST = "COTAHIST"


def _cadastro_universo(sessao, referencia):
    """Ticker -> classe da carga anterior: o cadastro que classifica o COTAHIST."""
    return {ticker: classe
            for classe, ticker in _universo_anterior(sessao, referencia)}


def _precos_anteriores(sessao, referencia):
    """Fechamento da carga anterior por (classe, ticker), para a variação."""
    linhas = sessao.execute(text("""
        SELECT classe,ticker,fechamento FROM mercado_cotacoes_eod
        WHERE data_referencia=(
            SELECT MAX(data_referencia) FROM mercado_cargas_eod
            WHERE data_referencia<:dia)
    """), {"dia": referencia}).all()
    return {(classe, ticker): Decimal(str(preco))
            for classe, ticker, preco in linhas}


def preparar_cotahist(sessao, conteudo, referencia):
    """Parse + variação do dia contra a carga anterior, sem gravar nada.

    O COTAHIST não traz variação: ela é calculada do fechamento
    anterior gravado (mesma escala por unidade). Papel sem fechamento
    anterior entra com variação 0 — o ranking não inventa movimento
    para quem não tem base de comparação.
    """
    ativos, cotacoes, ignorados = ler_cotahist(
        conteudo, referencia, _cadastro_universo(sessao, referencia))
    anteriores = _precos_anteriores(sessao, referencia)
    for item in cotacoes:
        anterior = anteriores.get((item["classe"], item["ticker"]))
        item["variacao_dia"] = (
            (item["preco"] / anterior - 1) * 100
            if anterior and anterior > 0 else Decimal("0"))
        item["fonte"] = FONTE_COTAHIST
    return ativos, cotacoes, ignorados


def importar_cotahist(sessao, conteudo, referencia, minimos, *, substituir=False):
    """Importa o COTAHIST como carga EOD rotulada, sem pisar outra fonte.

    Idempotente na mesma fonte: reimportar o mesmo pregão substitui só
    a carga COTAHIST dele. Carga existente de outra fonte (ex.:
    BRAPI_LIST) nunca é sobrescrita sem ``substituir=True`` explícito.
    Descritivos NÃO são registrados: o nome resumido de 12 letras do
    COTAHIST não pode virar o nome write-once do catálogo.
    """
    existente = sessao.execute(text(
        "SELECT fonte FROM mercado_cargas_eod WHERE data_referencia=:dia"),
        {"dia": referencia}).scalar()
    if existente and existente != FONTE_COTAHIST and not substituir:
        raise RuntimeError(
            f"já existe carga de {referencia} da fonte {existente}; "
            "COTAHIST não sobrescreve sem --substituir explícito")
    ativos, cotacoes, ignorados = preparar_cotahist(sessao, conteudo, referencia)
    contagens = verificar_cobertura(
        ativos, set(_universo_anterior(sessao, referencia)), minimos)
    resultado = _gravar_carga(
        sessao, ativos, cotacoes, referencia, FONTE_COTAHIST, contagens)
    resultado["ignorados"] = ignorados
    return resultado


def validar_janela_consulta(hoje, referencia):
    """A referência precisa ser um pregão recente; falha sem consumir cota."""
    if referencia > hoje or (hoje - referencia).days > 4:
        raise ValueError("consulta fora da janela recente de pregão")


def reservar_consulta(sessao, hoje, referencia):
    """Reserva UMA chamada autenticada à brapi, antes de ela sair.

    O contador registra chamadas autenticadas, não lotes: cada tentativa
    (inclusive retentativa após 429/5xx/rede) reserva de novo aqui, sob a
    mesma trava de concorrência, e nenhuma reserva é devolvida — um 429 ou
    uma falha de rede não prova que o provedor não contou a chamada, e uma
    falha posterior nas listas públicas não apaga a chamada já feita.
    Tetos atuais mantidos: duas chamadas autenticadas por dia e sessenta
    no mês (a tabela também trava tentativas entre 0 e 2).
    """
    validar_janela_consulta(hoje, referencia)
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
        sessao.rollback()
        raise RuntimeError("teto mensal interno da brapi atingido; conferir quota da conta")
    sessao.execute(text("INSERT INTO mercado_consultas_brapi (dia,tentativas) VALUES (:dia,0) ON CONFLICT DO NOTHING"),
                   {"dia": hoje})
    atual = sessao.execute(text("SELECT tentativas FROM mercado_consultas_brapi WHERE dia=:dia"),
                           {"dia": hoje}).scalar()
    if atual >= 2:
        sessao.rollback()
        raise RuntimeError("teto de duas chamadas autenticadas brapi por dia atingido")
    sessao.execute(text("UPDATE mercado_consultas_brapi SET tentativas=tentativas+1 WHERE dia=:dia"),
                   {"dia": hoje})
    sessao.commit()  # reserva definitiva: sem reembolso em falha do provedor


INDICES_FECHAMENTO = ("IFIX", "Ibovespa")
# Uma vela mais antiga que isso não é "o último pregão": o feed está
# desatualizado e não há o que importar a partir dele.
PRAZO_MAXIMO_VELA_DIAS = 7


def _dias_completos(registros, *, so_pregao=True):
    """Dias em que IFIX e Ibovespa têm vela com fechamento.

    Vela de feriado/fim de semana é preço repetido, não pregão: com
    ``so_pregao`` ela fica fora. Sem o filtro, serve para distinguir
    feed desatualizado (vela completa antiga) de feriado recente.
    """
    por_data = {}
    for item in registros or []:
        data_pregao = item.get("data_pregao")
        indice = item.get("indice")
        if (data_pregao is None or item.get("fechamento") is None
                or indice not in INDICES_FECHAMENTO):
            continue
        por_data.setdefault(data_pregao, set()).add(indice)
    return [dia for dia, indices in por_data.items()
            if set(INDICES_FECHAMENTO) <= indices
            and (eh_dia_pregao(dia) or not so_pregao)]


def _ultimo_dia_util(hoje):
    """Último pregão B3 antes de ``hoje`` (fim de semana e feriado fora).

    Fallback quando o Yahoo não responde: o calendário oficial
    (modules/calendario_pregao.py) sabe que 24-25/12 e 31/12 não têm
    negociação, então a referência recua para o pregão real.
    """
    return ultimo_pregao_antes(hoje)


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

    ``--data`` explícito sempre prevalece. Sem ele, a rodada automática
    se refere ao último pregão ANTERIOR ao dia civil em São Paulo (a mesma
    janela do ranking diário). O GitHub pode atrasar o cron das 02h até
    depois da abertura; velas de hoje do Yahoo não provam fechamento.
    Entre as velas anteriores, usa o último pregão confirmado por IFIX
    e Ibovespa. Sem velas anteriores, recua pelo calendário e a sentinela
    da Brapi ainda valida a data; velas anteriores com mais de 7 dias
    indicam feed desatualizado e não autorizam importação.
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
    brutos = _dias_completos(registros, so_pregao=False)
    anteriores = [dia for dia in brutos if dia < hoje]
    if not anteriores:
        # Uma vela intradiária de hoje não é evidência de fechamento.
        # Sem histórico no Yahoo, o calendário fornece a referência;
        # buscar_lote ainda exige a data exata na sentinela PETR4.
        if brutos and hoje not in brutos:
            return None  # somente datas futuras: feed incoerente
        return _ultimo_dia_util(hoje)
    if (agora.date() - max(anteriores)).days > PRAZO_MAXIMO_VELA_DIAS:
        return None
    completos = [dia for dia in _dias_completos(registros) if dia < hoje]
    if completos:
        return max(completos)
    # Só vela completa recente em feriado/fim de semana: o último
    # pregão real é o anterior a ela.
    return ultimo_pregao_antes(max(anteriores) + timedelta(days=1))


def carregar_cotacoes(sessao, referencia):
    linhas = sessao.execute(text("""
        SELECT classe,ticker,data_referencia AS data,fechamento AS preco,
               variacao_dia,volume_financeiro_estimado AS volume,fonte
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


def _medias_volume_recente(sessao, tickers):
    """Volume financeiro médio diário dos últimos pregões, por ticker.

    Uma consulta só, sobre os últimos JANELA_MEDIA_VOLUME_DIAS dias com
    carga em mercado_cotacoes_eod — o pregão de hoje já está gravado quando
    o importar registra os descritivos. Ticker sem linha no período não
    aparece no retorno: quem chama usa o volume do dia, que veio na lista
    da Brapi. Um ticker que faltou em algum pregão tem a média calculada
    só sobre os dias em que aparece.
    """
    linhas = sessao.execute(text(
        "SELECT ticker, volume_financeiro_estimado FROM mercado_cotacoes_eod "
        "WHERE classe IN ('ETF', 'BDR') AND data_referencia IN ("
        "SELECT DISTINCT data_referencia FROM mercado_cotacoes_eod "
        "ORDER BY data_referencia DESC LIMIT :janela)"),
        {"janela": JANELA_MEDIA_VOLUME_DIAS}).all()
    somas = {}
    for ticker, volume in linhas:
        if ticker not in tickers or volume is None:
            continue
        soma, dias = somas.get(ticker, (Decimal(0), 0))
        somas[ticker] = (soma + Decimal(str(volume)), dias + 1)
    return {ticker: soma / dias for ticker, (soma, dias) in somas.items()}


def _filtrar_etf_bdr_novos(sessao, itens):
    """Só deixa passar ETF/BDR novo que cumpre o piso de liquidez e preço.

    Para cada ticker novo: volume financeiro médio diário dos últimos 5
    pregões (mercado_cotacoes_eod, que já contém o pregão de hoje) >= piso
    da classe (R$ 10M ETF, R$ 20M BDR) E preço >= R$ 1,00. Ticker novo sem
    histórico no EOD usa o volume do dia, que veio na lista da Brapi.
    Linhas já cadastradas passam direto: o INSERT é ON CONFLICT DO NOTHING,
    então elas nunca seriam tocadas — o filtro só barra NOVOS registros e
    nunca apaga nem altera o que já está no catálogo (os 10+10 mantidos).
    """
    if not itens:
        return itens
    existentes = {linha[0] for linha in sessao.execute(
        text("SELECT ticker FROM instrumentos_internacionais")).all()}
    novos = [item for item in itens if item["ticker"] not in existentes]
    if not novos:
        return itens
    medias = _medias_volume_recente(
        sessao, {item["ticker"] for item in novos})
    pisos = {"ETF": Decimal(str(VOLUME_MINIMO_ETF)),
             "BDR": Decimal(str(VOLUME_MINIMO_BDR))}
    preco_minimo = Decimal(str(PRECO_MINIMO_INSTRUMENTO))
    aprovados = []
    for item in itens:
        if item["ticker"] in existentes:
            aprovados.append(item)
            continue
        volume_medio = medias.get(item["ticker"])
        if volume_medio is None:
            # Sem histórico no EOD: usa o volume do dia, da lista da Brapi.
            volume_medio = Decimal(str(item.get("volume") or 0))
        preco = Decimal(str(item.get("preco") or 0))
        if volume_medio >= pisos[item["classe"]] and preco >= preco_minimo:
            aprovados.append(item)
        else:
            print(f"⏭️ {item['ticker']} ({item['classe']}) fora do catálogo: "
                  f"volume médio R$ {volume_medio:,.0f} / preço R$ {preco}")
    return aprovados


def _registrar_descritivos_novos(sessao, cotacoes, fonte):
    """Grava os descritivos dos ativos novos nos catálogos (4 classes).

    Regra geral "escrever uma vez, só para ativo novo": o importar lê a
    lista completa da Brapi e costuma ser o primeiro a ver um ativo novo,
    então grava nome/setor/categoria/valor de mercado na primeira vez.
    INSERT ... ON CONFLICT DO NOTHING: linhas que já existem nunca são
    tocadas — nem o nome, nem setor, nem categoria. O país não vem na
    lista da Brapi e é completado depois pela coleta noturna (Yahoo),
    só para ETF/BDR.
    - ETF/BDR -> instrumentos_internacionais (migration 0034). Só entra
      ETF/BDR novo que passa no filtro de qualidade por liquidez
      (_filtrar_etf_bdr_novos): média de 5 pregões >= R$ 10M (ETF) ou
      R$ 20M (BDR) e preço >= R$ 1,00. Linhas já cadastradas não são
      afetadas pelo filtro.
    - ACAO/FII -> catalogo_acoes_fiis (migration 0035). Não há lugar
      adequado no `ativos` (exige CNPJ, que a lista não traz, e não tem
      colunas de nome/setor) nem na planilha (a noturna reescreve B/C
      todo dia a partir do Fundamentus). O Tipo do FII não entra aqui:
      ele não sai da lista Brapi.
    Cada catálogo é gravado na sua própria transação: a falha de um
    (ex.: migration ainda não aplicada) não impede o outro nem perde
    o fechamento já validado.
    """
    def _linhas(itens):
        return [{
            "ticker": item["ticker"], "classe": item["classe"],
            "nome": item.get("nome") or item["ticker"],
            "setor": item.get("setor"), "subsetor": item.get("subsetor"),
            "valor_mercado": (str(item["valor_mercado"])
                              if item.get("valor_mercado") is not None else None),
            "fonte": fonte,
        } for item in itens]

    catalogos = (
        ("instrumentos_internacionais", {"ETF", "BDR"},
         """INSERT INTO instrumentos_internacionais
                (ticker, tipo, nome, simbolo_yahoo_br, setor, subsetor,
                 valor_mercado, fonte_cadastro, ativo)
            VALUES (:ticker, :classe, :nome, :yahoo, :setor, :subsetor,
                    :valor_mercado, :fonte, TRUE)
            ON CONFLICT (ticker) DO NOTHING"""),
        ("catalogo_acoes_fiis", {"ACAO", "FII"},
         """INSERT INTO catalogo_acoes_fiis
                (ticker, classe, nome, setor, subsetor, valor_mercado,
                 fonte_cadastro)
            VALUES (:ticker, :classe, :nome, :setor, :subsetor,
                    :valor_mercado, :fonte)
            ON CONFLICT (ticker) DO NOTHING"""),
    )
    total = 0
    for tabela, classes, sql in catalogos:
        itens = [item for item in cotacoes if item["classe"] in classes]
        if not itens:
            continue
        try:
            if tabela == "instrumentos_internacionais":
                itens = _filtrar_etf_bdr_novos(sessao, itens)
                if not itens:
                    continue
            linhas = _linhas(itens)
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
        # Ação nova já entrou na fila de fundamentos ao ser inserida:
        # dispara a coleta na hora, sem esperar o trimestre. Se o
        # disparo falhar, a rodada diária de segurança recolhe.
        novas_acoes = [t["ticker"] for t in adicionados.get("adicionados", [])
                       if t.get("classe") == "ACAO"]
        if novas_acoes:
            try:
                from services.github_actions import disparar_fundamentos_novos

                ok, mensagem = disparar_fundamentos_novos()
                print(f"fundamentos_novos={novas_acoes} "
                      f"disparo={'ok' if ok else 'pendente'}: {mensagem}")
            except Exception as exc:
                print(f"disparo de fundamentos falhou: {exc}")
        # FII novo: dispara os informes mensais (dados financeiros) na
        # hora, sem esperar o dia 13. Documentos entram na descoberta
        # FNET seguinte (lê ativos) e o EOD já cobre todos em ativos.
        novos_fiis = [t["ticker"] for t in adicionados.get("adicionados", [])
                      if t.get("classe") == "FII"]
        if novos_fiis:
            try:
                from services.github_actions import disparar_informes_fiis

                ok, mensagem = disparar_informes_fiis()
                print(f"informes_fiis_novos={novos_fiis} "
                      f"disparo={'ok' if ok else 'pendente'}: {mensagem}")
            except Exception as exc:
                print(f"disparo de informes de FIIs falhou: {exc}")
    return {"eventos": len(eventos), "enviados": enviados,
            "triagem": triagem, "instrumentos": carga[1], "cotacoes": carga[2],
            "adicionados": adicionados}


def _completar_orfaos_importacao(referencia):
    """Completa snapshots EOD dos órfãos com a cotação recém-importada.

    A noturna das 19:15 grava a planilha (97/34); os órfãos de
    ``ativos`` fora dela (20 ações + RZTR11 em 15/12/2026) só ganham
    snapshot quando a cotação do pregão existe — ou seja, aqui, logo
    após a importação das 02:00. Best-effort: nunca derruba a
    importação nem o Radar; a próxima importação tenta de novo.
    """
    try:
        from modules.eod_snapshots import completar_orfaos_eod

        resultado = completar_orfaos_eod(referencia)
        print({"orfaos_eod_completados": resultado,
               "data": referencia.isoformat()})
    except Exception as exc:
        print(f"⚠️ Órfãos EOD não completados ({type(exc).__name__}); "
              "a próxima importação tenta de novo.")


def _ranking_ja_entregue(sessao, periodo, referencia):
    """True se o ranking do pregão já gerou entrega registrada.

    É o marcador de "já rodou" para a rodada automática não repetir
    ranking em feriado/duplicada. Evento gravado sem entrega (crash
    entre registrar e enviar) NÃO conta: a rodada repete e o ledger
    de entregas impede duplicação.
    """
    return bool(sessao.execute(text("""
        SELECT 1 FROM alertas_movimento_mercado a
        JOIN entregas_alertas_movimento e ON e.chave = a.chave
        WHERE a.periodo=:periodo AND a.data_referencia=:dia
        LIMIT 1"""), {"periodo": periodo, "dia": referencia}).scalar())


def decidir_ranking_automatico(sessao, periodo, hoje):
    """Referência do ranking automático, ou (None, status) sem pregão novo.

    A trava antiga era civil (carga com mais de 1-2 dias = falha) e
    derrubou o Radar no Natal: pregão de 23/12, diário de 25-26/12
    recusava por "desatualizado". A trava certa é de pregão: a carga
    precisa ser do último pregão antes de hoje. Carga mais antiga que
    isso é importação faltando (falha de verdade); carga do último
    pregão com ranking já entregue é "sem pregão novo" (saída limpa,
    sem alerta duplicado).
    """
    esperado = ultimo_pregao_antes(hoje)
    referencia = sessao.execute(text(
        "SELECT MAX(data_referencia) FROM mercado_cargas_eod")).scalar()
    if referencia is not None and isinstance(referencia, str):
        referencia = date.fromisoformat(referencia)
    if referencia is None or referencia < esperado:
        raise RuntimeError(
            f"fechamento do pregão {esperado} indisponível "
            f"(última carga: {referencia}); importação faltando")
    if _ranking_ja_entregue(sessao, periodo, referencia):
        return None, {"status": "sem_pregao_novo",
                      "data": referencia.isoformat(),
                      "motivo": motivo_sem_pregao(hoje) or "ranking já gerado"}
    return referencia, None


def destino_administrativo():
    """Usa a configuração existente do bot quando o secret do Actions falta."""
    from config import TELEGRAM_ADMIN_ID
    return os.environ.get("TELEGRAM_ADMIN_ID", "").strip() or TELEGRAM_ADMIN_ID


def _minimos():
    minimos = {c: int(os.environ.get(f"MARKET_MIN_{c}") or n)
               for c, n in (("ACAO", 300), ("FII", 250), ("ETF", 150), ("BDR", 500))}
    if any(n < 1 for n in minimos.values()):
        raise RuntimeError("mínimos por classe precisam ser configurados")
    return minimos


def simular_ranking_cotahist(sessao, conteudo, referencia, minimos=None):
    """Dry-run da recuperação: parse + ranking diário, sem gravar/enviar."""
    ativos, cotacoes, ignorados = preparar_cotahist(sessao, conteudo, referencia)
    contagens = verificar_cobertura(
        ativos, set(_universo_anterior(sessao, referencia)),
        minimos or _minimos())
    _, historico = carregar_cotacoes(sessao, referencia)
    config = obter_configuracao_alertas(sessao)
    eventos = calcular_ranking(
        cotacoes, historico, config, "diario", referencia,
        volume_minimo=Decimal(str(config["global"]["min_volume"])),
        negocios_minimos=0,  # mesmo critério do ranking gravado hoje
        preco_minimo=Decimal(str(config["global"]["min_price"])),
        top_n=None)
    return {"data": referencia.isoformat(), "fonte": FONTE_COTAHIST,
            "instrumentos": contagens, "cotacoes": len(cotacoes),
            "ignorados": ignorados, "eventos": len(eventos),
            "ranking": [{"classe": e["classe"], "ticker": e["ticker"],
                         "variacao": str(e["variacao"]),
                         "preco_anterior": str(e["preco_anterior"]),
                         "preco_atual": str(e["preco_atual"])}
                        for e in eventos]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--modo",
                        choices=("importar", "importar-cotahist", "diario", "semanal"),
                        required=True)
    parser.add_argument("--data", type=date.fromisoformat)
    parser.add_argument("--arquivo", help="COTAHIST .ZIP ou .TXT baixado manualmente")
    parser.add_argument("--substituir", action="store_true",
                        help="COTAHIST pode substituir carga de outra fonte do dia")
    parser.add_argument("--dry-run", action="store_true",
                        help="COTAHIST: só simula importação e ranking, sem gravar/enviar")
    args = parser.parse_args()
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    if args.data and not eh_dia_pregao(args.data):
        # Data explícita em feriado/fim de semana: não há pregão para
        # importar nem ranking para gerar. Saída limpa com aviso, sem
        # gravar carga falsa nem falhar o job.
        print({"data": args.data.isoformat(), "status": "sem_pregao_novo",
               "motivo": motivo_sem_pregao(args.data)})
        return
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
                # Mesmo já importada, completa órfãos pendentes: é o
                # caminho de cura quando uma importação anterior gravou
                # as cotações mas a completude falhou.
                _completar_orfaos_importacao(referencia)
                return
            # Sem chamada autenticada (cota mensal esgotada em 2026-12-17):
            # o lote usa só a lista pública + sentinela PETR4. O contador
            # reservar_consulta segue existindo para chamadas autenticadas
            # fora do Radar, com os tetos 2/dia e 60/mês.
            validar_janela_consulta(hoje, referencia)
            ativos, cotacoes = buscar_lote(referencia)
            print(importar(sessao, ativos, cotacoes, referencia, "BRAPI_LIST", _minimos()))
            _completar_orfaos_importacao(referencia)
        elif args.modo == "importar-cotahist":
            # Recuperação manual (PR 1): arquivo baixado uma vez pelo
            # operador, sem download automatizado e sem janela recente —
            # recuperar pregão antigo é exatamente o caso de uso. A data
            # dentro do arquivo é conferida no parser.
            if not args.data or not args.arquivo:
                raise RuntimeError("importar-cotahist exige --data e --arquivo")
            with open(args.arquivo, "rb") as arquivo:
                conteudo = arquivo.read()
            if args.dry_run:
                print(simular_ranking_cotahist(sessao, conteudo, referencia))
            else:
                print(importar_cotahist(sessao, conteudo, referencia, _minimos(),
                                        substituir=args.substituir))
                _completar_orfaos_importacao(referencia)
        else:
            if not args.data:
                referencia, sem_pregao = decidir_ranking_automatico(
                    sessao, args.modo, hoje)
                if sem_pregao:
                    print(sem_pregao)
                    return
            # --data explícita é reprocesso/recuperação intencional do
            # operador (ex.: Radar de 16/12 recuperado via COTAHIST):
            # a trava de frescor só vale para a rodada automática. A
            # entrega continua deduplicada pelo ledger de entregas.
            from services.entrega_movimentos import enviar_telegram
            print(executar_ranking(sessao, args.modo, referencia, enviar=enviar_telegram,
                                  destino=destino_administrativo()))
    finally:
        sessao.close()


if __name__ == "__main__":
    main()
