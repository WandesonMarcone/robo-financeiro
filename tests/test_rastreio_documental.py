"""Casos de regressão da auditoria, sem serviços externos."""
from datetime import date
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from services.datas_documentais import data_fonte, coluna_data
from services.fila_documental import drenar
from services.rad_cvm import ler_rad, chave_ipe
from scripts.pauta_muse import candidato
from scripts.atraso_drive import medir
from fnet_scraper import FnetDownloader


def lote(fila, **extras):
    n = min(fila, 20)
    base = dict(fila=fila, lote=n, processados=n, salvo_drive=n,
                revisao=0, erros=0, adiados=0, notificados=0, itens=[], erro=None)
    return dict(base, **extras)


class TestRastreio(unittest.TestCase):
    def test_atraso_separa_dia_civil_e_duracao(self):
        dia, hora = data_fonte("21/12/2026 23:45")
        doc = SimpleNamespace(data_entrega=dia, entregue_em=hora,
                              drive_criado_em=data_fonte("2026-12-22T03:15:00Z")[1])
        self.assertEqual(medir(doc)["faixa"], "dia_seguinte")
        self.assertEqual(medir(doc)["horas"], 0.5)
        doc.entregue_em = None
        self.assertIsNone(medir(doc)["horas"])
        doc.data_entrega = None
        self.assertEqual(medir(doc)["faixa"], "sem_dados")

    def test_criacao_anterior_nao_conta_como_mesmo_dia(self):
        dia, hora = data_fonte("21/12/2026 19:45")
        doc = SimpleNamespace(data_entrega=dia, entregue_em=hora,
                              drive_criado_em=data_fonte("21/12/2026 19:00")[1])
        self.assertEqual(medir(doc)["faixa"], "verificar_reuso_ou_datas")

    def test_datas_independentes_da_ordem(self):
        campos = ["Data_Referencia", "Data_Entrega", "Data_Protocolo"]
        for nomes in (campos, campos[::-1]):
            self.assertEqual(coluna_data(nomes, "data_entrega"), "Data_Entrega")
            self.assertIsNone(coluna_data(nomes, "data_publicacao"))

    def test_data_sem_hora(self):
        self.assertEqual(data_fonte("30/11/2026"), (date(2026, 11, 30), None))
        self.assertEqual(data_fonte("31/11/2026"), (None, None))

    def test_virada_dia(self):
        dia, instante = data_fonte("2026-12-22T01:05:00Z")
        self.assertEqual(dia, date(2026, 12, 21))
        self.assertEqual(data_fonte("21/12/2026 22:05")[1], instante)

    def test_drena_96_com_cinco_lotes(self):
        executar = Mock(side_effect=[lote(n) for n in (96, 76, 56, 36, 16)])
        total, saldo = drenar({"acoes": executar}, lambda: 0, 10, relogio=lambda: 1)
        self.assertEqual((total["acoes"]["processados"], saldo), (96, 0))
        self.assertEqual(executar.call_count, 5)

    def test_pausa_sem_repetir_adiado_e_mede_saldo(self):
        executar = Mock(return_value=lote(96, adiados=1, processados=19))
        total, saldo = drenar({"acoes": executar}, lambda: 77, 10, relogio=lambda: 1)
        self.assertEqual((total["acoes"]["processados"], saldo), (19, 77))
        executar.assert_called_once()

    def test_tempo_esgotado_preserva_saldo(self):
        executar = Mock()
        total, saldo = drenar({"acoes": executar}, lambda: 76, 1, relogio=lambda: 1)
        self.assertEqual((total, saldo), ({}, 76))
        executar.assert_not_called()

    @patch("fnet_scraper.time.sleep")
    def test_fnet_nao_oculta_timeout(self, _):
        cliente = FnetDownloader()
        cliente.session = Mock()
        cliente.session.get.side_effect = TimeoutError()
        with self.assertRaisesRegex(RuntimeError, "página 1"):
            cliente.capturar_tudo("01/12/2026")
        self.assertEqual(cliente.session.get.call_count, 3)

    @patch("fnet_scraper.time.sleep")
    def test_fnet_nao_aceita_erro_com_status_200(self, _):
        cliente = FnetDownloader()
        cliente.session = Mock()
        cliente.session.get.return_value.json.return_value = {"erro": "temporário"}
        with self.assertRaises(RuntimeError):
            cliente.capturar_tudo("01/12/2026")

    def test_rad_chave_estavel_e_fonte_oficial(self):
        raw = "$&".join(["0012", "Exemplo", "Fato Relevante", "", "Teste",
                         "30/11/2026", "<spanOrder>1</spanOrder> 16/12/2026 14:32",
                         "Ativo", "1", "", "OpenDownloadDocumentos('123','0','456','IPE')", ""])
        item, = ler_rad(raw, {"12": "CNPJ"}, {"Fato Relevante"})
        self.assertEqual(chave_ipe(item["link"]), (456, 123, 1))
        self.assertEqual(item["entrega"], "16/12/2026 14:32")
        self.assertFalse(ler_rad(raw, {}, {"Fato Relevante"}))
        self.assertFalse(ler_rad(raw.replace("Ativo", "Cancelado"), {"12": "CNPJ"}, {"Fato Relevante"}))

    def test_pauta_sem_acesso_privado(self):
        doc = SimpleNamespace(id_b3="123", data_entrega=date.today(),
                              data_referencia=None, status_processamento="AGUARDANDO_REVISAO",
                              tipo_documento="Relatório", url_pdf="privado")
        self.assertIsNone(candidato("ABCD11", doc))
        doc.status_processamento = "SALVO_DRIVE"
        self.assertNotIn("privado", str(candidato("ABCD11", doc)))
        doc.data_entrega = None
        self.assertIsNone(candidato("ABCD11", doc))
