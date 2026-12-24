"""Regressões do retry de documentos em ERRO_DOWNLOAD/ERRO_DRIVE.

Causa (item 11 do espaço): a rotina de pendentes só seleciona PENDENTE /
PENDENTE_ACAO — quem cai em ERRO_DOWNLOAD/ERRO_DRIVE virava estado final
e nenhum job voltava a tentar (auditoria de 08/12/2026: 20 de 100
documentos em ERRO_DOWNLOAD, 56% sem processamento completo). A correção
repõe o documento na fila normal (no máximo 1 vez por dia, no máximo 3
tentativas) e processa pela rotina normal da fila, por documento_id.

As rotinas reais (download/Drive/IA) são substituídas por stubs nestes
testes: o que se prova aqui é a seleção, a contagem de tentativas, o
limite e a reentrada na fila — não o download em si.
"""

import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from atualizador_documentos import (
    MAX_TENTATIVAS_RETRY,
    rotina_retry_erros_documentos,
)
from pipeline_dados.banco_dados import Ativo, Base, DocumentosQualitativos, TipoAtivo

CNPJ_FII = "00.000.000/0001-91"
CNPJ_ACAO = "00.000.000/0002-72"
DATA_DOC = date(2026, 12, 2)
AGORA = datetime(2026, 12, 8, 7, 30)  # 07:30 BRT, horário do cron
ONTEM = datetime(2026, 12, 7, 7, 30)
HOJE_CEDO = datetime(2026, 12, 8, 6, 0)


def _sessao_com_ativos():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    sessao.add(Ativo(ticker="MXRF11", cnpj=CNPJ_FII, tipo=TipoAtivo.FII))
    sessao.add(Ativo(ticker="BBAS3", cnpj=CNPJ_ACAO, tipo=TipoAtivo.ACAO))
    sessao.commit()
    return engine, sessao


def _adicionar_doc(sessao, ticker, status, *, id_b3=None, tentativas=0,
                   ultimo_retry=None, log_erro=None):
    ativo = sessao.query(Ativo).filter_by(ticker=ticker).first()
    doc = DocumentosQualitativos(
        ativo_id=ativo.id,
        data_publicacao=DATA_DOC,
        tipo_documento="Relatório Gerencial",
        url_pdf="https://fnet.example/doc.pdf",
        id_b3=id_b3,
        assunto="Resultado do trimestre",
        status_processamento=status,
        tentativas_retry=tentativas,
        ultimo_retry_em=ultimo_retry,
        log_erro=log_erro,
    )
    sessao.add(doc)
    sessao.commit()
    return doc


def _stub_sucesso(sessao):
    """Rotina stub: processa com sucesso (SALVO_DRIVE)."""
    def _processar(documento_id=None, **_kwargs):
        doc = sessao.query(DocumentosQualitativos).filter_by(id=documento_id).first()
        doc.status_processamento = "SALVO_DRIVE"
        sessao.commit()
        return SimpleNamespace(erro=None)
    return _processar


def _stub_falha(sessao, status="ERRO_DOWNLOAD"):
    """Rotina stub: falha de novo, com o mesmo erro."""
    def _processar(documento_id=None, **_kwargs):
        doc = sessao.query(DocumentosQualitativos).filter_by(id=documento_id).first()
        doc.status_processamento = status
        doc.log_erro = "falha simulada"
        sessao.commit()
        return SimpleNamespace(erro=None)
    return _processar


