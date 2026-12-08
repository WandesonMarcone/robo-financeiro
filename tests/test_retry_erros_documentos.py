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


if __name__ == "__main__":
    unittest.main()
