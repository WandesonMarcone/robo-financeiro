import unittest
from datetime import date
from decimal import Decimal
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from scripts.mercado_amplo_eod import importar, carregar_cotacoes, reservar_consulta, destino_administrativo
from unittest.mock import patch
from services.configuracoes_alertas import normalizar_configuracao
from services.mercado_amplo import calcular_ranking, verificar_cobertura


class MercadoAmploTest(unittest.TestCase):
    def setUp(self):
        self.ref = date(2026, 12, 4)
        self.config = normalizar_configuracao({})

    def ponto(self, ticker, classe, preco, mudanca, dia=None, volume=200000):
        return dict(ticker=ticker, classe=classe, preco=Decimal(str(preco)),
                    variacao_dia=Decimal(str(mudanca)), data=dia or self.ref,
                    volume=Decimal(str(volume)))

    def test_envia_todos_os_que_atingem_limite_sem_etf_bdr(self):
        atual = [self.ponto('ACAO3', 'ACAO', 90, -10),
                 self.ponto('OUTR3', 'ACAO', 95, -5),
                 self.ponto('FIIR11', 'FII', 106, 6),
                 self.ponto('BAIX11', 'FII', 97, -3),
                 self.ponto('IVVB11', 'ETF', 80, -20)]
        eventos = calcular_ranking(atual, [], self.config, 'diario', self.ref, negocios_minimos=0)
        self.assertEqual({e['ticker'] for e in eventos},
                         {'ACAO3', 'OUTR3', 'FIIR11', 'BAIX11'})

    def test_filtra_liquidez_e_incoerencia_de_preco(self):
        atual = [self.ponto('SEMV3', 'ACAO', 90, -10, volume=100),
                 self.ponto('DESD3', 'ACAO', 50, -5),
                 self.ponto('NORM3', 'ACAO', 95, -5)]
        anterior = [self.ponto('DESD3', 'ACAO', 100, 0, date(2026, 12, 3)),
                    self.ponto('NORM3', 'ACAO', 100, 0, date(2026, 12, 3))]
        eventos = calcular_ranking(atual, anterior, self.config, 'diario', self.ref, negocios_minimos=0)
        self.assertEqual([e['ticker'] for e in eventos], ['NORM3'])

    def test_semanal_composto_com_cobertura_minima(self):
        self.config['ACAO']['weekly'] = 7.0
        dias = [date(2026, 12, d) for d in (1, 2, 3, 4)]
        pontos = [self.ponto('SEMA3', 'ACAO', preco, -2, dia)
                  for dia, preco in zip(dias, (98, 96.04, 94.1192, 92.236816))]
        eventos = calcular_ranking(pontos[-1:], pontos[:-1], self.config, 'semanal', self.ref, negocios_minimos=0)
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0]['variacao'], -7.76)
        self.assertEqual(calcular_ranking(pontos[-1:], pontos[:2], self.config,
                                         'semanal', self.ref, negocios_minimos=0), [])

    def test_cobertura_e_importacao_idempotente(self):
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11')}
        self.assertEqual(verificar_cobertura(ativos, set(), {'ACAO': 1, 'FII': 1}),
                         {'ACAO': 1, 'FII': 1})
        self.assertEqual(verificar_cobertura(ativos, ativos | {('ACAO', 'ACAO3F')},
                                            {'ACAO': 1, 'FII': 1}), {'ACAO': 1, 'FII': 1})
        with self.assertRaisesRegex(ValueError, 'abaixo do mínimo'):
            verificar_cobertura(ativos, set(), {'ACAO': 2, 'FII': 1})
        engine = create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE mercado_universo_eod (data_referencia DATE, classe TEXT, ticker TEXT, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, classe TEXT, ticker TEXT, fechamento NUMERIC, variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cargas_eod (data_referencia DATE PRIMARY KEY, fonte TEXT, instrumentos INTEGER, cotacoes INTEGER)')
        cotacoes = [self.ponto('ACAO3', 'ACAO', 90, -10), self.ponto('FIIR11', 'FII', 97, -3)]
        with Session(engine) as sessao:
            for _ in range(2):
                self.assertEqual(importar(sessao, ativos, cotacoes, self.ref,
                                         'BRAPI_LIST', {'ACAO': 1, 'FII': 1})['cotacoes'], 2)
            atual, historico = carregar_cotacoes(sessao, self.ref)
            self.assertEqual(len(atual), 2)
            self.assertEqual(historico, [])

    def test_teto_de_chamadas_persiste_apos_falha(self):
        engine = create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE mercado_consultas_brapi (dia DATE PRIMARY KEY, tentativas INTEGER NOT NULL)')
        with Session(engine) as sessao:
            reservar_consulta(sessao, self.ref, self.ref)
            reservar_consulta(sessao, self.ref, self.ref)
            with self.assertRaisesRegex(RuntimeError, 'duas tentativas'):
                reservar_consulta(sessao, self.ref, self.ref)
            self.assertEqual(sessao.execute(__import__('sqlalchemy').text(
                'SELECT tentativas FROM mercado_consultas_brapi')).scalar(), 2)

    def test_destino_admin_nao_some_quando_secret_vazio(self):
        with patch.dict('os.environ', {'TELEGRAM_ADMIN_ID': ''}):
            from config import TELEGRAM_ADMIN_ID
            self.assertEqual(destino_administrativo(), TELEGRAM_ADMIN_ID)


if __name__ == '__main__':
    unittest.main()
