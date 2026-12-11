"""Bloco "Precisa de você" da Central: pendências e decisões do admin.

Cobre GET /api/admin/pendencias (três filas isoladas), as actions
responder_classificacao_fii / aprovar_cadastro / rejeitar_cadastro em
POST /api/admin/commands (revalidação de estado, idempotência,
exige_admin) e listar_perguntas_pendentes. Nada real é decidido:
repositórios, planilha e Telegram são dublês.
"""
import json
import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.admin_api import (
    _assunto_exibicao,
    _leituras_ia_documento,
    _links_documento,
    _serializar_documento,
    admin_api,
)
from services.pergunta_classificacao_fii import listar_perguntas_pendentes


class PendenciasCentralTest(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(admin_api)
        self.client = app.test_client()
        self.headers = {"Authorization": "Bearer teste"}
        self._env = patch.dict(
            os.environ, {"ADMIN_DASHBOARD_TOKEN": "teste"}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)

    # -- GET /api/admin/pendencias -------------------------------------
    def test_pendencias_exige_admin(self):
        resposta = self.client.get("/api/admin/pendencias")
        self.assertEqual(resposta.status_code, 401)

    @patch("services.admin_api._cadastros_pendentes_para_painel",
           return_value=[{"id": 3, "name": "Ana", "email": "ana@ex.com",
                          "status": "pendente", "created_at": None,
                          "favorites": {"fii": ["HGLG11"], "acao": []}}])
    @patch("services.pergunta_classificacao_fii.listar_perguntas_pendentes",
           return_value=[{"id": 9, "ticker": "RZTR11", "contexto": {}}])
    @patch("services.admin_api._documentos_para_painel",
           return_value=[{"id": 1, "ticker": "HGLG11",
                          "status": "AGUARDANDO_REVISAO"}])
    def test_pendencias_agrega_as_tres_filas(self, docs, perguntas, cadastros):
        resposta = self.client.get("/api/admin/pendencias",
                                   headers=self.headers)
        self.assertEqual(resposta.status_code, 200)
        dados = resposta.get_json()
        self.assertEqual(dados["total"], 3)
        self.assertEqual(dados["documentos"][0]["ticker"], "HGLG11")
        self.assertEqual(dados["classificacoes"][0]["ticker"], "RZTR11")
        self.assertEqual(dados["cadastros"][0]["name"], "Ana")
        self.assertEqual(dados["erros"], {})
        docs.assert_called_once_with(status="AGUARDANDO_REVISAO", limite=50)

    @patch("services.admin_api._cadastros_pendentes_para_painel",
           side_effect=RuntimeError("banco fora"))
    @patch("services.pergunta_classificacao_fii.listar_perguntas_pendentes",
           return_value=[])
    @patch("services.admin_api._documentos_para_painel", return_value=[])
    def test_fila_que_falha_nao_derruba_as_outras(self, *_mocks):
        resposta = self.client.get("/api/admin/pendencias",
                                   headers=self.headers)
        self.assertEqual(resposta.status_code, 200)
        dados = resposta.get_json()
        self.assertEqual(dados["total"], 0)
        self.assertIn("cadastros", dados["erros"])

    def test_payload_documento_traz_tipo_oficial_e_leituras_ia(self):
        # O cartão "Precisa de você" depende destes campos: tipo oficial
        # e as duas leituras da dupla checagem com confiança.
        documento = SimpleNamespace(
            id=7933, tipo_documento="Relatorio Gerencial",
            data_publicacao=None, status_processamento="AGUARDANDO_REVISAO",
            data_atualizacao=None, assunto="", url_pdf="",
            id_b3=None, ativo=None,
            resumo_ia=json.dumps({
                "checagem_1": {"tipo": "Prospecto", "confianca": 0},
                "checagem_2": {"tipo": "Prospecto", "confianca": 95},
                "acordo": False,
            }),
        )
        dados = _serializar_documento(documento, "KNRI11", "FII")
        self.assertEqual(dados["tipo"], "Relatorio Gerencial")
        self.assertEqual(
            dados["leituras_ia"]["leituras"],
            [{"tipo": "Prospecto", "confianca": 0},
             {"tipo": "Prospecto", "confianca": 95}])
        self.assertFalse(dados["leituras_ia"]["acordo"])

    def test_payload_documento_traz_links_para_analisar(self):
        # Em revisão, sem Drive ainda: origem oficial pelo id_b3 (FNET),
        # drive_url vazio — o cartão mostra só a origem, honestamente.
        documento = SimpleNamespace(
            id=7914, tipo_documento="Relatorio Gerencial",
            data_publicacao=None, status_processamento="AGUARDANDO_REVISAO",
            data_atualizacao=None,
            assunto=("2026-10-31 BACKFILL_GERENCIAL_ENTREGA:2026-12-04; "
                     "Relatório gerencial outubro de 2026, fonte oficial FNET"),
            url_pdf="", url_origem="", id_b3="12345", ativo=None,
            resumo_ia=None,
        )
        dados = _serializar_documento(documento, "HGLG11", "FII")
        self.assertIn("downloadDocumento?id=12345",
                      dados["links"]["origem_url"])
        self.assertEqual(dados["links"]["origem_rotulo"],
                         "Abrir origem B3/FNET")
        self.assertEqual(dados["links"]["drive_url"], "")
        # Metadado interno não aparece cru; texto humano permanece.
        self.assertNotIn("BACKFILL", dados["assunto_exibicao"])
        self.assertNotIn("2026-10-31", dados["assunto_exibicao"])
        self.assertIn("Relatório gerencial outubro de 2026",
                      dados["assunto_exibicao"])

    def test_links_origem_e_drive_sao_distintos(self):
        documento = SimpleNamespace(
            url_pdf="https://drive.google.com/file/d/abc/view",
            url_origem="https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?x=1",
            id_b3="999",
        )
        links = _links_documento(documento)
        self.assertEqual(links["drive_url"],
                         "https://drive.google.com/file/d/abc/view")
        self.assertIn("rad.cvm.gov.br", links["origem_url"])
        self.assertEqual(links["origem_rotulo"], "Abrir origem CVM")

    def test_links_rejeita_esquema_estranho_e_assunto_so_codigo_some(self):
        documento = SimpleNamespace(
            url_pdf="javascript:alert(1)", url_origem="", id_b3=None)
        links = _links_documento(documento)
        self.assertEqual(links["origem_url"], "")
        self.assertEqual(links["drive_url"], "")
        self.assertEqual(
            _assunto_exibicao(
                "2026-10-31 BACKFILL_GERENCIAL_ENTREGA:2026-12-04"), "")
        self.assertEqual(_assunto_exibicao(""), "")
        self.assertEqual(_assunto_exibicao(None), "")

    # -- responder_classificacao_fii -----------------------------------
    def _responder(self, payload):
        return self.client.post("/api/admin/commands",
                                headers=self.headers, json=payload)

    @patch("services.pergunta_classificacao_fii.encerrar_mensagem_pergunta",
           return_value=True)
    @patch("services.pergunta_classificacao_fii.responder_pergunta_classificacao",
           return_value={"status": "respondida", "ticker": "RZTR11",
                         "tipo": "Híbrido", "segmento": "Misto"})
    @patch("services.pergunta_classificacao_fii.listar_perguntas_pendentes",
           return_value=[{"id": 9, "ticker": "RZTR11",
                          "chat_id": "111", "message_id": 55}])
    def test_responde_classificacao_e_encerra_mensagem_telegram(
            self, _listar, responder, encerrar):
        resposta = self._responder({
            "action": "responder_classificacao_fii",
            "pergunta_id": 9, "opcao": "hibrido"})
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("RZTR11 classificado como Híbrido",
                      resposta.get_json()["message"])
        responder.assert_called_once_with(9, "hibrido")
        encerrar.assert_called_once()
        self.assertEqual(encerrar.call_args.args[:2], ("111", 55))

    @patch("services.pergunta_classificacao_fii.responder_pergunta_classificacao",
           return_value={"status": "ja_encerrada", "ticker": "RZTR11"})
    @patch("services.pergunta_classificacao_fii.listar_perguntas_pendentes",
           return_value=[])
    def test_pergunta_ja_encerrada_nao_e_sobrescrita(self, _l, _r):
        resposta = self._responder({
            "action": "responder_classificacao_fii",
            "pergunta_id": 9, "opcao": "papel"})
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("já foi encerrada", resposta.get_json()["message"])

    def test_opcao_invalida_e_pergunta_invalida(self):
        self.assertEqual(self._responder({
            "action": "responder_classificacao_fii",
            "pergunta_id": 9, "opcao": "chute"}).status_code, 400)
        self.assertEqual(self._responder({
            "action": "responder_classificacao_fii",
            "pergunta_id": "x", "opcao": "papel"}).status_code, 400)

    def test_decisoes_exigem_admin(self):
        for payload in (
                {"action": "responder_classificacao_fii",
                 "pergunta_id": 9, "opcao": "papel"},
                {"action": "aprovar_cadastro", "usuario_id": 3},
                {"action": "rejeitar_cadastro", "usuario_id": 3}):
            resposta = self.client.post("/api/admin/commands", json=payload)
            self.assertEqual(resposta.status_code, 401, payload)

    # -- aprovar/rejeitar cadastro --------------------------------------
    def _cadastro_fake(self):
        fake = types.ModuleType("bot.cadastro")
        fake.aplicar_favoritos_pendentes = Mock(return_value=1)
        fake.descartar_favoritos_pendentes = Mock(return_value=True)
        fake.notificar_usuario = Mock()
        return fake

    def _decidir_cadastro(self, action, dto, mudou):
        repositorio = Mock()
        metodo = (repositorio.aprovar if action == "aprovar_cadastro"
                  else repositorio.rejeitar)
        metodo.return_value = (dto, mudou)
        fake = self._cadastro_fake()
        with patch("pipeline_dados.repositorio_usuarios.RepositorioUsuarios",
                   return_value=repositorio), \
                patch.dict(sys.modules, {"bot.cadastro": fake}):
            resposta = self._responder(
                {"action": action, "usuario_id": 3})
        return resposta, repositorio, fake

    def test_aprova_cadastro_pendente_aplica_favoritos_e_avisa(self):
        dto = SimpleNamespace(id=3, nome="Ana", status="aprovado")
        resposta, repositorio, fake = self._decidir_cadastro(
            "aprovar_cadastro", dto, True)
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("Ana aprovado", resposta.get_json()["message"])
        repositorio.aprovar.assert_called_once_with(
            3, origens_permitidas={"pendente"})
        fake.aplicar_favoritos_pendentes.assert_called_once_with(3)
        fake.notificar_usuario.assert_called_once_with(dto)

    def test_rejeita_cadastro_descarta_favoritos_e_avisa(self):
        dto = SimpleNamespace(id=3, nome="Ana", status="rejeitado")
        resposta, repositorio, fake = self._decidir_cadastro(
            "rejeitar_cadastro", dto, True)
        self.assertEqual(resposta.status_code, 200)
        repositorio.rejeitar.assert_called_once_with(
            3, origens_permitidas={"pendente"})
        fake.descartar_favoritos_pendentes.assert_called_once_with(3)
        fake.notificar_usuario.assert_called_once_with(dto)

    def test_cadastro_fora_de_pendente_nao_e_decidido(self):
        dto = SimpleNamespace(id=3, nome="Ana", status="suspenso")
        resposta, _repo, fake = self._decidir_cadastro(
            "aprovar_cadastro", dto, False)
        self.assertEqual(resposta.status_code, 409)
        fake.aplicar_favoritos_pendentes.assert_not_called()
        fake.notificar_usuario.assert_not_called()

    def test_clique_repetido_e_idempotente_sem_aviso_duplo(self):
        dto = SimpleNamespace(id=3, nome="Ana", status="aprovado")
        resposta, _repo, fake = self._decidir_cadastro(
            "aprovar_cadastro", dto, False)
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("já constava como aprovado",
                      resposta.get_json()["message"])
        fake.notificar_usuario.assert_not_called()

    def test_cadastro_inexistente_404(self):
        resposta, _repo, _fake = self._decidir_cadastro(
            "aprovar_cadastro", None, False)
        self.assertEqual(resposta.status_code, 404)


class LeiturasIaDocumentoTest(unittest.TestCase):
    def test_extrai_as_duas_leituras(self):
        doc = SimpleNamespace(resumo_ia=json.dumps({
            "checagem_1": {"tipo": "Prospecto", "confianca": 0,
                           "provedor": "x", "modelo": "y"},
            "checagem_2": {"tipo": "Prospecto", "confianca": 95},
            "acordo": False, "motivo_dupla_checagem": "divergencia",
        }))
        leituras = _leituras_ia_documento(doc)
        self.assertEqual(leituras["leituras"], [
            {"tipo": "Prospecto", "confianca": 0},
            {"tipo": "Prospecto", "confianca": 95},
        ])
        self.assertFalse(leituras["acordo"])

    def test_sem_resumo_ou_ilegivel_vira_none(self):
        self.assertIsNone(_leituras_ia_documento(
            SimpleNamespace(resumo_ia=None)))
        self.assertIsNone(_leituras_ia_documento(
            SimpleNamespace(resumo_ia="não é json")))
        self.assertIsNone(_leituras_ia_documento(
            SimpleNamespace(resumo_ia=json.dumps({"outra": 1}))))


class ListarPerguntasPendentesTest(unittest.TestCase):
    def test_lista_so_pendentes_com_contexto(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conexao:
            conexao.execute(text("""
                CREATE TABLE perguntas_classificacao_fii (
                    id INTEGER PRIMARY KEY, ativo_id INTEGER, ticker TEXT,
                    status TEXT, chat_id TEXT, message_id INTEGER,
                    contexto TEXT, criado_em TIMESTAMP,
                    enviado_em TIMESTAMP)"""))
            conexao.execute(text("""
                INSERT INTO perguntas_classificacao_fii
                VALUES (1, 7, 'RZTR11', 'PENDENTE', '111', 55,
                        '{"nome": "Riza Terrax"}',
                        '2026-12-11 20:30:00', '2026-12-11 20:30:05'),
                       (2, 8, 'NOVO11', 'RESPONDIDA', '111', 56, '{}',
                        '2026-12-10 20:30:00', NULL)"""))
        perguntas = listar_perguntas_pendentes(
            session_factory=sessionmaker(bind=engine))
        self.assertEqual(len(perguntas), 1)
        self.assertEqual(perguntas[0]["ticker"], "RZTR11")
        self.assertEqual(perguntas[0]["contexto"]["nome"], "Riza Terrax")
        self.assertEqual(perguntas[0]["message_id"], 55)

    def test_tabela_ausente_devolve_vazio(self):
        engine = create_engine("sqlite:///:memory:")
        self.assertEqual(listar_perguntas_pendentes(
            session_factory=sessionmaker(bind=engine)), [])


if __name__ == "__main__":
    unittest.main()