class TesteRetryErrosDocumentos(unittest.TestCase):
    def test_documento_erro_download_e_selecionado_e_recuperado(self):
        engine, sessao = _sessao_com_ativos()
        try:
            doc = _adicionar_doc(sessao, "MXRF11", "ERRO_DOWNLOAD",
                                 id_b3="12345", ultimo_retry=ONTEM)
            with patch("atualizador_documentos.rotina_processar_pendentes",
                       side_effect=_stub_sucesso(sessao)), \
                 patch("atualizador_documentos.rotina_processar_acoes",
                       side_effect=_stub_sucesso(sessao)):
                resultado = rotina_retry_erros_documentos(
                    session=sessao, agora=AGORA)

            final = sessao.query(DocumentosQualitativos).filter_by(id=doc.id).first()
            self.assertEqual(resultado.fila, 1)
            self.assertEqual(resultado.tentados, 1)
            self.assertEqual(resultado.recuperados, 1)
            self.assertEqual(final.status_processamento, "SALVO_DRIVE")
            self.assertEqual(final.tentativas_retry, 1)
            self.assertEqual(final.ultimo_retry_em, AGORA)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_acao_volta_para_pendente_acao(self):
        engine, sessao = _sessao_com_ativos()
        try:
            doc = _adicionar_doc(sessao, "BBAS3", "ERRO_DRIVE",
                                 ultimo_retry=ONTEM)
            chamadas = {"pendentes": 0, "acoes": 0}

            def _stub_fii(documento_id=None, **_kwargs):
                chamadas["pendentes"] += 1
                return SimpleNamespace(erro=None)

            def _stub_acoes(documento_id=None, **_kwargs):
                chamadas["acoes"] += 1
                doc_db = sessao.query(DocumentosQualitativos).filter_by(id=documento_id).first()
                doc_db.status_processamento = "SALVO_DRIVE"
                sessao.commit()
                return SimpleNamespace(erro=None)

            with patch("atualizador_documentos.rotina_processar_pendentes",
                       side_effect=_stub_fii), \
                 patch("atualizador_documentos.rotina_processar_acoes",
                       side_effect=_stub_acoes):
                resultado = rotina_retry_erros_documentos(
                    session=sessao, agora=AGORA)

            self.assertEqual(chamadas["pendentes"], 0)
            self.assertEqual(chamadas["acoes"], 1)
            self.assertEqual(resultado.recuperados, 1)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_que_falha_de_novo_tem_tentativa_incrementada(self):
        engine, sessao = _sessao_com_ativos()
        try:
            doc = _adicionar_doc(sessao, "MXRF11", "ERRO_DOWNLOAD",
                                 id_b3="12345", tentativas=1, ultimo_retry=ONTEM)
            with patch("atualizador_documentos.rotina_processar_pendentes",
                       side_effect=_stub_falha(sessao)), \
                 patch("atualizador_documentos.rotina_processar_acoes",
                       side_effect=_stub_falha(sessao)):
                resultado = rotina_retry_erros_documentos(
                    session=sessao, agora=AGORA)

            final = sessao.query(DocumentosQualitativos).filter_by(id=doc.id).first()
            self.assertEqual(resultado.tentados, 1)
            self.assertEqual(resultado.ainda_em_erro, 1)
            self.assertEqual(resultado.recuperados, 0)
            self.assertEqual(final.status_processamento, "ERRO_DOWNLOAD")
            self.assertEqual(final.tentativas_retry, 2)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_que_bate_o_limite_sai_da_fila_e_e_marcado(self):
        engine, sessao = _sessao_com_ativos()
        try:
            doc = _adicionar_doc(sessao, "MXRF11", "ERRO_DRIVE",
                                 id_b3="12345", tentativas=2, ultimo_retry=ONTEM)
            with patch("atualizador_documentos.rotina_processar_pendentes",
                       side_effect=_stub_falha(sessao, "ERRO_DRIVE")), \
                 patch("atualizador_documentos.rotina_processar_acoes",
                       side_effect=_stub_falha(sessao, "ERRO_DRIVE")):
                resultado = rotina_retry_erros_documentos(
                    session=sessao, agora=AGORA)

            final = sessao.query(DocumentosQualitativos).filter_by(id=doc.id).first()
            self.assertEqual(final.tentativas_retry, MAX_TENTATIVAS_RETRY)
            self.assertIn("RETRY_ESGOTADO", final.log_erro)
            self.assertEqual(resultado.esgotados, 1)
            self.assertEqual(resultado.persistentes, 1)

            # Na execução seguinte (dia seguinte) ele não é mais selecionado.
            resultado2 = rotina_retry_erros_documentos(
                session=sessao, agora=datetime(2026, 12, 9, 7, 30))
            self.assertEqual(resultado2.fila, 0)
            self.assertEqual(resultado2.tentados, 0)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_no_limite_nem_e_selecionado(self):
        engine, sessao = _sessao_com_ativos()
        try:
            _adicionar_doc(sessao, "MXRF11", "ERRO_DOWNLOAD",
                           id_b3="12345", tentativas=MAX_TENTATIVAS_RETRY,
                           ultimo_retry=ONTEM)
            with patch("atualizador_documentos.rotina_processar_pendentes",
                       side_effect=_stub_sucesso(sessao)), \
                 patch("atualizador_documentos.rotina_processar_acoes",
                       side_effect=_stub_sucesso(sessao)):
                resultado = rotina_retry_erros_documentos(
                    session=sessao, agora=AGORA)

            self.assertEqual(resultado.fila, 0)
            self.assertEqual(resultado.tentados, 0)
            self.assertEqual(resultado.persistentes, 1)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_ja_tentado_hoje_nao_e_tentado_de_novo(self):
        engine, sessao = _sessao_com_ativos()
        try:
            doc = _adicionar_doc(sessao, "MXRF11", "ERRO_DOWNLOAD",
                                 id_b3="12345", tentativas=1,
                                 ultimo_retry=HOJE_CEDO)
            with patch("atualizador_documentos.rotina_processar_pendentes",
                       side_effect=_stub_sucesso(sessao)), \
                 patch("atualizador_documentos.rotina_processar_acoes",
                       side_effect=_stub_sucesso(sessao)):
                resultado = rotina_retry_erros_documentos(
                    session=sessao, agora=AGORA)

            final = sessao.query(DocumentosQualitativos).filter_by(id=doc.id).first()
            self.assertEqual(resultado.fila, 0)
            self.assertEqual(resultado.tentados, 0)
            self.assertEqual(final.tentativas_retry, 1)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_pendente_continua_no_fluxo_normal(self):
        engine, sessao = _sessao_com_ativos()
        try:
            doc = _adicionar_doc(sessao, "MXRF11", "PENDENTE", id_b3="12345")
            with patch("atualizador_documentos.rotina_processar_pendentes",
                       side_effect=_stub_sucesso(sessao)), \
                 patch("atualizador_documentos.rotina_processar_acoes",
                       side_effect=_stub_sucesso(sessao)):
                resultado = rotina_retry_erros_documentos(
                    session=sessao, agora=AGORA)

            final = sessao.query(DocumentosQualitativos).filter_by(id=doc.id).first()
            self.assertEqual(resultado.fila, 0)
            self.assertEqual(resultado.tentados, 0)
            self.assertEqual(final.status_processamento, "PENDENTE")
            self.assertEqual(final.tentativas_retry, 0)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_processado_com_sucesso_sai_do_erro(self):
        engine, sessao = _sessao_com_ativos()
        try:
            _adicionar_doc(sessao, "MXRF11", "ERRO_DRIVE",
                           id_b3="12345", ultimo_retry=ONTEM)
            _adicionar_doc(sessao, "BBAS3", "ERRO_DOWNLOAD",
                           tentativas=1, ultimo_retry=ONTEM)
            with patch("atualizador_documentos.rotina_processar_pendentes",
                       side_effect=_stub_sucesso(sessao)), \
                 patch("atualizador_documentos.rotina_processar_acoes",
                       side_effect=_stub_sucesso(sessao)):
                resultado = rotina_retry_erros_documentos(
                    session=sessao, agora=AGORA)

            restantes = sessao.query(DocumentosQualitativos).filter(
                DocumentosQualitativos.status_processamento.in_(
                    ("ERRO_DOWNLOAD", "ERRO_DRIVE"))).count()
            self.assertEqual(resultado.fila, 2)
            self.assertEqual(resultado.recuperados, 2)
            self.assertEqual(restantes, 0)
        finally:
            sessao.close()
            engine.dispose()


