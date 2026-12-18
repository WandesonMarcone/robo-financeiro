import io
import json
import unittest
import urllib.error
from datetime import date
from urllib.parse import parse_qs, urlparse

from services.brapi_mercado_amplo import _json_get, buscar_lote


class Resposta(io.BytesIO):
    status = 200


class BrapiMercadoAmploTest(unittest.TestCase):
    def setUp(self):
        self.chamadas = []
        self.pregao = date(2026, 12, 4)

    def abrir(self, requisicao, timeout):
        self.chamadas.append(requisicao)
        caminho = urlparse(requisicao.full_url)
        if caminho.path.startswith('/api/quote/') and caminho.path != '/api/quote/list':
            ticker = caminho.path.rsplit('/', 1)[1]
            valor = 30 if ticker == 'PETR4' else 10
            mudanca = -5 if ticker == 'PETR4' else 4
            dados = {'results': [{'symbol': ticker, 'regularMarketTime': '2026-12-04T20:00:00Z',
                                 'regularMarketPrice': valor,
                                 'regularMarketChangePercent': mudanca}]}
        else:
            subtipo = parse_qs(caminho.query)['subType'][0]
            itens = {'stock': [('PETR4', 30, -5), ('PETR4F', 30, -5)], 'unit': [('SANB11', 20, 3)],
                     'fii': [('MXRF11', 10, 4)], 'etf': [('IVVB11', 100, -6)],
                     'bdr': [('AAPL34', 50, 5)]}[subtipo]
            descritivos = {'AAPL34': {'name': 'Apple Inc.', 'sector': 'Technology',
                                      'subsector': 'Consumer Electronics',
                                      'market_cap': 3000000000000},
                           'IVVB11': {'name': 'IVVB11', 'sector': None,
                                      'subsector': None, 'market_cap': None}}
            dados = {'totalCount': len(itens), 'hasNextPage': False,
                     'stocks': [{'stock': ticker, 'close': preco, 'change': mudanca,
                                 'volume': 10000, 'subType': subtipo,
                                 **descritivos.get(ticker, {})}
                                for ticker, preco, mudanca in itens]}
        return Resposta(json.dumps(dados).encode())

    def test_seis_chamadas_publicas_sem_consulta_por_ativo(self):
        """Radar unificado: a lista traz as 4 classes (5 subtipos) e
        nenhuma chamada é autenticada (cota zerada não derruba o Radar)."""
        ativos, cotacoes = buscar_lote(self.pregao, abrir=self.abrir)
        self.assertEqual(ativos, {('ACAO', 'PETR4'), ('ACAO', 'SANB11'), ('FII', 'MXRF11'),
                                  ('ETF', 'IVVB11'), ('BDR', 'AAPL34')})
        self.assertEqual(len(cotacoes), 5)
        self.assertNotIn(('ACAO', 'PETR4F'), ativos)
        self.assertEqual(len(self.chamadas), 6)
        self.assertEqual(sum('Authorization' in req.headers for req in self.chamadas), 0)
        self.assertEqual(cotacoes[0]['volume'], 300000)

    def test_lista_traz_descritivos_para_a_primeira_captura(self):
        """Escrever uma vez: a lista já traz nome/setor/categoria/valor
        de mercado; o importar grava isso no catálogo só para ativo novo."""
        _ativos, cotacoes = buscar_lote(self.pregao, abrir=self.abrir)
        por_ticker = {c['ticker']: c for c in cotacoes}
        bdr = por_ticker['AAPL34']
        self.assertEqual(bdr['nome'], 'Apple Inc.')
        self.assertEqual(bdr['setor'], 'Technology')
        self.assertEqual(bdr['subsetor'], 'Consumer Electronics')
        self.assertEqual(bdr['valor_mercado'], 3000000000000)
        etf = por_ticker['IVVB11']
        # Nome igual ao ticker volta como ticker: a coleta noturna
        # resolve o nome real quando visitar o ativo.
        self.assertEqual(etf['nome'], 'IVVB11')
        self.assertIsNone(etf['setor'])
        self.assertIsNone(etf['valor_mercado'])

    def test_pregao_antigo_bloqueia_envio(self):
        with self.assertRaisesRegex(ValueError, 'não é'):
            buscar_lote(date(2026, 12, 5), abrir=self.abrir)
        self.assertEqual(len(self.chamadas), 1)

    def test_lista_sem_requested_at_aceita(self):
        # Regressão 18/12/2026: /quote/list não traz requestedAt em
        # nenhuma classe (só /quote/{ticker} traz); exigir o campo
        # recusou o pregão de 17/12 e derrubou importar + diário.
        # A âncora da data é a sentinela PETR4.
        ativos, cotacoes = buscar_lote(self.pregao, abrir=self.abrir)
        self.assertIn(('FII', 'MXRF11'), ativos)
        self.assertEqual(len(cotacoes), 5)

    def test_requested_at_antigo_quando_presente_recusa(self):
        base = self.abrir

        def abrir(requisicao, timeout):
            resposta = base(requisicao, timeout)
            dados = json.loads(resposta.getvalue())
            if 'stocks' in dados:
                dados['requestedAt'] = '2026-12-03T02:00:00Z'
            return Resposta(json.dumps(dados).encode())

        with self.assertRaisesRegex(ValueError, 'desatualizada'):
            buscar_lote(self.pregao, abrir=abrir)

    def test_lista_divergente_da_sentinela_recusa(self):
        base = self.abrir

        def abrir(requisicao, timeout):
            resposta = base(requisicao, timeout)
            dados = json.loads(resposta.getvalue())
            for item in dados.get('stocks', []):
                if item['stock'] == 'PETR4':
                    item['close'] = 31  # lista de outro pregão
            return Resposta(json.dumps(dados).encode())

        with self.assertRaisesRegex(ValueError, 'diverge'):
            buscar_lote(self.pregao, abrir=abrir)


