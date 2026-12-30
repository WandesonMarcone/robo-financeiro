from datetime import date, datetime
from contextlib import redirect_stdout, redirect_stderr
import io
import logging
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from scripts.radar_intradiario import (
    executar_ciclo, enviar_telegram_privado, main, montar_alerta,
)


class IntegracaoRadarIntradiarioTests(TestCase):
    def setUp(self):
        tz = ZoneInfo("America/Sao_Paulo")
        self.agora = datetime(2026, 12, 30, 12, 23, tzinfo=tz)
        self.cotacao = datetime(2026, 12, 30, 12, 8, 15, tzinfo=tz)
        # Replay da imagem fornecida; sem rede e sem segredos.
        preco, anterior = Decimal("43.81"), Decimal("47.18")
        self.movimento = SimpleNamespace(
            ticker="TRXF11", classe="FII", chave="replay", direcao="QUEDA",
            variacao_percentual=(preco / anterior - 1) * 100,
            preco=preco, fechamento_anterior=anterior, data_anterior=date(2026, 12, 29),
            cotado_em=self.cotacao, observado_em=self.agora, atraso_minutos=14.75,
            fonte="YAHOO", status_evento_corporativo="SEM_EVENTO_REGISTRADO",
        )
        self.detectar = Mock(return_value=SimpleNamespace(
            fora_janela=False, diagnosticos=[], movimentos=[self.movimento]))
        self.contexto = {
            "status": "ENCONTRADO",
            "documentos": [{
                "id_origem": "1423398", "tipo": "Fato Relevante",
                "publicado_em": "2026-12-30T09:40:00-03:00",
                "url_publica": "https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=1423398",
                "url_drive": "https://drive.google.com/file/d/fixture/view",
                "status_drive": "EXISTE_LIDO",
                "trecho": "Foi definida distribuição dos rendimentos no valor de R$ 0,60 por cota.",
                "status_evidencia": "TRECHO_MATERIAL",
            }],
            "avisos": [],
        }
        self.buscar = Mock(return_value=SimpleNamespace(para_dict=lambda: self.contexto))
        self.registrar = Mock(return_value=True)
        self.reivindicar = Mock(return_value=True)
        self.finalizar = Mock(return_value=True)
        self.carregar = Mock(return_value=[self.movimento])
        self.pendencias = Mock(return_value={})
        self.enviar = Mock(return_value="ENVIADO")
        self.factory = Mock()

    def ciclo(self, live=False):
        return executar_ciclo(
            agora=self.agora, watchlist=("FII:TRXF11",), limite=Decimal("7"),
            session_factory=self.factory, live=live, detectar=self.detectar,
            buscar=self.buscar, registrar=self.registrar, reivindicar=self.reivindicar,
            finalizar=self.finalizar, carregar=self.carregar,
            pendencias=self.pendencias, enviar=self.enviar,
        )

    def test_sombra_trxf11_busca_contexto_sem_gravar_nem_enviar(self):
        resumo = self.ciclo()
        self.assertEqual(resumo["movimentos"][0]["entrega"], "SIMULADA")
        self.assertEqual(resumo["movimentos"][0]["contexto"], "ENCONTRADO")
        self.assertEqual(resumo["movimentos"][0]["documentos"], 1)
        self.assertEqual(resumo["movimentos"][0]["documentos_materiais"], 1)
        self.assertEqual(resumo["movimentos"][0]["documentos_drive_verificados"], 1)
        self.assertNotIn("fixture", str(resumo))
        self.assertNotIn("R$ 0,60", str(resumo))
        self.buscar.assert_called_once_with("TRXF11", "FII", self.cotacao, session_factory=self.factory)
        self.assertFalse(self.detectar.call_args.kwargs["persistir"])
        for operacao in (self.registrar, self.reivindicar, self.finalizar, self.carregar, self.pendencias, self.enviar):
            operacao.assert_not_called()

    def test_logs_de_dependencias_documentais_sao_suprimidos(self):
        def busca(*args, **kwargs):
            print("https://drive.google.com/privado")
            logging.warning("Trecho privado")
            return SimpleNamespace(para_dict=lambda: self.contexto)
        self.buscar.side_effect = busca
        saida, erros = io.StringIO(), io.StringIO()
        nivel_anterior = logging.root.manager.disable
        with redirect_stdout(saida), redirect_stderr(erros):
            self.ciclo()
        self.assertNotIn("privado", saida.getvalue() + erros.getvalue())
        self.assertEqual(logging.root.manager.disable, nivel_anterior)

    def test_live_com_claim_privatiza_contexto_e_envia_uma_vez(self):
        self.registrar.side_effect = [True, False]
        resumo = self.ciclo(live=True)
        self.assertEqual(resumo["movimentos"][0]["entrega"], "ENVIADO")
        mensagem = self.enviar.call_args.args[0]
        for item in ("TRXF11", "-7,14%", "43,81", "47,18", "12:08:15", "0,60", "1423398", "Drive (verificado)", "causalidade", "não tempo real"):
            self.assertIn(item, mensagem)
        self.assertNotIn("0,93", mensagem)  # não foi verificado na busca
        self.reivindicar.assert_called_once_with("replay", self.factory, contexto=self.contexto)
        self.finalizar.assert_called_once_with("replay", "ENVIADO", self.factory)
        self.carregar.return_value = []
        self.assertEqual(self.ciclo(live=True)["movimentos"][0]["entrega"], "JA_REGISTRADO")
        self.enviar.assert_called_once()

    def test_recupera_pendente_da_sessao_antes_do_claim(self):
        self.detectar.return_value = SimpleNamespace(fora_janela=False, diagnosticos=[], movimentos=[])
        resumo = self.ciclo(True)
        self.assertEqual(resumo["movimentos"][0]["entrega"], "ENVIADO")
        self.registrar.assert_not_called()
        self.reivindicar.assert_called_once()
        self.enviar.assert_called_once()
        # O horário em uma recuperação é o da ocorrência original.
        self.assertIn("12:08:15", self.enviar.call_args.args[0])

    def test_claim_negado_impede_envio(self):
        self.reivindicar.return_value = False
        self.assertEqual(self.ciclo(True)["movimentos"][0]["entrega"], "CLAIM_NAO_OBTIDO")
        self.enviar.assert_not_called()

    def test_erro_telegram_ambiguo_e_registrado_sem_retry(self):
        self.enviar.side_effect = TimeoutError("segredo não deve sair")
        self.assertEqual(self.ciclo(True)["movimentos"][0]["entrega"], "INCERTO")
        self.finalizar.assert_called_once_with("replay", "INCERTO", self.factory)
        self.enviar.assert_called_once()

    def test_sem_documento_e_falha_na_busca_nao_inventam_causa(self):
        self.contexto["status"] = "SEM_DOCUMENTO_CONHECIDO"
        self.contexto["documentos"] = []
        self.ciclo(True)
        self.assertIn("Sem documento conhecido", self.enviar.call_args.args[0])
        self.buscar.side_effect = TimeoutError("token")
        self.ciclo(True)
        self.assertIn("inconclusiva", self.enviar.call_args.args[0])
        self.assertNotIn("token", self.enviar.call_args.args[0])

    def test_documento_sem_trecho_confirmado_e_links_invalidos(self):
        d = self.contexto["documentos"][0]
        d.update(status_evidencia="RESUMO_PREEXISTENTE_NAO_VERIFICADO",
                 trecho="Afirmação não verificada", url_publica="https://fnet.bmfbovespa.com.br.evil.example/",
                 url_drive="https://drive.google.com@evil.example/")
        msg = montar_alerta(self.movimento, self.contexto)
        self.assertNotIn("Afirmação", msg)
        self.assertNotIn("evil.example", msg)
        self.assertIn("não há trecho material verificado", msg)

    def test_sem_movimento_ou_fora_janela_nao_busca_nem_envia(self):
        self.detectar.return_value = SimpleNamespace(fora_janela=True, diagnosticos=[], movimentos=[])
        self.assertTrue(self.ciclo(True)["fora_janela"])
        self.buscar.assert_not_called()
        self.registrar.assert_not_called()
        self.enviar.assert_not_called()

    def test_indisponibilidade_fica_visivel(self):
        self.detectar.return_value = SimpleNamespace(
            fora_janela=False, diagnosticos=[{"ticker": "TRXF11", "classe": "FII", "status": "COTACAO_DESATUALIZADA"}],
            movimentos=[])
        self.assertEqual(self.ciclo()["status"], "INDISPONIVEL")
        self.buscar.assert_not_called()

    def test_live_cli_sem_gates_ou_sem_admin_nao_abre_banco(self):
        with patch.dict("os.environ", {}, clear=True), patch("scripts.radar_intradiario._session_factory") as f:
            self.assertEqual(main(["--live"]), 2)
            f.assert_not_called()
        with patch.dict("os.environ", {"RADAR_INTRADIARIO_ENABLED": "1", "RADAR_INTRADIARIO_LIVE": "1",
                                      "TELEGRAM_BOT_TOKEN": "test", "TELEGRAM_ADMIN_ID": "-123"}, clear=True), patch("scripts.radar_intradiario._session_factory") as f:
            self.assertEqual(main(["--live"]), 2)
            f.assert_not_called()

    def test_telegram_uma_tentativa_sem_parse_mode_e_sem_redirecionamento(self):
        post = Mock(return_value=SimpleNamespace(
            status_code=200, json=lambda: {"ok": True, "result": {"message_id": 1}}))
        self.assertEqual(enviar_telegram_privado("token-fixture", "123", "texto", post=post), "ENVIADO")
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        self.assertNotIn("parse_mode", post.call_args.kwargs["json"])
        for status, dados, esperado in [(403, {"ok": False}, "FALHA"), (500, {}, "INCERTO"),
                                         (200, {"ok": True}, "INCERTO"), (302, {"ok": False}, "INCERTO")]:
            post.reset_mock()
            post.return_value = SimpleNamespace(status_code=status, json=lambda: dados)
            self.assertEqual(enviar_telegram_privado("token-fixture", "123", "texto", post=post), esperado)
            post.assert_called_once()
        post.reset_mock()
        post.side_effect = TimeoutError()
        self.assertEqual(enviar_telegram_privado("token-fixture", "123", "texto", post=post), "INCERTO")
        post.assert_called_once()
