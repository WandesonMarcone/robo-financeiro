"""Contingência idempotente para fechamento EOD após a coleta principal."""
from __future__ import annotations

from datetime import date, datetime, time
import re
import time as _time
from zoneinfo import ZoneInfo

import config
from modules.calendario_pregao import eh_dia_pregao, motivo_sem_pregao
from modules.eod_snapshots import tentar_persistir_eod
from modules.identidade_fiis import ticker_vigente_fii
from modules.resiliencia_planilha import executar_com_retentativa
from modules.utils import buscar_indices_b3_ohlc, conectar_gspread
from pipeline_dados.repositorio_indices import persistir_indices_diarios
from pipeline_dados.repositorio_snapshots import auditar_cobertura_snapshots


INDICES_FECHAMENTO = ("IFIX", "Ibovespa")
# Uma vela mais antiga que isso não é "o último pregão": o feed está
# desatualizado (feriado prolongado, fonte fora do ar) e não há o que persistir.
PRAZO_MAXIMO_VELA_DIAS = 7


def _data_carimbo(match, ano):
    """Converte o carimbo ``OK dd/mm hh:mm`` em data, sem o ano na fonte."""
    dia, mes, _, _ = (int(parte) for parte in match.groups())
    try:
        return date(ano, mes, dia)
    except ValueError:
        return None


def validar_frescor_planilha(planilha, dia, dia_limite=None, sleep=_time.sleep):
    """Exige maioria de ativos com coleta para o pregão de referência.

    Aceita carimbos com data entre o dia do pregão (``dia``) e o dia da
    execução (``dia_limite``): o ciclo noturno pode terminar depois da
    meia-noite, então o carimbo pode trazer a data civil seguinte à do
    pregão. A hora do carimbo não importa mais.
    """
    dia_limite = dia_limite or dia
    for aba_nome, coluna in (("BD_Acoes", 32), ("BD_FIIs", 17)):
        aba = executar_com_retentativa(
            lambda nome=aba_nome: planilha.worksheet(nome),
            f"Abertura da aba {aba_nome}", sleep=sleep,
        )
        linhas = executar_com_retentativa(
            aba.get_all_values, f"Leitura da aba {aba_nome}", sleep=sleep,
        )[1:]
        ativos = [linha for linha in linhas if linha and
                  re.fullmatch(r"[A-Z0-9]{4,10}", str(linha[0]).strip().upper())]
        esperados = len(ativos)
        if aba_nome == "BD_FIIs":
            # A referência é o pregão, não a data civil do workflow. A
            # linha histórica não duplica o denominador nem prova o sucessor.
            codigos = {ticker_vigente_fii(linha[0], dia) for linha in ativos}
            por_codigo = {}
            for linha in ativos:
                ticker = str(linha[0]).strip().upper()
                if ticker_vigente_fii(ticker, dia) == ticker:
                    por_codigo.setdefault(ticker, linha)
            ativos = list(por_codigo.values())
            esperados = len(codigos)
        if not esperados:
            raise RuntimeError(f"{aba_nome}: sem ativos cadastrados")
        recentes = 0
        for linha in ativos:
            carimbo = str(linha[coluna]).strip() if len(linha) > coluna else ""
            match = re.fullmatch(r"OK\s+(\d{2})/(\d{2})\s+(\d{2}):(\d{2})", carimbo)
            if not match:
                continue
            data_carimbo = _data_carimbo(match, dia.year)
            # Um carimbo de dezembro lido em janeiro pertence ao ano anterior.
            if (data_carimbo and data_carimbo > dia_limite
                    and data_carimbo.month == 12 and dia_limite.month == 1):
                data_carimbo = data_carimbo.replace(year=dia.year - 1)
            if data_carimbo and dia <= data_carimbo <= dia_limite:
                recentes += 1
        if recentes / esperados < 0.6:
            raise RuntimeError(
                f"{aba_nome}: somente {recentes}/{esperados} ativos "
                "com atualização intradiária; snapshot omitido"
            )