class BrapiRetryTest(unittest.TestCase):
    """Regressão da run 47527976170 (05/12): erro HTTP transitório da Brapi
    não pode derrubar o importar — até 3 tentativas com backoff."""

    def setUp(self):
        self.pregao = date(2026, 12, 4)
        self.tentativas = 0
        self.esperas = []
        self.base = BrapiMercadoAmploTest()
        self.base.setUp()

    def abrir_com_falhas(self, falhas, codigo=500):
        estado = {"restam": falhas}

        def abrir(requisicao, timeout):
            self.tentativas += 1
            if estado["restam"] > 0:
                estado["restam"] -= 1
                raise urllib.error.HTTPError(
                    requisicao.full_url, codigo, "erro transitório", None, None)
            return self.base.abrir(requisicao, timeout)

        return abrir

    def test_http_500_na_primeira_chamada_e_retentado(self):
        ativos, cotacoes = buscar_lote(
            self.pregao, abrir=self.abrir_com_falhas(1),
            dormir=self.esperas.append)
        self.assertEqual(ativos, {('ACAO', 'PETR4'), ('ACAO', 'SANB11'), ('FII', 'MXRF11'),
                                  ('ETF', 'IVVB11'), ('BDR', 'AAPL34')})
        self.assertEqual(len(cotacoes), 5)
        self.assertEqual(self.tentativas, 7)  # 6 chamadas + 1 retentativa
        self.assertEqual(self.esperas, [1])

    def test_http_404_nao_e_retentado(self):
        with self.assertRaises(urllib.error.HTTPError):
            buscar_lote(self.pregao, abrir=self.abrir_com_falhas(99, codigo=404),
                        dormir=self.esperas.append)
        self.assertEqual(self.tentativas, 1)
        self.assertEqual(self.esperas, [])

    def test_http_500_persistente_para_apos_tres_tentativas(self):
        with self.assertRaises(urllib.error.HTTPError):
            buscar_lote(self.pregao, abrir=self.abrir_com_falhas(99),
                        dormir=self.esperas.append)
        self.assertEqual(self.tentativas, 3)
        self.assertEqual(self.esperas, [1, 3])


class BrapiCotaAutenticadaTest(unittest.TestCase):
    """429/403 em chamada autenticada é cota esgotada: falha rápido, sem
    retentativa queimando slot. O Radar nem chama autenticado mais; isto
    protege os usos fora dele (ex.: nomes_internacionais)."""

    def abrir_com_erro(self, codigo):
        self.tentativas = 0

        def abrir(requisicao, timeout):
            self.tentativas += 1
            raise urllib.error.HTTPError(
                requisicao.full_url, codigo, "limite", None, None)

        return abrir

    def test_429_autenticado_nao_retenta(self):
        with self.assertRaisesRegex(RuntimeError, "cota autenticada esgotada"):
            _json_get("https://brapi.dev/api/quote/MXRF11", token="token-teste",
                      abrir=self.abrir_com_erro(429), dormir=lambda _s: None)
        self.assertEqual(self.tentativas, 1)

    def test_403_autenticado_nao_retenta(self):
        with self.assertRaisesRegex(RuntimeError, "cota autenticada esgotada"):
            _json_get("https://brapi.dev/api/quote/MXRF11", token="token-teste",
                      abrir=self.abrir_com_erro(403), dormir=lambda _s: None)
        self.assertEqual(self.tentativas, 1)

    def test_429_publico_segue_retentando(self):
        base = BrapiMercadoAmploTest()
        base.setUp()
        estado = {"restam": 1}

        def abrir(requisicao, timeout):
            if estado["restam"] > 0:
                estado["restam"] -= 1
                raise urllib.error.HTTPError(
                    requisicao.full_url, 429, "oscilação", None, None)
            return base.abrir(requisicao, timeout)

        ativos, _cotacoes = buscar_lote(date(2026, 12, 4), abrir=abrir,
                                        dormir=lambda _s: None)
        self.assertIn(("FII", "MXRF11"), ativos)

    def test_contador_chamado_antes_e_sem_reembolso(self):
        contadas = []
        with self.assertRaisesRegex(RuntimeError, "cota autenticada esgotada"):
            _json_get("https://brapi.dev/api/quote/MXRF11", token="token-teste",
                      abrir=self.abrir_com_erro(429), dormir=lambda _s: None,
                      antes_chamada_autenticada=lambda: contadas.append(1))
        self.assertEqual(len(contadas), 1)


