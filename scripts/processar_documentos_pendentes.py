"""Executa lotes seguros, auditáveis e classificáveis da fila documental."""

from datetime import date, datetime, timedelta
import argparse
import time
from services.fila_documental import drenar
from services.datas_documentais import agora, hoje
import logging

from sqlalchemy import func, or_

from atualizador_documentos import (
    SessionDB,
    reclassificar_apresentacoes_resultados_acoes,
    rotina_processar_acoes,
    rotina_processar_pendentes,
    rotina_retry_erros_documentos,
)
from pipeline_dados.banco_dados import DocumentosQualitativos
from services.historico_operacional import concluir_evento, iniciar_evento, registrar_resultado
from services.resultados_operacionais import FALHOU, classificar_resultado
from services.taxonomia_fiis_automatica import corrigir_taxonomia_fiis

logger = logging.getLogger(__name__)

LIMITE_POR_CLASSE = 20


def arquivar_fora_da_janela(referencia=None, session=None):
    """Retira da fila ativa o histórico anterior ao escopo atual do projeto."""
    referencia = referencia or hoje()
    janela = func.coalesce(DocumentosQualitativos.data_entrega, DocumentosQualitativos.data_publicacao)
    if isinstance(referencia, datetime):
        referencia = referencia.date()
    propria = session is None
    session = session or SessionDB()
    try:
        from services.configuracoes_sistema import obter_janela_documentos_dias
        # Item 40: dias por classe, como configurado no painel da
        # Central — nunca a janela global escondida (sem tela), que
        # arquivaria pendentes dentro da janela escolhida por classe.
        inicio_fiis = referencia - timedelta(
            days=obter_janela_documentos_dias(session, "FII"))
        inicio_acoes = referencia - timedelta(
            days=obter_janela_documentos_dias(session, "ACAO"))
        fiis = session.query(DocumentosQualitativos).filter(
            DocumentosQualitativos.status_processamento == "PENDENTE",
            # A busca histórica de gerenciais foi explicitamente autorizada.
            # Ela guarda a entrega oficial no assunto e não pode ser descartada
            # pela data de competência anterior ao reinício de dezembro.
            ~(
                (DocumentosQualitativos.tipo_documento == "Relatorio Gerencial")
                & func.coalesce(DocumentosQualitativos.assunto, "").like(
                    "%BACKFILL_GERENCIAL_ENTREGA:%"
                )
            ),
            or_(
                janela.is_(None),
                janela < inicio_fiis,
                janela > referencia,
            ),
        ).update(
            {DocumentosQualitativos.status_processamento: "FORA_JANELA"},
            synchronize_session=False,
        )
        acoes = session.query(DocumentosQualitativos).filter(
            DocumentosQualitativos.status_processamento == "PENDENTE_ACAO",
            or_(
                janela.is_(None),
                janela < inicio_acoes,
                janela > referencia,
            ),
        ).update(
            {DocumentosQualitativos.status_processamento: "FORA_JANELA"},
            synchronize_session=False,
        )
        session.commit()
        return {
            "fiis": int(fiis or 0),
            "acoes": int(acoes or 0),
            "inicio_fiis": inicio_fiis.isoformat(),
            "inicio_acoes": inicio_acoes.isoformat(),
            "fim": referencia.isoformat(),
        }
    except Exception:
        session.rollback()
        raise
    finally:
        if propria:
            session.close()


def _detalhes(resultado):
    return {
        "fila": int(getattr(resultado, "fila", 0) or 0),
        "lote": int(getattr(resultado, "lote", 0) or 0),
        "processados": int(getattr(resultado, "processados", 0) or 0),
        "salvo_drive": int(getattr(resultado, "salvo_drive", 0) or 0),
        "revisao": int(getattr(resultado, "revisao", 0) or 0),
        "erros": int(getattr(resultado, "erros", 0) or 0),
        "sem_fonte": int(getattr(resultado, "sem_fonte", 0) or 0),
        "adiados": int(getattr(resultado, "adiados", 0) or 0),
        "notificados": int(getattr(resultado, "notificados", 0) or 0),
        "itens": list(getattr(resultado, "itens", []) or []),
        "erro": getattr(resultado, "erro", None),
    }


