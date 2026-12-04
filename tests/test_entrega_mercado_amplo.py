import unittest
from datetime import date
from unittest.mock import patch

from services.entrega_movimentos import entregar_movimentos_amplos


class Sessao:
    def execute(self, *_args, **_kwargs):
        return self

    def scalar(self):
        return None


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


if __name__ == '__main__':
    unittest.main()
