"""Atualização cíclica, silenciosa e limitada de ativos da planilha.

Não envia Telegram ou cria alertas de mercado. O estado na aba Controle_Robo
só avança depois que as respectivas células de dados foram gravadas.
"""
from __future__ import annotations

import argparse
import datetime
import time

import pytz

import config
from modules.identidade_fiis import ticker_vigente_fii, tickers_fiis_vigentes
from modules.lotes_atualizacao import (
    atualizar_pendentes,
    distribuir_limite,
    normalizar_tickers,
    selecionar_com_retentativas,
)
from modules.resiliencia_planilha import (
    executar_com_retentativa,
    executar_gravacao_com_retentativa,
)
from modules.scraper_acoes import rodar_garimpo_acoes
from modules.scraper_fiis import rodar_garimpo_fiis
from modules.utils import conectar_gspread


CHAVE_ESTADO = "atualizacao_ciclica_v1"
ABA_CONTROLE = "Controle_Robo"
CABECALHO_CONTROLE = [
    "chave",
    "cursor_acoes",
    "cursor_fiis",
    "pendentes_acoes",
    "pendentes_fiis",
    "atualizado_em",
]


def _tickers(linhas):
    return [str(linha[0]).strip().upper() for linha in linhas[1:] if linha and str(linha[0]).strip()]


def _controle(planilha, sleep=time.sleep, prazo_monotonic=None,
              clock=time.monotonic):
    try:
        aba = executar_com_retentativa(
            lambda: planilha.worksheet(ABA_CONTROLE),
            f"Abertura da aba {ABA_CONTROLE}",
            sleep=sleep, prazo_monotonic=prazo_monotonic, clock=clock,
        )
    except Exception as exc:
        # Só cria a aba quando ela realmente não existe: um
        # RemoteDisconnected transitório (já retentado acima) ou um
        # erro de permissão não podem virar tentativa de criar uma
        # Controle_Robo duplicada nem mascarar a causa.
        if exc.__class__.__name__ != "WorksheetNotFound":
            raise
        aba = planilha.add_worksheet(title=ABA_CONTROLE, rows=10, cols=6)
        aba.append_row(CABECALHO_CONTROLE)

    valores = executar_com_retentativa(
        aba.get_all_values,
        f"Leitura da aba {ABA_CONTROLE}",
        sleep=sleep, prazo_monotonic=prazo_monotonic, clock=clock,
    )
    if not valores:
        aba.append_row(CABECALHO_CONTROLE)
        valores = [CABECALHO_CONTROLE]
    elif len(valores[0]) < len(CABECALHO_CONTROLE):
        aba.update("A1:F1", [CABECALHO_CONTROLE])

    for indice, linha in enumerate(valores[1:], start=2):
        if linha and linha[0] == CHAVE_ESTADO:
            return aba, indice, linha + [""] * (6 - len(linha))

    aba.append_row([CHAVE_ESTADO, "0", "0", "", "", ""])
    return aba, len(valores) + 1, [CHAVE_ESTADO, "0", "0", "", "", ""]


def _inteiro(valor):
    try:
        return max(0, int(valor))
    except (TypeError, ValueError):
        return 0


def _lista(valor):
    return normalizar_tickers(str(valor or "").split(","))


def _texto_lista(valores):
    return ",".join(normalizar_tickers(valores))


def _gravar_estado(aba, linha, cursor_acoes, cursor_fiis, pendentes_acoes, pendentes_fiis, agora_sp, sleep=time.sleep):
    valores = [[
        str(cursor_acoes),
        str(cursor_fiis),
        _texto_lista(pendentes_acoes),
        _texto_lista(pendentes_fiis),
        agora_sp,
    ]]
    return executar_gravacao_com_retentativa(
        lambda: aba.update(valores, f"B{linha}:F{linha}"),
        "Estado do ciclo", sleep=sleep,
    )


def _persistir_lote(aba, atualizacoes, tipo, sleep=time.sleep):
    if not atualizacoes:
        print(f"Lote {tipo}: sem dados válidos; estado preservado para nova tentativa.")
        return False
    if not executar_gravacao_com_retentativa(
        lambda: aba.batch_update(atualizacoes), f"Lote {tipo}", sleep=sleep
    ):
        print(f"Lote {tipo}: gravação não confirmada; fila preservada para a próxima execução.")
        return False
    print(f"Lote {tipo}: {len(atualizacoes)} células gravadas.")
    return True


