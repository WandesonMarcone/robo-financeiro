import unittest
from services.entrega_movimentos import selecionar_resumo_semanal, mensagem_diaria, mensagem_semanal

class EntregaMovimentosTest(unittest.TestCase):
    def test_duas_altas_e_duas_quedas_por_classe(self):
        eventos=[{"ticker":f"AC{i}3","classe":"ACAO","direcao":"queda","variacao":-i} for i in range(1,5)]
        eventos += [{"ticker":f"FI{i}11","classe":"FII","direcao":"alta","variacao":i} for i in range(1,5)]
        resumo=selecionar_resumo_semanal(eventos)
        self.assertEqual([e["ticker"] for e in resumo],["AC43","AC33","FI411","FI311"])
        self.assertIn("Nem tudo que cai é ouro",mensagem_semanal(resumo))
    def test_mensagem_diaria(self):
        msg=mensagem_diaria({"ticker":"MXRF11","classe":"FII","direcao":"queda",
          "variacao":-6.0,"referencia":"2026-12-03","preco_anterior":10,"preco_atual":9.4})
        self.assertIn("MXRF11  -6.00%",msg)
        self.assertIn("De R$ 10.00 para R$ 9.40",msg)

if __name__=='__main__': unittest.main()
