import io
import json
import unittest
from datetime import date
from urllib.parse import parse_qs, urlparse

from services.brapi_mercado_amplo import buscar_lote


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
                     'fii': [('MXRF11', 10, 4)]}[subtipo]
            dados = {'totalCount': len(itens), 'hasNextPage': False,
                     'requestedAt': '2026-12-05T02:00:00Z',
                     'stocks': [{'stock': ticker, 'close': preco, 'change': mudanca,
                                 'volume': 10000, 'subType': subtipo}
                                for ticker, preco, mudanca in itens]}
        return Resposta(json.dumps(dados).encode())

    def test_cinco_chamadas_sem_consulta_por_ativo(self):
        ativos, cotacoes = buscar_lote(self.pregao, token='token-teste', abrir=self.abrir)
        self.assertEqual(ativos, {('ACAO', 'PETR4'), ('ACAO', 'SANB11'), ('FII', 'MXRF11')})
        self.assertEqual(len(cotacoes), 3)
        self.assertNotIn(('ACAO', 'PETR4F'), ativos)
        self.assertEqual(len(self.chamadas), 5)
        self.assertEqual(sum('Authorization' in req.headers for req in self.chamadas), 1)
        self.assertEqual(cotacoes[0]['volume'], 300000)

    def test_pregao_antigo_bloqueia_envio(self):
        with self.assertRaisesRegex(ValueError, 'não é'):
            buscar_lote(date(2026, 12, 5), token='token-teste', abrir=self.abrir)
        self.assertEqual(len(self.chamadas), 1)

    def test_sem_token_nao_faz_requisicao(self):
        with self.assertRaisesRegex(RuntimeError, 'BRAPI_TOKEN'):
            buscar_lote(self.pregao, token='', abrir=self.abrir)
        self.assertFalse(self.chamadas)


if __name__ == '__main__':
    unittest.main()
