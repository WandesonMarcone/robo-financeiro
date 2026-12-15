import unittest
from datetime import date
from unittest.mock import patch

from services.entrega_movimentos import entregar_movimentos_amplos, mensagem_mercado_amplo


class Sessao:
    bind = None

    def execute(self, *_args, **_kwargs):
        return self

    def scalar(self):
        return None

    def first(self):
        return None

    def commit(self):
        pass


class EntregaAmplaTest(unittest.TestCase):
    def test_todos_os_elegiveis_sao_enviados_em_lotes_e_sem_cap(self):
        referencia = date(2026, 12, 4)
        eventos = [dict(chave=f'A{i}:diario', classe='ACAO', ticker=f'ACAO{i}',
                        direcao='queda', variacao=-5.0) for i in range(200)]
        mensagens = []

        def enviar_mock(_sessao, chaves, _destino, mensagem, _enviar):
            self.assertLessEqual(len(mensagem), 3500)
            mensagens.extend(chaves)
            return True

        with patch('services.entrega_movimentos.entregar', side_effect=enviar_mock):
            enviados = entregar_movimentos_amplos(Sessao(), eventos, 'admin',
                                                  'diario', referencia, lambda *_: None)
        self.assertEqual(enviados, 200)
        self.assertEqual(set(mensagens), {e['chave'] for e in eventos})
        self.assertGreater(len(mensagens), 2)

    def test_mensagem_traz_nome_da_empresa_do_bdr_e_secoes_etf_bdr(self):
        referencia = date(2026, 12, 4)
        eventos = [
            dict(ticker='ACAO3', classe='ACAO', direcao='queda', variacao=-5.0,
                 indicadores={'pl': 8, 'pvp': 1.1, 'dy': 0.08, 'roe': 0.14, 'liquidez': 9000000},
                 criterios_aprovados=['pl', 'pvp', 'dy', 'roe', 'liquidez']),
            dict(ticker='IVVB11', classe='ETF', direcao='queda', variacao=-6.0,
                 nome='ISHARES S&P 500', indicadores={'variacao': -6.0},
                 criterios_aprovados=['movimento']),
            dict(ticker='AAPL34', classe='BDR', direcao='alta', variacao=5.0,
                 nome='Apple Inc.', indicadores={'variacao': 5.0},
                 criterios_aprovados=['movimento']),
            dict(ticker='NVDC34', classe='BDR', direcao='queda', variacao=-7.0,
                 indicadores={'variacao': -7.0}, criterios_aprovados=['movimento']),
        ]
        mensagem = mensagem_mercado_amplo(eventos, 'diario', referencia)
        self.assertIn('ETFs', mensagem)
        self.assertIn('BDRs', mensagem)
        self.assertIn('AAPL34 — Apple Inc.  +5.00%', mensagem)
        self.assertIn('IVVB11 — ISHARES S&P 500  -6.00%', mensagem)
        # Sem nome resolvido, só o ticker (nunca um nome inventado).
        self.assertIn('NVDC34  -7.00%', mensagem)
        self.assertNotIn('NVDC34 —', mensagem)


if __name__ == '__main__':
    unittest.main()
