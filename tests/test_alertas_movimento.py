import unittest
from datetime import date
from unittest.mock import Mock
from services.alertas_movimento import ler_movimentos, calcular_alertas
from services.configuracoes_alertas import normalizar_configuracao

class HistoricoTest(unittest.TestCase):
    def test_diario_sem_preco_anterior_nao_alerta(self):
        session=Mock(); session.execute.return_value.mappings.return_value.all.return_value=[
            {"ticker":"MXRF11","dia":date(2026,12,3),"preco":9.4}]
        self.assertEqual(ler_movimentos(session,"FII","diario",date(2026,12,3)),[])

    def test_semanal_exige_referencia_de_uma_semana(self):
        session=Mock(); session.execute.return_value.mappings.return_value.all.return_value=[
            {"ticker":"MXRF11","dia":date(2026,12,3),"preco":9},
            {"ticker":"MXRF11","dia":date(2026,12,2),"preco":10},
            {"ticker":"MXRF11","dia":date(2026,11,26),"preco":10}]
        linhas=ler_movimentos(session,"FII","semanal",date(2026,12,3))
        self.assertEqual(linhas[0]["data_anterior"],date(2026,11,26))

if __name__ == '__main__': unittest.main()