def _detalhes_retry(resultado):
    """Contagens do retry de erros em dict simples (para o painel)."""
    if resultado is None:
        return {
            "fila": 0,
            "tentados": 0,
            "recuperados": 0,
            "ainda_em_erro": 0,
            "adiados": 0,
            "esgotados": 0,
            "persistentes": 0,
            "erro": None,
        }
    return {
        "fila": int(getattr(resultado, "fila", 0) or 0),
        "tentados": int(getattr(resultado, "tentados", 0) or 0),
        "recuperados": int(getattr(resultado, "recuperados", 0) or 0),
        "ainda_em_erro": int(getattr(resultado, "ainda_em_erro", 0) or 0),
        "adiados": int(getattr(resultado, "adiados", 0) or 0),
        "esgotados": int(getattr(resultado, "esgotados", 0) or 0),
        "persistentes": int(getattr(resultado, "persistentes", 0) or 0),
        "erro": getattr(resultado, "erro", None),
    }


def _executar_retry_erros():
    """Retry de erros acoplado ao processamento das 20:30 (ver main).

    A falha do retry nunca derruba o processamento da fila normal: o
    erro fica registrado nos detalhes e a rodada segue.
    """
    try:
        return _detalhes_retry(rotina_retry_erros_documentos())
    except Exception:
        logger.exception(
            "Retry de documentos em erro falhou; seguindo com a fila normal."
        )
        detalhes = _detalhes_retry(None)
        detalhes["erro"] = "retry_interrompido"
        return detalhes


def medir_fila():
    doc = DocumentosQualitativos
    limite = agora() - timedelta(hours=24)
    with SessionDB() as sessao:
        estados = ("PENDENTE", "PENDENTE_ACAO")
        consulta = sessao.query(doc).filter(doc.status_processamento.in_(estados))
        return {
            "fii": consulta.filter(doc.status_processamento == estados[0]).count(),
            "acoes": consulta.filter(doc.status_processamento == estados[1]).count(),
            "acima_24h": consulta.filter(doc.descoberto_em < limite).count(),
            "sem_horario": consulta.filter(doc.descoberto_em.is_(None)).count(),
            "revisao": sessao.query(doc).filter(doc.status_processamento == "AGUARDANDO_REVISAO").count(),
        }