class BrapiDescritivosTest(unittest.TestCase):
    """As 4 linhas de descritivos da PR #142, copiadas exatamente iguais:
    buscar_lote carrega nome/setor/subsetor/valor_mercado da lista."""

    def setUp(self):
        self.pregao = date(2026, 12, 4)

    def abrir(self, requisicao, timeout):
        caminho = urlparse(requisicao.full_url)
        if caminho.path.startswith('/api/quote/') and caminho.path != '/api/quote/list':
            ticker = caminho.path.rsplit('/', 1)[1]
            valor = 30 if ticker == 'PETR4' else 10
            mudanca = -5 if ticker == 'PETR4' else 4
            dados = {'results': [{'symbol': ticker, 'regularMarketTime': '2026-12-04T20:00:00Z',
                                 'regularMarketPrice': valor,
                                 'regularMarketChangePercent': mudanca}]}
        else:
            subtipo = parse_qs(caminho.query)['subType'][0]
            itens = {'stock': [('PETR4', 30, -5, 'Petroleo Brasileiro SA', 'Energia',
                                'Petróleo e Gás', 500000000000),
                               ('PETR4F', 30, -5, '', None, None, None)],
                     'unit': [('SANB11', 20, 3, '', 'Financeiro', 'Bancos', 90000000000)],
                     'fii': [('MXRF11', 10, 4, 'Maxi Renda FII', 'Imobiliário',
                              'Títulos e Valores Mobiliários', 8000000000)],
                     # A #142 inclui etf/bdr no SUBTIPOS: o mock precisa
                     # responder essas listas também (antes só stock/unit/fii).
                     'etf': [('BOVA11', 100, 2, 'ISHARES IBOVESPA FII', 'Índice',
                              'Ibovespa', 10000000000)],
                     'bdr': [('AAPL34', 50, 5, 'Apple Inc', 'Technology',
                              'Consumer Electronics', 200000000000)]}[subtipo]
            dados = {'totalCount': len(itens), 'hasNextPage': False,
                     'stocks': [{'stock': ticker, 'close': preco, 'change': mudanca,
                                 'volume': 10000, 'subType': subtipo, 'name': nome,
                                 'sector': setor, 'subsector': subsetor,
                                 'market_cap': valor_mercado}
                                for ticker, preco, mudanca, nome, setor, subsetor,
                                valor_mercado in itens]}
        return Resposta(json.dumps(dados).encode())

    def test_buscar_lote_carrega_descritivos_da_lista(self):
        _, cotacoes = buscar_lote(self.pregao, abrir=self.abrir)
        por_ticker = {c['ticker']: c for c in cotacoes}
        self.assertEqual(por_ticker['PETR4']['nome'], 'Petroleo Brasileiro SA')
        self.assertEqual(por_ticker['PETR4']['setor'], 'Energia')
        self.assertEqual(por_ticker['PETR4']['subsetor'], 'Petróleo e Gás')
        self.assertEqual(por_ticker['PETR4']['valor_mercado'], 500000000000)
        self.assertEqual(por_ticker['MXRF11']['nome'], 'Maxi Renda FII')
        self.assertEqual(por_ticker['MXRF11']['setor'], 'Imobiliário')
        # Nome vazio vira o ticker; setor ausente vira None.
        self.assertEqual(por_ticker['SANB11']['nome'], 'SANB11')
        self.assertEqual(por_ticker['SANB11']['setor'], 'Financeiro')
        # ETF/BDR também trazem descritivos da lista (4 classes da #142).
        self.assertEqual(por_ticker['BOVA11']['nome'], 'ISHARES IBOVESPA FII')
        self.assertEqual(por_ticker['AAPL34']['nome'], 'Apple Inc')


if __name__ == '__main__':
    unittest.main()
