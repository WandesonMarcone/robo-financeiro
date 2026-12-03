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
        self.assertIn("De R$ 10,00 para R$ 9,40",msg)

if __name__=='__main__': unittest.main()

class TelegramHttpTest(unittest.TestCase):
    def test_envia_post_com_destino_e_texto(self):
        from unittest.mock import patch
        from services.entrega_movimentos import enviar_telegram
        from urllib.parse import parse_qs
        class Resposta:
            status=200
            def __enter__(self): return self
            def __exit__(self, *_): return False
        with patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN':'token_falso'}), patch('urllib.request.urlopen', return_value=Resposta()) as chamada:
            enviar_telegram('123', 'Resumo semanal')
        req=chamada.call_args.args[0]
        self.assertEqual(req.get_method(),'POST')
        self.assertEqual(parse_qs(req.data.decode()),{'chat_id':['123'],'text':['Resumo semanal']})
