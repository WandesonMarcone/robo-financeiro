import unittest
from datetime import date
from decimal import Decimal
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from services.configuracoes_alertas import normalizar_configuracao
from services.mercado_amplo import calcular_ranking, ler_lote, verificar_cobertura
from scripts.mercado_amplo_eod import importar, carregar_cotacoes


class MercadoAmploTest(unittest.TestCase):
    def setUp(self):
        self.ref = date(2026, 12, 3)
        self.cabecalho = b'ticker,classe,data,fechamento,volume,negocios,ativo,ajustado\n'
        self.linhas = [b'AAA3,ACAO,2026-12-03,9,200000,50,1,1',
                       b'BBB11,FII,2026-12-03,10,200000,50,1,1',
                       b'CCC11,ETF,2026-12-03,100,200000,50,1,1',
                       b'DDD34,BDR,2026-12-03,50,200000,50,1,1']

    def lote(self, linhas=None):
        return self.cabecalho + b'\n'.join(linhas or self.linhas) + b'\n'

    def test_universo_de_acoes_e_fiis_ignora_etfs_e_bdrs(self):
        ativos, cotacoes = ler_lote(self.lote(), self.ref)
        self.assertEqual(ativos, {('ACAO', 'AAA3'), ('FII', 'BBB11')})
        self.assertEqual(len(cotacoes), 2)
        self.assertEqual(verificar_cobertura(ativos, set(), {'ACAO': 1, 'FII': 1}),
                         {'ACAO': 1, 'FII': 1})

    def test_lote_incompleto_ou_sem_ajuste_nao_gera_alertas(self):
        with self.assertRaisesRegex(ValueError, 'abaixo do mínimo'):
            ativos, _ = ler_lote(self.lote(self.linhas[:1]), self.ref)
            verificar_cobertura(ativos, set(), {'ACAO': 1, 'FII': 1})
        with self.assertRaisesRegex(ValueError, 'ajuste'):
            ler_lote(self.lote([self.linhas[0].replace(b',1,1', b',1,0')]), self.ref)
        with self.assertRaisesRegex(ValueError, 'duplicado'):
            ler_lote(self.lote(self.linhas + [self.linhas[0]]), self.ref)
        with self.assertRaisesRegex(ValueError, 'classe'):
            ler_lote(self.lote(self.linhas[:2] + [b'X123,CRIPTO,2026-12-03,1,2,3,1,1']), self.ref)

    def test_queda_do_universo_e_bloqueada(self):
        ativos, _ = ler_lote(self.lote(), self.ref)
        with self.assertRaisesRegex(ValueError, 'reduziu'):
            verificar_cobertura(ativos, ativos | {('ACAO', f'X{i}3') for i in range(3)},
                                {'ACAO': 1, 'FII': 1})

    def test_ranking_prioriza_variacao_filtra_liquidez_e_limita_envio(self):
        config = normalizar_configuracao({})
        atual = [dict(classe='ACAO', ticker=f'ABC{i}3', data=self.ref, preco=Decimal(str(preco)),
                      volume=Decimal('250000'), negocios=20) for i, preco in enumerate((90, 80, 70, 60))]
        atual += [dict(classe='ACAO', ticker='RUIM3', data=self.ref, preco=Decimal('10'),
                       volume=Decimal('100'), negocios=1)]
        atual += [dict(classe='ETF', ticker='IVVB11', data=self.ref, preco=Decimal('1'),
                       volume=Decimal('250000'), negocios=20)]
        anterior = [dict(classe=a['classe'], ticker=a['ticker'], data=date(2026, 12, 2),
                         preco=Decimal('100')) for a in atual]
        eventos = calcular_ranking(atual, anterior, config, 'diario', self.ref, top_n=2)
        self.assertEqual([e['ticker'] for e in eventos], ['ABC33', 'ABC23'])
        self.assertEqual([e['variacao'] for e in eventos], [-40.0, -30.0])
        self.assertTrue(all(e['fonte'] == 'MARKET_WIDE_EOD' for e in eventos))
        self.assertTrue(all(e['classe'] in {'ACAO', 'FII'} for e in eventos))

    def test_semanal_exige_preco_da_semana_anterior(self):
        config = normalizar_configuracao({})
        atual = [dict(classe='FII', ticker='FUN11', data=self.ref,
                      preco=Decimal('80'), volume=Decimal('200000'), negocios=20)]
        def ponto(d):
            return dict(classe='FII', ticker='FUN11', data=d, preco=Decimal('100'))
        self.assertEqual(calcular_ranking(atual, [ponto(date(2026, 12, 2))], config,
                                         'semanal', self.ref), [])
        self.assertEqual(len(calcular_ranking(atual, [ponto(date(2026, 11, 26))], config,
                                            'semanal', self.ref)), 1)

    def test_importacao_atomica_idempotente_preserva_carga_apos_erro(self):
        engine = create_engine('sqlite:///:memory:')
        with engine.begin() as conexao:
            conexao.exec_driver_sql('CREATE TABLE mercado_universo_eod (data_referencia DATE, classe TEXT, ticker TEXT, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conexao.exec_driver_sql('CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, classe TEXT, ticker TEXT, fechamento_ajustado NUMERIC, volume_negociado NUMERIC, negocios INTEGER, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conexao.exec_driver_sql('CREATE TABLE mercado_cargas_eod (data_referencia DATE PRIMARY KEY, fonte TEXT, instrumentos INTEGER, cotacoes INTEGER)')
        minimos = {'ACAO': 1, 'FII': 1}
        with Session(engine) as sessao:
            for _ in range(2):
                resumo = importar(sessao, self.lote(), self.ref, 'PROVEDOR_TESTE', minimos)
                self.assertEqual(resumo['cotacoes'], 2)
            with self.assertRaisesRegex(ValueError, 'abaixo do mínimo'):
                importar(sessao, self.lote(self.linhas[:1]), self.ref, 'PROVEDOR_TESTE', minimos)
            atual, _ = carregar_cotacoes(sessao, self.ref)
            self.assertEqual(len(atual), 2)
            self.assertEqual({a['classe'] for a in atual}, set(minimos))


if __name__ == '__main__':
    unittest.main()