class TesteRetryAcopladoAoProcessamento2030(unittest.TestCase):
    """O retry tem que rodar dentro do processamento das 20:30.

    Causa (11/12/2026): o cron das 07:30 vive só no APScheduler do
    Render (main.py) e nunca executou nenhuma vez — zero eventos
    RETRY_ERROS_DOCUMENTOS no Neon e os 20 gerenciais em ERRO_DOWNLOAD
    seguem com tentativas_retry = 0. O Render dorme no plano gratuito e
    todo o trabalho agendado roda via GitHub Actions (cron-job.org). Sem
    este acoplamento o retry continua sem rodar. Contra o código antigo
    estes testes FALHAM: o script nem importa
    rotina_retry_erros_documentos, então o patch levanta AttributeError.
    """

    def _resultado_lote(self, **extras):
        base = {
            "fila": 0, "lote": 0, "processados": 1, "salvo_drive": 1,
            "revisao": 0, "erros": 0, "sem_fonte": 0, "adiados": 0,
            "notificados": 0, "itens": [], "erro": None,
        }
        base.update(extras)
        return SimpleNamespace(**base)

    def _resultado_retry(self, **extras):
        base = {
            "fila": 2, "tentados": 2, "recuperados": 1, "ainda_em_erro": 1,
            "adiados": 0, "esgotados": 0, "persistentes": 1, "erro": None,
            "itens": [],
        }
        base.update(extras)
        return SimpleNamespace(**base)

    def _rodar_main(self, retry, **resultado_fii):
        from unittest.mock import MagicMock

        from scripts import processar_documentos_pendentes as script

        ordem = []
        if isinstance(retry, Exception):
            def _retry():
                ordem.append("retry")
                raise retry
        else:
            def _retry():
                ordem.append("retry")
                return retry

        def _pendentes(limite=None, **_kwargs):
            ordem.append("pendentes")
            return self._resultado_lote(**resultado_fii)

        def _acoes(limite=None, **_kwargs):
            ordem.append("acoes")
            return self._resultado_lote(processados=0, salvo_drive=0)

        registrar = MagicMock()
        concluir = MagicMock()
        with patch.object(script, "iniciar_evento", return_value=1), \
             patch.object(script, "concluir_evento", concluir), \
             patch.object(script, "registrar_resultado", registrar), \
             patch.object(script, "medir_fila", return_value={
                 "fii": 0, "acoes": 0, "acima_24h": 0, "sem_horario": 0, "revisao": 0}), \
             patch.object(script, "arquivar_fora_da_janela", return_value={
                 "fiis": 0, "acoes": 0, "inicio_fiis": "2026-12-01",
                 "inicio_acoes": "2026-12-01", "fim": "2026-12-11"}), \
             patch.object(script, "reclassificar_apresentacoes_resultados_acoes",
                          return_value=0), \
             patch.object(script, "rotina_retry_erros_documentos",
                          side_effect=_retry), \
             patch.object(script, "rotina_processar_pendentes",
                          side_effect=_pendentes), \
             patch.object(script, "rotina_processar_acoes",
                          side_effect=_acoes), \
             patch.object(script, "corrigir_taxonomia_fiis",
                          return_value={"quantidade_corrigida": 0}), \
             patch("atualizador_documentos.enviar_relatorio_processamento_documental",
                   return_value=True):
            script.main()
        return ordem, registrar, concluir

    def test_retry_roda_antes_da_fila_e_vai_para_o_painel(self):
        ordem, registrar, concluir = self._rodar_main(self._resultado_retry())
        self.assertEqual(ordem, ["retry", "pendentes", "acoes"])
        detalhes = registrar.call_args.args[1]
        retry = detalhes["retry_erros"]
        self.assertEqual(retry["fila"], 2)
        self.assertEqual(retry["tentados"], 2)
        self.assertEqual(retry["recuperados"], 1)
        self.assertEqual(retry["ainda_em_erro"], 1)
        self.assertEqual(retry["persistentes"], 1)
        mensagem = concluir.call_args.kwargs["mensagem"]
        self.assertIn(
            "retry de erros: elegíveis=2, recuperados=1, "
            "ainda em erro=1, persistentes=1.", mensagem)

    def test_persistentes_geram_alerta_no_resumo(self):
        _ordem, _registrar, concluir = self._rodar_main(
            self._resultado_retry())
        mensagem = concluir.call_args.kwargs["mensagem"]
        self.assertIn(
            "Atenção: 1 documento(s) em erro persistente", mensagem)
        self.assertIn("RETRY_ESGOTADO", mensagem)

    def test_sem_persistentes_nao_ha_alerta(self):
        _ordem, _registrar, concluir = self._rodar_main(
            self._resultado_retry(persistentes=0, ainda_em_erro=0,
                                  recuperados=2))
        mensagem = concluir.call_args.kwargs["mensagem"]
        self.assertNotIn("Atenção:", mensagem)
        self.assertIn("persistentes=0.", mensagem)

    def test_falha_do_retry_nao_derruba_o_processamento(self):
        ordem, registrar, concluir = self._rodar_main(RuntimeError("boom"))
        self.assertEqual(ordem, ["retry", "pendentes", "acoes"])
        detalhes = registrar.call_args.args[1]
        self.assertEqual(detalhes["retry_erros"]["erro"], "retry_interrompido")
        self.assertTrue(concluir.call_args.kwargs["sucesso"])

    def test_falha_de_ia_depois_de_salvar_pdf_marca_lote_parcial(self):
        _ordem, registrar, concluir = self._rodar_main(
            self._resultado_retry(recuperados=0, ainda_em_erro=0, persistentes=0),
            processados=1, salvo_drive=1, erros=1, erro="IA indisponível",
        )
        self.assertEqual(registrar.call_args.args[1]["status"], "PARCIAL")
        self.assertTrue(concluir.call_args.kwargs["sucesso"])


if __name__ == "__main__":
    unittest.main()