def _data_referencia_pregao(registros, agora):
    """Data do último pregão confirmado pelos dois índices, ou None.

    A referência é o maior dia em que IFIX e Ibovespa têm vela com
    fechamento. Uma run atrasada que começa no sábado usa a vela de sexta,
    em vez de exigir vela no dia civil corrente.
    """
    por_data = {}
    for item in registros or []:
        data_pregao = item.get("data_pregao")
        indice = item.get("indice")
        if (data_pregao is None or item.get("fechamento") is None
                or indice not in INDICES_FECHAMENTO):
            continue
        por_data.setdefault(data_pregao, set()).add(indice)
    # Vela datada de feriado/fim de semana é preço repetido da fonte,
    # não pregão (24-25/12/2026): só dia com negociação confirma
    # fechamento, e a referência recua para o último pregão real.
    completas = [dia for dia, indices in por_data.items()
                 if set(INDICES_FECHAMENTO) <= indices
                 and eh_dia_pregao(dia)]
    if not completas:
        return None
    referencia = max(completas)
    if (agora.date() - referencia).days > PRAZO_MAXIMO_VELA_DIAS:
        return None
    return referencia


def executar(agora=None, buscar_indices=None, abrir_planilha=None,
             salvar_snapshots=None, salvar_indices=None, validar_planilha=None,
             auditar_cobertura=None):
    """Grava o fechamento do último pregão confirmado pelos índices."""
    agora = agora or datetime.now(ZoneInfo("America/Sao_Paulo"))
    buscar_indices = buscar_indices or buscar_indices_b3_ohlc
    salvar_snapshots = salvar_snapshots or tentar_persistir_eod
    salvar_indices = salvar_indices or persistir_indices_diarios
    auditar_cobertura = auditar_cobertura or auditar_cobertura_snapshots
    registros = buscar_indices()
    referencia = _data_referencia_pregao(registros, agora)
    if referencia is not None and not eh_dia_pregao(referencia):
        # Vela datada de feriado/fim de semana é preço repetido da fonte,
        # não pregão: não gravar snapshot nem índice com essa data.
        print(f"Sem pregão novo: vela de {referencia} cai em "
              f"{motivo_sem_pregao(referencia)}; nada a gravar.")
        return {"status": "sem_pregao_novo",
                "data_referencia": referencia.isoformat()}
    if referencia is None:
        hoje = agora.date()
        presentes_hoje = {item.get("indice") for item in registros or []
                          if item.get("data_pregao") == hoje
                          and item.get("fechamento") is not None}
        if presentes_hoje:
            faltando = set(INDICES_FECHAMENTO) - presentes_hoje
            raise RuntimeError("Fechamento incompleto: " + ", ".join(sorted(faltando)))
        print("Fechamento ainda não confirmado no Yahoo para esta data; sem gravação.")
        return {"status": "sem_pregao_confirmado"}
    por_indice = {item.get("indice"): item for item in registros or []
                  if item.get("data_pregao") == referencia
                  and item.get("fechamento") is not None}

    if not eh_dia_pregao(agora.date()) and referencia < agora.date():
        # Feriado/fim de semana com a referência no último pregão: se o
        # fechamento dele já está persistido, não há nada a gravar — e
        # validar o frescor da planilha aqui só gera o aviso falso
        # "EOD não persistido" (01/01/2027 00:54 e 19:29: carimbos já
        # eram do feriado/ano novo, snapshot corretamente omitido).
        # Se ainda falta snapshot de verdade (rodada atrasada de
        # sábado), segue o caminho normal e persiste o pregão.
        cobertura = auditar_cobertura(referencia)
        faltantes = cobertura.get("faltantes", {})
        aguardando = cobertura.get("faltantes_sem_cotacao_na_data", {})
        reais = [t for classe in ("acoes", "fiis")
                 for t in faltantes.get(classe, [])
                 if t not in aguardando.get(classe, [])]
        if cobertura.get("completa") or not reais:
            print(f"Sem pregão novo ({motivo_sem_pregao(agora.date())}); "
                  f"EOD de {referencia} já persistido, nada a gravar.")
            return {"status": "sem_pregao_novo",
                    "data_referencia": referencia.isoformat(),
                    "cobertura": cobertura}

    if abrir_planilha is None:
        abrir_planilha = lambda: conectar_gspread().open_by_url(config.SPREADSHEET_URL)
    planilha = abrir_planilha()
    (validar_planilha or validar_frescor_planilha)(planilha, referencia, agora.date())
    # Ancorar o instante no pregão de referência (20h): a janela de
    # pós-fechamento dos snapshots usa dia da semana e hora, e uma run de
    # sábado 00h39 cairia fora dela se recebesse a data civil corrente.
    momento_pregao = datetime.combine(
        referencia, time(20, 0), tzinfo=ZoneInfo("America/Sao_Paulo"))
    resumo = salvar_snapshots(planilha, momento_pregao)
    if not resumo or not resumo.get("acoes_gravadas") or not resumo.get("fiis_gravados"):
        raise RuntimeError("Fechamento incompleto de ações ou FIIs; confira Sheets e Neon")
    for indice in INDICES_FECHAMENTO:
        salvar_indices([por_indice[indice]], referencia)
    if resumo.get("omitidos_sem_ativo") or resumo.get("omitidos_sem_dados"):
        raise RuntimeError(
            "Fechamento parcial: "
            f"sem cadastro={resumo.get('tickers_sem_ativo', {})}; "
            f"sem indicadores={resumo.get('tickers_sem_dados', {})}"
        )

    # Só considerar o EOD completo quando cada ativo ativo do catálogo tiver
    # snapshot na mesma data. Isso detecta catálogo e Sheets divergentes.
    cobertura = auditar_cobertura(referencia)
    if not cobertura.get("completa"):
        faltantes = cobertura.get("faltantes", {})
        aguardando = cobertura.get("faltantes_sem_cotacao_na_data", {})
        reais = {
            classe: [t for t in faltantes.get(classe, [])
                     if t not in aguardando.get(classe, [])]
            for classe in ("acoes", "fiis")
        }
        if not reais["acoes"] and not reais["fiis"]:
            # Só faltam órfãos fora da planilha cuja cotação do pregão
            # ainda não foi importada (importação das 02:00 do dia
            # seguinte completa os snapshots). Avisar "falha" toda
            # noite por isso era ruído: o fechamento da planilha está
            # gravado e a completude tem dono e horário.
            print(
                f"EOD {referencia}: ações={resumo.get('acoes_gravadas', 0)}, "
                f"FIIs={resumo.get('fiis_gravados', 0)}, índices=2; "
                "aguardando importação das 02:00 para completar órfãos: "
                f"ações={aguardando.get('acoes', [])}; "
                f"FIIs={aguardando.get('fiis', [])}."
            )
            return {"status": "gravado_aguardando_importacao",
                    "resumo": resumo, "indices": 2,
                    "cobertura": cobertura,
                    "data_referencia": referencia.isoformat()}
        faltantes = cobertura.get("faltantes", {})
        raise RuntimeError(
            "Cobertura EOD divergente: "
            f"ações={cobertura.get('gravados', {}).get('acoes', 0)}/"
            f"{cobertura.get('esperados', {}).get('acoes', 0)} "
            f"faltando={faltantes.get('acoes', [])}; "
            f"FIIs={cobertura.get('gravados', {}).get('fiis', 0)}/"
            f"{cobertura.get('esperados', {}).get('fiis', 0)} "
            f"faltando={faltantes.get('fiis', [])}"
        )
    print(f"EOD {referencia}: ações={resumo.get('acoes_gravadas', 0)}, "
          f"FIIs={resumo.get('fiis_gravados', 0)}, índices=2.")
    return {"status": "gravado", "resumo": resumo, "indices": 2,
            "cobertura": cobertura, "data_referencia": referencia.isoformat()}


def codigo_saida(resultado, agora):
    """0 = saída limpa; 1 = falha de verdade (job vermelho + aviso).

    Sem pregão novo não é falha: feriado/fim de semana à noite e
    rodada duplicada pré-abertura saem limpos com aviso. Em dia de
    pregão à noite, fechamento não confirmado continua falha.
    """
    if resultado["status"] in ("gravado", "gravado_aguardando_importacao",
                               "sem_pregao_novo"):
        return 0
    if resultado["status"] == "sem_pregao_confirmado":
        if not eh_dia_pregao(agora.date()):
            print(f"Sem pregão novo ({motivo_sem_pregao(agora.date())}); "
                  "nada a gravar.")
            return 0
        if agora.hour < 10:
            print("Pré-abertura: sem pregão novo para confirmar; "
                  "nada a gravar.")
            return 0
    return 1


if __name__ == "__main__":
    resultado = executar()
    agora = datetime.now(ZoneInfo("America/Sao_Paulo"))
    if codigo_saida(resultado, agora) == 0:
        raise SystemExit(0)
    raise SystemExit("Fechamento ainda não confirmado; snapshots não gravados")