def main(arquivo_resultado=None):
    prazo = time.monotonic() + 25 * 60
    evento = iniciar_evento(
        "PROCESSAMENTO_DOCUMENTAL",
        origem="GITHUB_ACTIONS",
        mensagem="Processamento documental diário iniciado.",
    )
    try:
        fora_janela = arquivar_fora_da_janela()
        resultados_reclassificados = reclassificar_apresentacoes_resultados_acoes()
        # Retry de documentos em ERRO_DOWNLOAD/ERRO_DRIVE (lote de alta
        # prioridade, 11/12/2026): o cron das 07:30 do Render (APScheduler
        # em main.py, origem RENDER_CRON) nunca executou nenhuma vez —
        # nenhum evento RETRY_ERROS_DOCUMENTOS existe no Neon e os 20
        # gerenciais em ERRO_DOWNLOAD seguem com tentativas_retry = 0
        # (conferido em 11/12/2026). O agendamento do Render não dispara
        # porque o serviço web dorme no plano gratuito; todo o trabalho
        # agendado hoje roda via GitHub Actions (cron-job.org). Em vez de
        # criar outro agendamento, o retry roda aqui, no passo de
        # processamento documental das 20:30 (workflow varredura-fnet-
        # diaria.yml), já existente: ele repõe os documentos em erro na
        # fila normal (no máximo 1 tentativa por dia, 3 no total, com
        # marcação RETRY_ESGOTADO e alerta quando o limite esgota) e o
        # fluxo normal processa cada um por documento_id. Se o Render
        # voltar a disparar as 07:30, a guarda de 1 retry/dia impede
        # duplicar a tentativa no mesmo dia.
        retry_detalhes = _executar_retry_erros()
        totais, saldo = drenar({
            "fii": lambda **kw: _detalhes(rotina_processar_pendentes(**kw)),
            "acoes": lambda **kw: _detalhes(rotina_processar_acoes(**kw)),
        }, medir_fila, prazo, limite=LIMITE_POR_CLASSE)
        detalhes = {
            "fora_janela": fora_janela,
            "resultados_reclassificados": resultados_reclassificados,
            "retry_erros": retry_detalhes,
            "fii": totais.get("fii", _detalhes(None)),
            "acoes": totais.get("acoes", _detalhes(None)),
            "saldo": saldo,
        }
        erro = detalhes["fii"]["erro"] or detalhes["acoes"]["erro"]
        total_erros = detalhes["fii"]["erros"] + detalhes["acoes"]["erros"]
        pendentes = (saldo["fii"] + saldo["acoes"] + retry_detalhes["ainda_em_erro"]
                     + retry_detalhes["persistentes"] + int(bool(retry_detalhes["erro"])))

        # Só usa PDFs que acabaram de ser confirmados no Drive; nunca infere
        # setor de FII a partir de preço, ticker ou fonte não documental.
        # Contingência ligada no fluxo diário: a composição CVM (regra 2/3)
        # classifica FII novo sem documento/catálogo, e quem continuar sem
        # evidência gera pergunta durável ao administrador no Telegram
        # (uma por ticker, sem lembrete). Falha de rede da CVM adia a
        # pergunta em vez de derrubar o processamento.
        taxonomia = corrigir_taxonomia_fiis(
            usar_contingencia=True,
            perguntar_sem_classificacao=True,
        )
        detalhes["taxonomia"] = taxonomia
        from atualizador_documentos import enviar_relatorio_processamento_documental
        estado = classificar_resultado(
            # Erros podem ocorrer antes ou depois do commit de outro item.
            # Conte as entregas confirmadas, sem descontar tentativas independentes.
            processados=sum(
                detalhes[classe]["salvo_drive"] + detalhes[classe]["revisao"]
                for classe in ("fii", "acoes")
            ) + retry_detalhes["recuperados"],
            falhas=total_erros + (1 if erro else 0),
            pendentes=pendentes,
        )
        detalhes["status"] = estado
        detalhes["telegram_resumo_enviado"] = enviar_relatorio_processamento_documental(detalhes)
        registrar_resultado(evento, detalhes)
        mensagem = (
            (f"Processamento documental {estado.lower()}: ")
            + f"FIIs={detalhes['fii']['processados']}, "
            f"ações={detalhes['acoes']['processados']}, "
            f"Drive={detalhes['fii']['salvo_drive'] + detalhes['acoes']['salvo_drive']}, "
            f"revisão={detalhes['fii']['revisao'] + detalhes['acoes']['revisao']}, "
            f"saldo FIIs={saldo['fii']}, saldo ações={saldo['acoes']}, >24h={saldo['acima_24h']}, "
            f"setores corrigidos={taxonomia.get('quantidade_corrigida', 0)}, "
            f"resultados reclassificados={resultados_reclassificados}, "
            f"histórico fora da janela={fora_janela['fiis'] + fora_janela['acoes']}, "
            f"aguardando fonte FNET={detalhes['fii']['sem_fonte']}, "
            f"adiados pela CVM={detalhes['acoes']['adiados']}, "
            f"erros={detalhes['fii']['erros'] + detalhes['acoes']['erros']}. "
            f"Telegram={'enviado' if detalhes['telegram_resumo_enviado'] else 'não enviado'}."
        )
        falha = erro or (f"{total_erros} erro(s) na fila documental." if total_erros else None)
        mensagem += (
            f" retry de erros: elegíveis={retry_detalhes['fila']}, "
            f"recuperados={retry_detalhes['recuperados']}, "
            f"ainda em erro={retry_detalhes['ainda_em_erro']}, "
            f"persistentes={retry_detalhes['persistentes']}."
        )
        if retry_detalhes["persistentes"]:
            mensagem += (
                f" Atenção: {retry_detalhes['persistentes']} documento(s) em erro "
                "persistente (limite de retry esgotado) precisam de intervenção "
                "manual (log_erro com RETRY_ESGOTADO)."
            )
        concluir_evento(evento, sucesso=estado != FALHOU, mensagem=mensagem,
                        erro=falha, status=estado)
        if arquivo_resultado:
            with open(arquivo_resultado, "a", encoding="utf-8") as arquivo:
                arquivo.write(f"status={estado}\n")
        print(mensagem)
    except Exception as exc:
        concluir_evento(
            evento,
            sucesso=False,
            mensagem="Processamento documental interrompido.",
            erro=type(exc).__name__,
        )
        raise
    if estado == FALHOU:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--arquivo-resultado")
    main(arquivo_resultado=parser.parse_args().arquivo_resultado)
