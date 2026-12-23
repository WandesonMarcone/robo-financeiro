"""Regressão da contagem de documentos numa busca FNET isolada."""
import unittest
from datetime import date, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import pipeline_dados.modelos_catalogo  # registra a tabela empresas no Base
from pipeline_dados.banco_dados import Ativo, Base, DocumentosQualitativos, TipoAtivo
from pipeline_dados.coletor_fnet import ColetorFnet, _encontrar_ativo


class TesteFnetIsolado(unittest.TestCase):
    def test_cnpj_fundo_prevalece_e_recusa_ambiguidade(self):
        a = Ativo(ticker="TEST11", cnpj="12.345.678/0001-90")
        b = Ativo(ticker="OUTR11", cnpj="12.345.678/0002-90")
        pares = [(a, ["FUNDO"]), (b, ["FUNDO"])]
        self.assertIs(_encontrar_ativo("NOVO NOME", pares, "12345678000190"), a)
        self.assertIsNone(_encontrar_ativo("FUNDO", pares))
        self.assertIsNone(_encontrar_ativo("TEST11", pares, "12345678000390"))

    def test_rastreio_pertence_ao_documento(self):
        campos = {"data_entrega", "data_referencia", "entregue_em",
                  "descoberto_em", "drive_criado_em"}
        self.assertTrue(campos.issubset(DocumentosQualitativos.__table__.columns.keys()))
        self.assertTrue(campos.isdisjoint(Ativo.__table__.columns.keys()))

    def test_rotina_normal_considera_entrega_recente_e_preserva_competencia(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        sessao = sessionmaker(bind=engine)()
        try:
            sessao.add(Ativo(ticker="GARE11", cnpj="00.000.000/0001-01", tipo=TipoAtivo.FII))
            sessao.commit()
            competencia = date.today() - timedelta(days=34)
            entrega = date.today() - timedelta(days=3)
            doc = {"id": "1397612", "nome_fundo": "GUARDIAN REAL ESTATE",
                   "tipo_doc": "Relatório gerencial",
                   "data_referencia": competencia.strftime("%d-%m-%Y"),
                   "data_entrega": entrega.strftime("%d/%m/%Y") + " 18:40"}
            resultado = ColetorFnet(session=sessao, capturar_tudo=lambda _: [doc]).coletar(
                dias=30, permitir_backfill=False)
            self.assertEqual(resultado.gravados, 1)
            self.assertEqual(sessao.query(DocumentosQualitativos).one().data_entrega, entrega)
            self.assertEqual(sessao.query(DocumentosQualitativos).one().data_publicacao, competencia)
        finally:
            sessao.close()
            engine.dispose()

    def test_entrega_sem_competencia_mantem_referencia_nula(self):
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with sessionmaker(bind=engine)() as sessao:
            sessao.add(Ativo(ticker="GARE11", cnpj="00.000.000/0001-01", tipo=TipoAtivo.FII))
            sessao.commit()
            entrega = date.today() - timedelta(days=3)
            doc = {"id": "1397612", "nome_fundo": "GUARDIAN REAL ESTATE",
                   "tipo_doc": "Relatório gerencial", "data_entrega": entrega.isoformat()}
            ColetorFnet(session=sessao, capturar_tudo=lambda _: [doc]).coletar(dias=30)
            salvo = sessao.query(DocumentosQualitativos).one()
            self.assertEqual(salvo.data_entrega, entrega)
            self.assertIsNone(salvo.data_referencia)
            self.assertIsNone(salvo.entregue_em)

    def test_backfill_considera_entrega_recente_e_preserva_competencia(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        sessao = sessionmaker(bind=engine)()
        try:
            sessao.add(Ativo(ticker="GARE11", cnpj="00.000.000/0001-01", tipo=TipoAtivo.FII))
            sessao.commit()
            competencia = date.today() - timedelta(days=34)
            entrega = date.today() - timedelta(days=3)
            doc = {"id": "1397612", "nome_fundo": "GUARDIAN REAL ESTATE",
                   "tipo_doc": "Relatório gerencial",
                   "data_referencia": competencia.strftime("%d-%m-%Y"),
                   "data_entrega": entrega.strftime("%d/%m/%Y") + " 18:40"}
            resultado = ColetorFnet(session=sessao, capturar_tudo=lambda _: [doc]).coletar(
                dias=30, permitir_backfill=True)
            self.assertEqual(resultado.gravados, 1)
            self.assertEqual(sessao.query(DocumentosQualitativos).one().data_publicacao, competencia)
        finally:
            sessao.close()
            engine.dispose()

    def test_reconhece_ticker_informado_na_descricao_fnet(self):
        gare = Ativo(ticker="GARE11", cnpj="00.000.000/0001-01", tipo=TipoAtivo.FII)
        mxrf = Ativo(ticker="MXRF11", cnpj="00.000.000/0001-02", tipo=TipoAtivo.FII)
        pares = [(gare, ["GUARDIAN REAL ESTATE"]), (mxrf, ["MAXI RENDA"])]
        self.assertIs(_encontrar_ativo("FUNDO GARE11 - NOME ATUAL", pares), gare)

    def test_conta_apenas_documentos_do_fundo_solicitado(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        sessao = sessionmaker(bind=engine)()
        try:
            sessao.add_all([
                Ativo(ticker="GARE11", cnpj="00.000.000/0001-01", tipo=TipoAtivo.FII),
                Ativo(ticker="MXRF11", cnpj="00.000.000/0001-02", tipo=TipoAtivo.FII),
            ])
            sessao.commit()
            data_referencia = (date.today() - timedelta(days=1)).strftime("%d-%m-%Y")
            documentos = [
                {"id": "fnet-gare", "nome_fundo": "GUARDIAN REAL ESTATE",
                 "tipo_doc": "Relatório gerencial", "data_referencia": data_referencia},
                {"id": "fnet-mxrf", "nome_fundo": "MAXI RENDA",
                 "tipo_doc": "Relatório gerencial", "data_referencia": data_referencia},
                {"id": "fnet-desconhecido", "nome_fundo": "FUNDO DESCONHECIDO",
                 "tipo_doc": "Relatório gerencial", "data_referencia": data_referencia},
            ]
            resultado = ColetorFnet(
                session=sessao, capturar_tudo=lambda _data: documentos
            ).coletar(dias=60, ticker="GARE11")
            self.assertEqual(resultado.informes_encontrados, 1)
            self.assertEqual(resultado.gravados, 1)
            self.assertEqual(resultado.sem_ativo, 0)
            self.assertEqual(resultado.por_ativo["GARE11"]["novos"], 1)
        finally:
            sessao.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