def executar(limite_total=30, orcamento_segundos=540, pausa_segundos=2.0, planilha=None, clock=time.monotonic, sleep=time.sleep, ticker=None):
    if not 1 <= limite_total <= 30:
        raise ValueError("limite_total_invalido")
    if not 60 <= orcamento_segundos <= 540:
        raise ValueError("orcamento_invalido")
    if not 0 <= pausa_segundos <= 10:
        raise ValueError("pausa_invalida")

    inicio = clock()
    prazo = inicio + orcamento_segundos
    if planilha is None:
        gc = conectar_gspread()
        planilha = gc.open_by_url(config.SPREADSHEET_URL)

    # Leituras que abrem cada ciclo da noturna: sem retentativa, um
    # RemoteDisconnected aqui derrubava o ciclo inteiro (17/12/2026,
    # ciclo 2/8) mesmo com a planilha saudável segundos depois. O
    # prazo do lote limita as esperas (2s/4s/8s no máximo).
    aba_acoes = executar_com_retentativa(
        lambda: planilha.worksheet("BD_Acoes"),
        "Abertura da aba BD_Acoes",
        sleep=sleep, prazo_monotonic=prazo, clock=clock,
    )
    aba_fiis = executar_com_retentativa(
        lambda: planilha.worksheet("BD_FIIs"),
        "Abertura da aba BD_FIIs",
        sleep=sleep, prazo_monotonic=prazo, clock=clock,
    )
    acoes = _tickers(executar_com_retentativa(
        aba_acoes.get_all_values, "Leitura da aba BD_Acoes",
        sleep=sleep, prazo_monotonic=prazo, clock=clock,
    ))
    fiis = _tickers(executar_com_retentativa(
        aba_fiis.get_all_values, "Leitura da aba BD_FIIs",
        sleep=sleep, prazo_monotonic=prazo, clock=clock,
    ))
    fiis = tickers_fiis_vigentes(fiis)
    controle, linha_estado, estado = _controle(
        planilha, sleep=sleep, prazo_monotonic=prazo, clock=clock,
    )

    cursor_acoes = _inteiro(estado[1])
    cursor_fiis = _inteiro(estado[2])
    pendentes_acoes = _lista(estado[3])
    pendentes_fiis = tickers_fiis_vigentes(_lista(estado[4]))
    ticker_isolado = str(ticker or "").strip().upper()
    if ticker_isolado not in acoes:
        ticker_isolado = ticker_vigente_fii(ticker_isolado)
    if ticker_isolado:
        if ticker_isolado in acoes:
            lote_acoes, lote_fiis = [ticker_isolado], []
        elif ticker_isolado in fiis:
            lote_acoes, lote_fiis = [], [ticker_isolado]
        else:
            raise ValueError(f"ticker_nao_encontrado:{ticker_isolado}")
        proximo_acoes, proximo_fiis = cursor_acoes, cursor_fiis
    else:
        limite_acoes, limite_fiis = distribuir_limite(limite_total, len(acoes), len(fiis))
        lote_acoes, proximo_acoes, pendentes_acoes = selecionar_com_retentativas(
            acoes, cursor_acoes, limite_acoes, pendentes_acoes
        )
        lote_fiis, proximo_fiis, pendentes_fiis = selecionar_com_retentativas(
            fiis, cursor_fiis, limite_fiis, pendentes_fiis
        )

    # Orçamento por fase: FIIs e ações dividem o ciclo, e nenhuma fase pode
    # consumir o tempo da outra. Antes, um único prazo era compartilhado: a
    # varredura de FIIs (lenta, com yfinance) estourava os 180s sozinha e a
    # fase de ações desistia no primeiro ticker sem tentar nenhuma ação — foi
    # o que travou a noturna de 08/12 (0 ações tentadas em 5 ciclos).
    total_lote = len(lote_acoes) + len(lote_fiis)
    if total_lote and lote_fiis:
        prazo_fiis = inicio + orcamento_segundos * len(lote_fiis) / total_lote
    else:
        prazo_fiis = prazo

    # O ciclo roda no GitHub Actions; este registro persistente é o elo que
    # faltava para a Central provar o lote noturno, mesmo sem Telegram.
    try:
        from services.historico_operacional import iniciar_evento, concluir_evento, registrar_resultado
        evento_id = iniciar_evento("ATUALIZACAO_CICLICA", origem="GITHUB_ACTIONS", ticker=ticker_isolado or None,
                                  mensagem="Ciclo automático de atualização iniciado.",
                                  detalhes={"acoes_selecionadas": lote_acoes, "fiis_selecionados": lote_fiis,
                                            "limite": limite_total, "orcamento_segundos": orcamento_segundos})
    except Exception:
        evento_id = None
    try:
        fuso = pytz.timezone("America/Sao_Paulo")
        agora_dt = datetime.datetime.now(fuso)
        agora_sp = agora_dt.strftime("%d/%m %H:%M")
        print(
            f"Atualização cíclica: teto={limite_total}; "
            f"ticker={ticker_isolado or 'lote'}; "
            f"ações={len(lote_acoes)}; FIIs={len(lote_fiis)}; "
            f"orçamento={orcamento_segundos}s."
        )

        inicio_fiis = clock()
        atualizacoes_fiis, digest_fiis, destino_fiis = rodar_garimpo_fiis(
            planilha, agora_dt, agora_sp, fuso,
            tickers_lote=lote_fiis,
            pausa_entre_ativos=pausa_segundos,
            prazo_monotonic=prazo_fiis,
            clock=clock,
            sleep=sleep,
        )
        duracao_fiis = round(clock() - inicio_fiis, 3)
        sucesso_fiis = _persistir_lote(destino_fiis, atualizacoes_fiis, "FIIs", sleep=sleep)
        if sucesso_fiis:
            tentados = digest_fiis.get("tentados") or []
            pendentes_fiis = atualizar_pendentes(
                pendentes_fiis, tentados, digest_fiis.get("falhas") or []
            )
            if len(tentados) == len(lote_fiis):
                cursor_fiis = proximo_fiis
            _gravar_estado(
                controle, linha_estado, cursor_acoes, cursor_fiis,
                pendentes_acoes, pendentes_fiis, agora_sp, sleep=sleep,
            )

        inicio_acoes = clock()
        atualizacoes_acoes, digest_acoes, destino_acoes = rodar_garimpo_acoes(
            planilha, agora_dt, agora_sp, fuso,
            tickers_lote=lote_acoes,
            pausa_entre_ativos=pausa_segundos,
            prazo_monotonic=prazo,
            clock=clock,
            sleep=sleep,
        )
        duracao_acoes = round(clock() - inicio_acoes, 3)
        sucesso_acoes = _persistir_lote(destino_acoes, atualizacoes_acoes, "ações", sleep=sleep)
        if sucesso_acoes:
            tentados = digest_acoes.get("tentados") or []
            pendentes_acoes = atualizar_pendentes(
                pendentes_acoes, tentados, digest_acoes.get("falhas") or []
            )
            if len(tentados) == len(lote_acoes):
                cursor_acoes = proximo_acoes
            _gravar_estado(
                controle, linha_estado, cursor_acoes, cursor_fiis,
                pendentes_acoes, pendentes_fiis, agora_sp, sleep=sleep,
            )

        saida = {
            "limite_total": limite_total,
            "ticker": ticker_isolado or None,
            "acoes_solicitadas": len(lote_acoes),
            "fiis_solicitados": len(lote_fiis),
            "acoes_avancaram": sucesso_acoes,
            "fiis_avancaram": sucesso_fiis,
            "duracao_segundos": round(clock() - inicio, 3),
            "duracao_fiis_segundos": duracao_fiis,
            "duracao_acoes_segundos": duracao_acoes,
            "orcamento_segundos": orcamento_segundos,
        }
        saida["acoes"] = {"tentados": digest_acoes.get("tentados") or [], "falhas": digest_acoes.get("falhas") or [], "gravacoes": len(atualizacoes_acoes)}
        saida["fiis"] = {"tentados": digest_fiis.get("tentados") or [], "falhas": digest_fiis.get("falhas") or [], "gravacoes": len(atualizacoes_fiis)}
        from services.resultados_operacionais import FALHOU, classificar_resultado
        tentados = len(saida["acoes"]["tentados"]) + len(saida["fiis"]["tentados"])
        falhas = len(saida["acoes"]["falhas"]) + len(saida["fiis"]["falhas"])
        # Persistência pendente é uma falha de cobertura, mesmo que a consulta da
        # fonte tenha respondido. Não marca uma atualização isolada como completa.
        if lote_acoes and not sucesso_acoes:
            falhas += 1
        if lote_fiis and not sucesso_fiis:
            falhas += 1
        saida["status"] = classificar_resultado(
            processados=max(0, tentados - falhas), falhas=falhas,
        )
        if evento_id:
            registrar_resultado(evento_id, saida)
            concluir_evento(
                evento_id, sucesso=saida["status"] != FALHOU, status=saida["status"],
                mensagem=(f"Ciclo {saida['status'].lower()}: "
                          f"{len(saida['acoes']['tentados'])} ações e "
                          f"{len(saida['fiis']['tentados'])} FIIs tentados."),
            )
    except Exception as exc:
        if evento_id:
            concluir_evento(evento_id, sucesso=False, mensagem="Ciclo interrompido",
                            erro=type(exc).__name__)
        raise
    return saida


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limite-total", type=int, default=30)
    parser.add_argument("--orcamento-segundos", type=int, default=540)
    parser.add_argument("--pausa-segundos", type=float, default=2.0)
    parser.add_argument("--ticker", default="")
    parser.add_argument("--arquivo-resultado")
    args = parser.parse_args()
    resultado = executar(args.limite_total, args.orcamento_segundos, args.pausa_segundos, ticker=args.ticker)
    if args.arquivo_resultado:
        with open(args.arquivo_resultado, "a", encoding="utf-8") as arquivo:
            arquivo.write(f"status={resultado['status']}\n")
    print(resultado)
    if resultado["status"] == "FALHOU":
        raise SystemExit("atualizacao_isolada_sem_sucesso")


if __name__ == "__main__":
    main()
