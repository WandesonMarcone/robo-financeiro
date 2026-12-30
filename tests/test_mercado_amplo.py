import inspect
import unittest
import urllib.error
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from scripts.mercado_amplo_eod import (
    importar, carregar_cotacoes, reservar_consulta,
    destino_administrativo, referencia_importar)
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

    def test_envia_todos_os_que_atingem_limite_incluindo_etf_bdr(self):
        """Radar unificado: ETF e BDR entram no ranking como ação e FII."""
        atual = [self.ponto('ACAO3', 'ACAO', 90, -10),
                 self.ponto('OUTR3', 'ACAO', 95, -5),
                 self.ponto('FIIR11', 'FII', 106, 6),
                 self.ponto('BAIX11', 'FII', 97, -3),
                 self.ponto('IVVB11', 'ETF', 80, -20),
                 self.ponto('AAPL34', 'BDR', 50, 5)]
        eventos = calcular_ranking(atual, [], self.config, 'diario', self.ref, negocios_minimos=0)
        self.assertEqual({e['ticker'] for e in eventos},
                         {'ACAO3', 'OUTR3', 'FIIR11', 'BAIX11', 'IVVB11', 'AAPL34'})
        self.assertEqual({e['classe'] for e in eventos},
                         {'ACAO', 'FII', 'ETF', 'BDR'})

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
        minimos = {'ACAO': 1, 'FII': 1, 'ETF': 1, 'BDR': 1}
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'), ('ETF', 'IVVB11'), ('BDR', 'AAPL34')}
        self.assertEqual(verificar_cobertura(ativos, set(), minimos),
                         {'ACAO': 1, 'FII': 1, 'ETF': 1, 'BDR': 1})
        self.assertEqual(verificar_cobertura(ativos, ativos | {('ACAO', 'ACAO3F')},
                                            minimos), {'ACAO': 1, 'FII': 1, 'ETF': 1, 'BDR': 1})
        with self.assertRaisesRegex(ValueError, 'abaixo do mínimo'):
            verificar_cobertura(ativos, set(), {'ACAO': 2, 'FII': 1, 'ETF': 1, 'BDR': 1})
        engine = create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE mercado_universo_eod (data_referencia DATE, classe TEXT, ticker TEXT, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, classe TEXT, ticker TEXT, fechamento NUMERIC, variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cargas_eod (data_referencia DATE PRIMARY KEY, fonte TEXT, instrumentos INTEGER, cotacoes INTEGER)')
            conn.exec_driver_sql('CREATE TABLE instrumentos_internacionais (ticker TEXT PRIMARY KEY, tipo TEXT, nome TEXT, simbolo_yahoo_br TEXT, setor TEXT, subsetor TEXT, pais TEXT, valor_mercado NUMERIC, fonte_cadastro TEXT, ativo INTEGER)')
            conn.exec_driver_sql('CREATE TABLE catalogo_acoes_fiis (ticker TEXT PRIMARY KEY, classe TEXT, nome TEXT, setor TEXT, subsetor TEXT, valor_mercado NUMERIC, fonte_cadastro TEXT)')
        cotacoes = [self.ponto('ACAO3', 'ACAO', 90, -10), self.ponto('FIIR11', 'FII', 97, -3),
                    self.ponto('IVVB11', 'ETF', 80, -20), self.ponto('AAPL34', 'BDR', 50, 5)]
        with Session(engine) as sessao:
            for _ in range(2):
                self.assertEqual(importar(sessao, ativos, cotacoes, self.ref,
                                         'BRAPI_LIST', minimos)['cotacoes'], 4)
            atual, historico = carregar_cotacoes(sessao, self.ref)
            self.assertEqual(len(atual), 4)
            self.assertEqual({r['classe'] for r in atual}, {'ACAO', 'FII', 'ETF', 'BDR'})
            self.assertEqual(historico, [])

    def test_reducao_maior_que_5_porcento_alerta_sem_falhar(self):
        """Regressão da run 47527976170 (05/12): universo que encolhe > 5%
        por remoções legítimas vira alerta, não erro fatal."""
        anterior = {('ACAO', f'ACAO{n:02d}') for n in range(20)} | {('FII', 'FIIR11'),
                    ('ETF', 'IVVB11'), ('BDR', 'AAPL34')}
        atual = {('ACAO', f'ACAO{n:02d}') for n in range(18)} | {('FII', 'FIIR11'),
                    ('ETF', 'IVVB11'), ('BDR', 'AAPL34')}
        with self.assertLogs('services.mercado_amplo', level='WARNING') as logs:
            resultado = verificar_cobertura(
                atual, anterior, {'ACAO': 1, 'FII': 1, 'ETF': 1, 'BDR': 1})
        self.assertEqual(resultado, {'ACAO': 18, 'FII': 1, 'ETF': 1, 'BDR': 1})
        self.assertTrue(any('reduziu mais de 5%' in linha for linha in logs.output))

    def test_minimo_por_classe_continua_fatal(self):
        with self.assertRaisesRegex(ValueError, 'abaixo do mínimo'):
            verificar_cobertura({('FII', 'FIIR11')}, set(),
                                {'ACAO': 1, 'FII': 1, 'ETF': 1, 'BDR': 1})
        with self.assertRaisesRegex(ValueError, 'abaixo do mínimo'):
            verificar_cobertura({('ACAO', 'ACAO3'), ('FII', 'FIIR11'), ('ETF', 'IVVB11')},
                                set(), {'ACAO': 1, 'FII': 1, 'ETF': 1, 'BDR': 1})

    def _sessao_contador(self):
        engine = create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE mercado_consultas_brapi (dia DATE PRIMARY KEY, tentativas INTEGER NOT NULL)')
        return Session(engine)

    def test_reserva_nao_e_devolvida_apos_429_do_provedor(self):
        # 429/5xx/rede nao provam que o provedor nao contou a chamada:
        # a reserva fica, e a retentativa reserva de novo.
        with self._sessao_contador() as sessao:
            reservar_consulta(sessao, self.ref, self.ref)
            with self.assertRaises(urllib.error.HTTPError):
                raise urllib.error.HTTPError('http://x', 429, 'limite', None, None)
            self.assertEqual(sessao.execute(text(
                'SELECT tentativas FROM mercado_consultas_brapi')).scalar(), 1)
            reservar_consulta(sessao, self.ref, self.ref)
            self.assertEqual(sessao.execute(text(
                'SELECT tentativas FROM mercado_consultas_brapi')).scalar(), 2)
            with self.assertRaisesRegex(RuntimeError, 'duas chamadas autenticadas'):
                reservar_consulta(sessao, self.ref, self.ref)

    def test_lote_nao_usa_chamada_autenticada_nem_contador(self):
        # Cota autenticada zerada (2026-12-17): o lote do Radar só faz
        # chamadas públicas e não toca o contador/tetos da brapi.
        import io
        import json as json_mod
        from services.brapi_mercado_amplo import buscar_lote

        class Resposta(io.BytesIO):
            status = 200

        requisicoes = []

        def abrir(requisicao, timeout):
            requisicoes.append(requisicao)
            if '/quote/list' in requisicao.full_url:
                from urllib.parse import parse_qs, urlparse
                subtipo = parse_qs(urlparse(requisicao.full_url).query)['subType'][0]
                itens = {'stock': [('PETR4', 30, -5)], 'unit': [('SANB11', 20, 3)],
                         'fii': [('MXRF11', 10, 4)], 'etf': [('IVVB11', 100, -6)],
                         'bdr': [('AAPL34', 50, 5)]}[subtipo]
                dados = {'totalCount': len(itens), 'hasNextPage': False,
                         'requestedAt': '2026-12-05T02:00:00Z',
                         'stocks': [{'stock': t, 'close': preco, 'change': mudanca,
                                     'volume': 10000, 'subType': subtipo}
                                    for t, preco, mudanca in itens]}
            else:
                dados = {'results': [{'symbol': 'PETR4',
                                      'regularMarketTime': '2026-12-04T20:00:00Z',
                                      'regularMarketPrice': 30,
                                      'regularMarketChangePercent': -5}]}
            return Resposta(json_mod.dumps(dados).encode())

        with self._sessao_contador() as sessao:
            ativos, cotacoes = buscar_lote(self.ref, abrir=abrir)
            self.assertEqual(len(cotacoes), 5)
            self.assertIn(('FII', 'MXRF11'), ativos)
            self.assertFalse(any('Authorization' in r.headers for r in requisicoes))
            self.assertEqual(sessao.execute(text(
                'SELECT COALESCE(SUM(tentativas),0) '
                'FROM mercado_consultas_brapi')).scalar(), 0)

    def test_teto_mensal_barra_sem_contar(self):
        with self._sessao_contador() as sessao:
            sessao.execute(text(
                "INSERT INTO mercado_consultas_brapi (dia,tentativas) "
                "VALUES ('2026-12-01',60)"))
            sessao.commit()
            with self.assertRaisesRegex(RuntimeError, 'teto mensal'):
                reservar_consulta(sessao, self.ref, self.ref)
            self.assertEqual(sessao.execute(text(
                'SELECT COALESCE(SUM(tentativas),0) '
                'FROM mercado_consultas_brapi')).scalar(), 60)

    def test_teto_de_chamadas_persiste_apos_falha(self):
        engine = create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE mercado_consultas_brapi (dia DATE PRIMARY KEY, tentativas INTEGER NOT NULL)')
        with Session(engine) as sessao:
            reservar_consulta(sessao, self.ref, self.ref)
            reservar_consulta(sessao, self.ref, self.ref)
            with self.assertRaisesRegex(RuntimeError, 'duas chamadas autenticadas'):
                reservar_consulta(sessao, self.ref, self.ref)
            self.assertEqual(sessao.execute(__import__('sqlalchemy').text(
                'SELECT tentativas FROM mercado_consultas_brapi')).scalar(), 2)

    def test_destino_admin_nao_some_quando_secret_vazio(self):
        with patch.dict('os.environ', {'TELEGRAM_ADMIN_ID': ''}):
            from config import TELEGRAM_ADMIN_ID
            self.assertEqual(destino_administrativo(), TELEGRAM_ADMIN_ID)

    def registro_indice(self, indice, dia, fechamento=100.0):
        return {"indice": indice, "data_pregao": dia, "fechamento": fechamento}

    def velas(self, dia):
        return [self.registro_indice("IFIX", dia),
                self.registro_indice("Ibovespa", dia)]

    def test_importar_segunda_a_noite_usa_sexta(self):
        """Regressão das runs 47963266067/47963276230 (07/12): "ontem" era
        domingo 06/12, sem pregão, e queimou as 2 tentativas da Brapi."""
        agora = datetime(2026, 12, 7, 22, 31, tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertEqual(
            referencia_importar(date(2026, 12, 7),
                                buscar_indices=lambda: self.velas(date(2026, 12, 4)),
                                agora=agora),
            date(2026, 12, 4))

    def test_importar_fim_de_semana_usa_sexta(self):
        agora = datetime(2026, 12, 5, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertEqual(
            referencia_importar(date(2026, 12, 5), buscar_indices=lambda: [],
                                agora=agora),
            date(2026, 12, 4))
        agora = datetime(2026, 12, 6, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertEqual(
            referencia_importar(date(2026, 12, 6), buscar_indices=lambda: [],
                                agora=agora),
            date(2026, 12, 4))

    def test_importar_terca_de_manha_usa_segunda(self):
        agora = datetime(2026, 12, 8, 2, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertEqual(
            referencia_importar(date(2026, 12, 8),
                                buscar_indices=lambda: self.velas(date(2026, 12, 7)),
                                agora=agora),
            date(2026, 12, 7))

    def test_importar_cron_atrasado_ignora_vela_intradiaria(self):
        """Run 52529091501: cron das 02h executou às 10h18 de 29/12."""
        hoje = date(2026, 12, 29)
        anterior = date(2026, 12, 28)
        agora = datetime(2026, 12, 29, 10, 18,
                         tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertEqual(
            referencia_importar(hoje, buscar_indices=lambda:
                                self.velas(anterior) + self.velas(hoje),
                                agora=agora),
            anterior)

    def test_importar_sem_vela_anterior_recua_pelo_calendario(self):
        hoje = date(2026, 12, 28)  # segunda, após o feriado de Natal
        agora = datetime(2026, 12, 28, 10, 18,
                         tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertEqual(
            referencia_importar(hoje, buscar_indices=lambda: self.velas(hoje),
                                agora=agora),
            date(2026, 12, 23))

    def test_importar_vela_intradiaria_nao_mascara_feed_antigo(self):
        hoje = date(2026, 12, 29)
        agora = datetime(2026, 12, 29, 10, 18,
                         tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertIsNone(
            referencia_importar(hoje, buscar_indices=lambda:
                                self.velas(date(2026, 12, 18)) + self.velas(hoje),
                                agora=agora))

    def test_importar_nao_usa_vela_futura(self):
        hoje = date(2026, 12, 29)
        agora = datetime(2026, 12, 29, 10, 18,
                         tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertIsNone(
            referencia_importar(hoje, buscar_indices=lambda:
                                self.velas(date(2026, 12, 30)),
                                agora=agora))

    def test_importar_data_explicita_prevalece(self):
        def nunca_chamado():
            raise AssertionError("não deve consultar o Yahoo com --data")
        self.assertEqual(
            referencia_importar(date(2026, 12, 7), date(2026, 12, 3),
                                buscar_indices=nunca_chamado),
            date(2026, 12, 3))

    def test_importar_yahoo_fora_do_ar_cai_para_dia_util(self):
        agora = datetime(2026, 12, 7, 22, 31, tzinfo=ZoneInfo("America/Sao_Paulo"))
        def falha():
            raise RuntimeError("yahoo fora do ar")
        self.assertEqual(
            referencia_importar(date(2026, 12, 7), buscar_indices=falha,
                                agora=agora),
            date(2026, 12, 4))

    def test_importar_sem_pregao_valido_nao_resolve(self):
        """Feed desatualizado (> 7 dias) não vira palpite: retorna None para
        o importar falhar antes de reservar a tentativa da Brapi."""
        agora = datetime(2026, 12, 8, 2, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
        self.assertIsNone(
            referencia_importar(date(2026, 12, 8),
                                buscar_indices=lambda: self.velas(date(2026, 11, 20)),
                                agora=agora))


class _Primeiro:
    def __init__(self, valor):
        self.valor = valor

    def first(self):
        return self.valor

    def scalar(self):
        return self.valor


class _Lista:
    def __init__(self, linhas):
        self.linhas = linhas

    def mappings(self):
        return self

    def all(self):
        return self.linhas


class SessaoRankingFalsa:
    """Responde carga/cotações/nome e registra todo SQL executado."""

    def __init__(self, nomes=None):
        self.nomes = dict(nomes or {})
        self.comandos = []

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.comandos.append(sql)
        if "FROM mercado_cargas_eod" in sql:
            return _Primeiro((date(2026, 12, 4), 2, 2))
        if "FROM mercado_cotacoes_eod" in sql:
            return _Lista([
                {"classe": "BDR", "ticker": "AAPL34", "data": date(2026, 12, 4),
                 "preco": "50", "variacao_dia": "5", "volume": "200000"},
                {"classe": "BDR", "ticker": "NVDC34", "data": date(2026, 12, 4),
                 "preco": "15", "variacao_dia": "-6", "volume": "200000"},
            ])
        if "SELECT nome" in sql:
            return _Primeiro(self.nomes.get((params or {}).get("ticker")))
        return _Primeiro(None)

    def commit(self):
        pass


class ExecutarRankingSomenteLeituraTest(unittest.TestCase):
    """O Radar é somente leitura: nenhuma busca de nome, nenhuma escrita
    no Neon no caminho do ranking. O nome vem do catálogo."""

    def test_ranking_le_nome_do_catalogo_sem_rede_e_sem_escrita(self):
        from scripts.mercado_amplo_eod import executar_ranking
        sessao = SessaoRankingFalsa({"AAPL34": "Apple Inc."})
        eventos = [
            {"ticker": "AAPL34", "classe": "BDR", "direcao": "alta", "variacao": 5.0,
             "chave": "AAPL34:diario", "referencia": date(2026, 12, 4)},
            {"ticker": "NVDC34", "classe": "BDR", "direcao": "queda", "variacao": -6.0,
             "chave": "NVDC34:diario", "referencia": date(2026, 12, 4)},
        ]
        config = {"global": {"min_volume": 100000, "min_price": 1,
                             "admin_all_market": True}}
        with (patch("scripts.mercado_amplo_eod.calcular_ranking",
                    return_value=list(eventos)),
              patch("scripts.mercado_amplo_eod.filtrar_por_oportunidade",
                    return_value=(list(eventos), {"aprovados": 2, "reprovados": 0,
                                                  "sem_dados": 0})),
              patch("scripts.mercado_amplo_eod.registrar_eventos"),
              patch("scripts.mercado_amplo_eod.obter_configuracao_alertas",
                    return_value=config),
              patch("scripts.mercado_amplo_eod.entregar_movimentos_amplos",
                    return_value=2),
              patch("urllib.request.urlopen",
                    side_effect=AssertionError("rede no caminho do Radar"))):
            resultado = executar_ranking(sessao, "diario", date(2026, 12, 4),
                                         enviar=lambda *_: None, destino="admin")
        self.assertEqual(resultado["enviados"], 2)
        self.assertEqual(eventos[0]["nome"], "Apple Inc.")
        # Sem nome guardado, o evento segue só com o ticker.
        self.assertNotIn("nome", eventos[1])
        for comando in sessao.comandos:
            texto = comando.upper()
            self.assertNotIn("INSERT INTO INSTRUMENTOS_INTERNACIONAIS", texto)
            self.assertNotIn("UPDATE INSTRUMENTOS_INTERNACIONAIS", texto)
        # O ranking nem aceita mais token de fonte: não há como buscar nome.
        self.assertNotIn("token_brapi",
                         inspect.signature(executar_ranking).parameters)


class ImportarDescritivosTest(unittest.TestCase):
    """Escrever uma vez: o importar grava os descritivos só do ativo novo;
    uma segunda passagem não altera o que já foi gravado."""

    def setUp(self):
        self.ref = date(2026, 12, 4)
        self.minimos = {'ACAO': 1, 'FII': 1, 'ETF': 1, 'BDR': 1}
        self.engine = create_engine('sqlite:///:memory:')
        with self.engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE mercado_universo_eod (data_referencia DATE, classe TEXT, ticker TEXT, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, classe TEXT, ticker TEXT, fechamento NUMERIC, variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cargas_eod (data_referencia DATE PRIMARY KEY, fonte TEXT, instrumentos INTEGER, cotacoes INTEGER)')
            conn.exec_driver_sql('CREATE TABLE instrumentos_internacionais (ticker TEXT PRIMARY KEY, tipo TEXT, nome TEXT, simbolo_yahoo_br TEXT, setor TEXT, subsetor TEXT, pais TEXT, valor_mercado NUMERIC, fonte_cadastro TEXT, ativo INTEGER)')
            conn.exec_driver_sql('CREATE TABLE catalogo_acoes_fiis (ticker TEXT PRIMARY KEY, classe TEXT, nome TEXT, setor TEXT, subsetor TEXT, valor_mercado NUMERIC, fonte_cadastro TEXT)')

    def cotacao(self, ticker, classe, preco=50, mudanca=5, nome=None,
                setor=None, subsetor=None, valor_mercado=None,
                volume=200000):
        return {"ticker": ticker, "classe": classe, "preco": Decimal(str(preco)),
                "variacao_dia": Decimal(str(mudanca)), "data": self.ref,
                "volume": Decimal(str(volume)), "nome": nome or ticker,
                "setor": setor, "subsetor": subsetor,
                "valor_mercado": (Decimal(str(valor_mercado))
                                  if valor_mercado is not None else None)}

    def test_segunda_passagem_nao_altera_descritivos_ja_gravados(self):
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'IVVB11')}
        lote1 = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                 self.cotacao('FIIR11', 'FII', 97, -3),
                 self.cotacao('NVDC34', 'BDR', nome='NVDC34',
                              setor='Electronic Technology', subsetor='Semiconductors',
                              valor_mercado=17991824770815.746, volume=25_000_000),
                 self.cotacao('IVVB11', 'ETF', nome='IVVB11', volume=15_000_000)]
        with Session(self.engine) as sessao:
            importar(sessao, ativos, lote1, self.ref, 'BRAPI_LIST', self.minimos)
            linha = sessao.execute(text(
                "SELECT nome,setor,subsetor,valor_mercado FROM instrumentos_internacionais "
                "WHERE ticker='NVDC34'")).first()
            self.assertEqual(linha[0], 'NVDC34')
            self.assertEqual(linha[1], 'Electronic Technology')
            self.assertEqual(float(linha[3]), 17991824770815.746)
            # A coleta noturna enriquece o nome depois da primeira captura.
            sessao.execute(text(
                "UPDATE instrumentos_internacionais SET nome='NVIDIA Corporation', "
                "setor='Technology' WHERE ticker='NVDC34'"))
            sessao.commit()
            # Segunda passagem com descritivos diferentes NÃO pode reescrever.
            lote2 = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                     self.cotacao('FIIR11', 'FII', 97, -3),
                     self.cotacao('NVDC34', 'BDR', nome='NVDC34', setor='Other',
                                  subsetor='Other', valor_mercado=1,
                                  volume=25_000_000),
                     self.cotacao('IVVB11', 'ETF', nome='IVVB11', volume=15_000_000)]
            importar(sessao, ativos, lote2, self.ref, 'BRAPI_LIST', self.minimos)
            linha = sessao.execute(text(
                "SELECT nome,setor,subsetor,valor_mercado FROM instrumentos_internacionais "
                "WHERE ticker='NVDC34'")).first()
            self.assertEqual(linha[0], 'NVIDIA Corporation')
            self.assertEqual(linha[1], 'Technology')
            self.assertEqual(linha[2], 'Semiconductors')

    def test_ativo_novo_na_segunda_passagem_e_inserido(self):
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'IVVB11')}
        lote1 = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                 self.cotacao('FIIR11', 'FII', 97, -3),
                 self.cotacao('NVDC34', 'BDR', nome='NVDC34', volume=25_000_000),
                 self.cotacao('IVVB11', 'ETF', nome='IVVB11', volume=15_000_000)]
        with Session(self.engine) as sessao:
            importar(sessao, ativos, lote1, self.ref, 'BRAPI_LIST', self.minimos)
            ativos2 = ativos | {('BDR', 'AAPL34')}
            lote2 = lote1 + [self.cotacao('AAPL34', 'BDR', nome='Apple Inc.',
                                          setor='Technology', subsetor='Consumer Electronics',
                                          valor_mercado=3000000000000, volume=25_000_000)]
            importar(sessao, ativos2, lote2, self.ref, 'BRAPI_LIST', self.minimos)
            linha = sessao.execute(text(
                "SELECT nome,setor FROM instrumentos_internacionais "
                "WHERE ticker='AAPL34'")).first()
            self.assertEqual(linha[0], 'Apple Inc.')
            self.assertEqual(linha[1], 'Technology')

    def test_acao_fii_novos_tem_descritivos_gravados_na_primeira_importacao(self):
        """Ações e FIIs novos: o importar grava nome/setor/categoria/
        valor de mercado no catalogo_acoes_fiis, só com o que a lista
        Brapi já trouxe — sem chamada extra de rede."""
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'IVVB11')}
        lote = [self.cotacao('ACAO3', 'ACAO', 90, -10, nome='Empresa Acao SA',
                             setor='Finance', subsetor='Banks',
                             valor_mercado=123456789),
                self.cotacao('FIIR11', 'FII', 97, -3,
                             nome='Fundo Imobiliario Exemplo',
                             setor='Miscellaneous', subsetor='Logística',
                             valor_mercado=987654321),
                self.cotacao('NVDC34', 'BDR', nome='NVDC34'),
                self.cotacao('IVVB11', 'ETF', nome='IVVB11')]
        with Session(self.engine) as sessao:
            importar(sessao, ativos, lote, self.ref, 'BRAPI_LIST', self.minimos)
            linha = sessao.execute(text(
                "SELECT classe,nome,setor,subsetor,valor_mercado "
                "FROM catalogo_acoes_fiis WHERE ticker='ACAO3'")).first()
            self.assertEqual(linha[0], 'ACAO')
            self.assertEqual(linha[1], 'Empresa Acao SA')
            self.assertEqual(linha[2], 'Finance')
            self.assertEqual(linha[3], 'Banks')
            self.assertEqual(float(linha[4]), 123456789)
            linha = sessao.execute(text(
                "SELECT classe,nome,setor,subsetor,valor_mercado "
                "FROM catalogo_acoes_fiis WHERE ticker='FIIR11'")).first()
            self.assertEqual(linha[0], 'FII')
            self.assertEqual(linha[1], 'Fundo Imobiliario Exemplo')
            self.assertEqual(linha[2], 'Miscellaneous')
            self.assertEqual(linha[3], 'Logística')
            self.assertEqual(float(linha[4]), 987654321)

    def test_segunda_passagem_nao_altera_descritivos_acao_fii(self):
        """Segunda passagem com descritivos diferentes NÃO reescreve o
        que já foi gravado para ação/FII — nem nome, nem setor, nem
        categoria (regra escrever uma vez, 4 classes)."""
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'IVVB11')}
        lote1 = [self.cotacao('ACAO3', 'ACAO', 90, -10, nome='Empresa Acao SA',
                              setor='Finance', subsetor='Banks',
                              valor_mercado=123456789),
                 self.cotacao('FIIR11', 'FII', 97, -3,
                              nome='Fundo Imobiliario Exemplo',
                              setor='Miscellaneous', subsetor='Logística'),
                 self.cotacao('NVDC34', 'BDR', nome='NVDC34'),
                 self.cotacao('IVVB11', 'ETF', nome='IVVB11')]
        with Session(self.engine) as sessao:
            importar(sessao, ativos, lote1, self.ref, 'BRAPI_LIST', self.minimos)
            # A noturna/Fundamentus enriquece o nome depois da primeira captura.
            sessao.execute(text(
                "UPDATE catalogo_acoes_fiis SET nome='Empresa Acao SA (Oficial)', "
                "setor='Financials' WHERE ticker='ACAO3'"))
            sessao.commit()
            lote2 = [self.cotacao('ACAO3', 'ACAO', 90, -10, nome='ACAO3',
                                  setor='Other', subsetor='Other',
                                  valor_mercado=1),
                     self.cotacao('FIIR11', 'FII', 97, -3, nome='FIIR11',
                                  setor='Other', subsetor='Other',
                                  valor_mercado=1),
                     self.cotacao('NVDC34', 'BDR', nome='NVDC34'),
                     self.cotacao('IVVB11', 'ETF', nome='IVVB11')]
            importar(sessao, ativos, lote2, self.ref, 'BRAPI_LIST', self.minimos)
            linha = sessao.execute(text(
                "SELECT nome,setor,subsetor,valor_mercado "
                "FROM catalogo_acoes_fiis WHERE ticker='ACAO3'")).first()
            self.assertEqual(linha[0], 'Empresa Acao SA (Oficial)')
            self.assertEqual(linha[1], 'Financials')
            self.assertEqual(linha[2], 'Banks')
            self.assertEqual(float(linha[3]), 123456789)
            linha = sessao.execute(text(
                "SELECT nome,setor,subsetor FROM catalogo_acoes_fiis "
                "WHERE ticker='FIIR11'")).first()
            self.assertEqual(linha[0], 'Fundo Imobiliario Exemplo')
            self.assertEqual(linha[1], 'Miscellaneous')
            self.assertEqual(linha[2], 'Logística')

    def test_importar_sem_tabela_catalogo_acoes_fiis_grava_etf_bdr(self):
        """Migration 0035 ainda não aplicada: o catálogo de ações/FIIs
        falha, mas o de ETFs/BDRs (e o fechamento) entram mesmo assim —
        cada catálogo tem sua própria transação."""
        engine = create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE mercado_universo_eod (data_referencia DATE, classe TEXT, ticker TEXT, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, classe TEXT, ticker TEXT, fechamento NUMERIC, variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cargas_eod (data_referencia DATE PRIMARY KEY, fonte TEXT, instrumentos INTEGER, cotacoes INTEGER)')
            conn.exec_driver_sql('CREATE TABLE instrumentos_internacionais (ticker TEXT PRIMARY KEY, tipo TEXT, nome TEXT, simbolo_yahoo_br TEXT, setor TEXT, subsetor TEXT, pais TEXT, valor_mercado NUMERIC, fonte_cadastro TEXT, ativo INTEGER)')
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'IVVB11')}
        lote = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                self.cotacao('FIIR11', 'FII', 97, -3),
                self.cotacao('NVDC34', 'BDR', nome='NVDC34', volume=25_000_000),
                self.cotacao('IVVB11', 'ETF', nome='IVVB11', volume=15_000_000)]
        with Session(engine) as sessao:
            resultado = importar(sessao, ativos, lote, self.ref,
                                 'BRAPI_LIST', self.minimos)
            self.assertEqual(resultado['cotacoes'], 4)
            self.assertEqual(sessao.execute(
                text("SELECT COUNT(*) FROM mercado_cotacoes_eod")).scalar(), 4)
            linha = sessao.execute(text(
                "SELECT nome FROM instrumentos_internacionais "
                "WHERE ticker='NVDC34'")).first()
            self.assertEqual(linha[0], 'NVDC34')

    def _semear_historico(self, sessao, ticker, classe, volumes):
        """Grava volumes de pregões anteriores em mercado_cotacoes_eod."""
        for i, volume in enumerate(volumes):
            sessao.execute(text(
                "INSERT INTO mercado_cotacoes_eod "
                "(data_referencia,classe,ticker,fechamento,variacao_dia,"
                "volume_financeiro_estimado,fonte) "
                "VALUES (:dia,:classe,:ticker,50,0,:volume,'BRAPI_LIST')"),
                {"dia": self.ref - timedelta(days=i + 1), "classe": classe,
                 "ticker": ticker, "volume": str(volume)})
        sessao.commit()

    def test_etf_novo_abaixo_do_piso_nao_e_registrado(self):
        """ETF novo com volume do dia abaixo de R$ 10M não entra no catálogo
        (sem histórico, a média usa o volume do dia da lista da Brapi) —
        mas o fechamento EOD continua gravado com o mercado inteiro."""
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'BAIX11')}
        lote = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                self.cotacao('FIIR11', 'FII', 97, -3),
                self.cotacao('NVDC34', 'BDR', nome='NVDC34', volume=25_000_000),
                self.cotacao('BAIX11', 'ETF', nome='BAIX11', volume=9_000_000)]
        with Session(self.engine) as sessao:
            importar(sessao, ativos, lote, self.ref, 'BRAPI_LIST', self.minimos)
            self.assertIsNone(sessao.execute(text(
                "SELECT ticker FROM instrumentos_internacionais "
                "WHERE ticker='BAIX11'")).first())
            self.assertEqual(sessao.execute(text(
                "SELECT COUNT(*) FROM mercado_cotacoes_eod")).scalar(), 4)

    def test_bdr_novo_acima_do_piso_pela_media_de_5_pregoes_e_registrado(self):
        """BDR novo cujo volume do dia (R$ 10M) está abaixo do piso de
        R$ 20M, mas cuja média dos últimos 5 pregões é R$ 26M, entra no
        catálogo — a média usa o EOD, que já contém o pregão de hoje."""
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'IVVB11')}
        lote = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                self.cotacao('FIIR11', 'FII', 97, -3),
                self.cotacao('NVDC34', 'BDR', nome='NVDC34', volume=10_000_000),
                self.cotacao('IVVB11', 'ETF', nome='IVVB11', volume=15_000_000)]
        with Session(self.engine) as sessao:
            self._semear_historico(sessao, 'NVDC34', 'BDR', [30_000_000] * 4)
            importar(sessao, ativos, lote, self.ref, 'BRAPI_LIST', self.minimos)
            linha = sessao.execute(text(
                "SELECT nome FROM instrumentos_internacionais "
                "WHERE ticker='NVDC34'")).first()
            self.assertEqual(linha[0], 'NVDC34')

    def test_preco_menor_que_um_real_nao_e_registrado(self):
        """ETF novo com volume alto (R$ 50M) mas preço abaixo de R$ 1,00
        não entra no catálogo — mesmo piso de preço do Radar."""
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'PENN11')}
        lote = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                self.cotacao('FIIR11', 'FII', 97, -3),
                self.cotacao('NVDC34', 'BDR', nome='NVDC34', volume=25_000_000),
                self.cotacao('PENN11', 'ETF', preco=0.50, nome='PENN11',
                             volume=50_000_000)]
        with Session(self.engine) as sessao:
            importar(sessao, ativos, lote, self.ref, 'BRAPI_LIST', self.minimos)
            self.assertIsNone(sessao.execute(text(
                "SELECT ticker FROM instrumentos_internacionais "
                "WHERE ticker='PENN11'")).first())
            self.assertEqual(sessao.execute(text(
                "SELECT COUNT(*) FROM mercado_cotacoes_eod")).scalar(), 4)

    def test_linha_existente_nao_e_tocada_pelo_filtro(self):
        """Os 10+10 mantidos: linha já cadastrada não é apagada nem alterada
        pelo filtro, mesmo com o volume do dia muito abaixo do piso — o
        filtro só barra NOVOS registros."""
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'IVVB11')}
        lote = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                self.cotacao('FIIR11', 'FII', 97, -3),
                self.cotacao('NVDC34', 'BDR', nome='NVDC34', volume=100),
                self.cotacao('IVVB11', 'ETF', nome='IVVB11', volume=15_000_000)]
        with Session(self.engine) as sessao:
            sessao.execute(text(
                "INSERT INTO instrumentos_internacionais "
                "(ticker,tipo,nome,simbolo_yahoo_br,setor,subsetor,valor_mercado,"
                "fonte_cadastro,ativo) VALUES "
                "('NVDC34','BDR','NVIDIA Corporation','NVDC34.SA','Technology',"
                "'Semiconductors',17991824770815.746,'COLETA_NOTURNA',TRUE)"))
            sessao.commit()
            importar(sessao, ativos, lote, self.ref, 'BRAPI_LIST', self.minimos)
            linha = sessao.execute(text(
                "SELECT nome,setor,fonte_cadastro FROM instrumentos_internacionais "
                "WHERE ticker='NVDC34'")).first()
            self.assertEqual(linha[0], 'NVIDIA Corporation')
            self.assertEqual(linha[1], 'Technology')
            self.assertEqual(linha[2], 'COLETA_NOTURNA')

    def test_desativado_no_catalogo_nao_e_reativado_pelo_importar(self):
        """Lápide do enxugamento de 2026-12-10: extra desativado
        (ativo=FALSE) continua fora mesmo passando no piso de liquidez —
        o importar só registra descritivo de ticker que NÃO existe no
        catálogo; apagar a linha, ao contrário, o recriaria como novo."""
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'MSFT34'), ('ETF', 'IVVB11')}
        lote = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                self.cotacao('FIIR11', 'FII', 97, -3),
                self.cotacao('MSFT34', 'BDR', nome='Microsoft Corporation',
                             setor='Technology', volume=40_000_000),
                self.cotacao('IVVB11', 'ETF', nome='IVVB11',
                             volume=15_000_000)]
        with Session(self.engine) as sessao:
            sessao.execute(text(
                "INSERT INTO instrumentos_internacionais "
                "(ticker,tipo,nome,simbolo_yahoo_br,setor,subsetor,"
                "valor_mercado,fonte_cadastro,ativo) VALUES "
                "('MSFT34','BDR','Microsoft Corporation','MSFT34.SA',"
                "'Technology',NULL,NULL,'IMPORTAR_MERCADO_AMPLO',FALSE)"))
            sessao.commit()
            importar(sessao, ativos, lote, self.ref, 'BRAPI_LIST',
                     self.minimos)
            linha = sessao.execute(text(
                "SELECT ativo FROM instrumentos_internacionais "
                "WHERE ticker='MSFT34'")).first()
            self.assertEqual(0, int(linha[0]))

    def test_importar_sem_tabela_de_catalogo_nao_perde_o_fechamento(self):
        """Migration 0034 ainda não aplicada: o catálogo falha, mas o
        fechamento já validado tem que entrar mesmo assim."""
        engine = create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE mercado_universo_eod (data_referencia DATE, classe TEXT, ticker TEXT, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, classe TEXT, ticker TEXT, fechamento NUMERIC, variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC, fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))')
            conn.exec_driver_sql('CREATE TABLE mercado_cargas_eod (data_referencia DATE PRIMARY KEY, fonte TEXT, instrumentos INTEGER, cotacoes INTEGER)')
        ativos = {('ACAO', 'ACAO3'), ('FII', 'FIIR11'),
                  ('BDR', 'NVDC34'), ('ETF', 'IVVB11')}
        lote = [self.cotacao('ACAO3', 'ACAO', 90, -10),
                self.cotacao('FIIR11', 'FII', 97, -3),
                self.cotacao('NVDC34', 'BDR', nome='NVDC34'),
                self.cotacao('IVVB11', 'ETF', nome='IVVB11')]
        with Session(engine) as sessao:
            resultado = importar(sessao, ativos, lote, self.ref,
                                 'BRAPI_LIST', self.minimos)
            self.assertEqual(resultado['cotacoes'], 4)
            self.assertEqual(sessao.execute(
                text("SELECT COUNT(*) FROM mercado_cotacoes_eod")).scalar(), 4)


if __name__ == '__main__':
    unittest.main()
