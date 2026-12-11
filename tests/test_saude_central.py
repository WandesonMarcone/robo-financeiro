"""Veredito de saúde da Central: GET /api/admin/saude.

Sinais isolados, erro de consulta nunca vira "tudo bem", exige_admin.
Sessão do Neon é dublê — nada real é lido.
"""
import os
import sys
import types
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from flask import Flask

from services.admin_api import _saude_para_painel, admin_api

AGORA = datetime(2026, 12, 11, 14, 0)


class _Resultado:
    def __init__(self, linhas):
        self._linhas = linhas

    def all(self):
        return self._linhas


class _SessaoFalsa:
    def __init__(self, cenario="ok"):
        self.cenario = cenario

    def execute(self, sql):
        texto = str(sql)
        if self.cenario == "neon_fora":
            raise RuntimeError("neon fora")
        if "documentos_qualitativos" in texto:
            if self.cenario == "erro_doc":
                return _Resultado([
                    ("SALVO_DRIVE", 98, AGORA - timedelta(hours=2),
                     AGORA - timedelta(days=3)),
                    ("ERRO_DOWNLOAD", 2, AGORA - timedelta(days=1),
                     AGORA - timedelta(days=2)),
                    ("PENDENTE", 1, AGORA - timedelta(days=6),
                     AGORA - timedelta(days=6)),
                ])
            return _Resultado([
                ("SALVO_DRIVE", 98, AGORA - timedelta(hours=2),
                 AGORA - timedelta(days=3)),
                ("AGUARDANDO_REVISAO", 2, AGORA - timedelta(hours=1),
                 AGORA - timedelta(days=1)),
            ])
        if "eventos_operacionais" in texto:
            if self.cenario == "falha":
                return _Resultado([
                    ("VARREDURA_FNET", "FALHOU", "boom",
                     AGORA - timedelta(hours=3), AGORA - timedelta(hours=3)),
                    ("NOTURNA", "SUCESSO_TOTAL", "ok",
                     AGORA - timedelta(days=1), AGORA - timedelta(days=1)),
                ])
            return _Resultado([
                ("VARREDURA_FNET", "SUCESSO_TOTAL", "ok",
                 AGORA - timedelta(hours=3), AGORA - timedelta(hours=3)),
            ])
        if "snapshots_acoes" in texto:
            ref = date(2026, 12, 1) if self.cenario == "snapshot_velho" \
                else date(2026, 12, 10)
            return _Resultado([(ref, AGORA - timedelta(days=1))])
        if "snapshots_fiis" in texto:
            if self.cenario == "snapshot_erro":
                raise RuntimeError("tabela fora")
            return _Resultado([(date(2026, 12, 10),
                                AGORA - timedelta(days=1))])
        raise AssertionError(texto)

    def rollback(self):
        pass

    def close(self):
        pass


def _rodar(cenario="ok", externa=None):
    modulo = types.ModuleType("atualizador_documentos")
    modulo.SessionDB = lambda: _SessaoFalsa(cenario)
    with patch.dict(sys.modules, {"atualizador_documentos": modulo}), \
            patch("services.admin_api._saude_externa_atual",
                  return_value=externa or {"drive": "ok", "github": "ok"}):
        return _saude_para_painel(agora=AGORA)


class TestSaudeCentral(unittest.TestCase):
    def test_tudo_bem_discreto(self):
        dados = _rodar()
        self.assertEqual(dados["nivel"], "ok")
        self.assertEqual(dados["motivos"], [])
        self.assertEqual(dados["sinais"]["documentos"]["revisao"], 2)
        self.assertIn("cron-job.org", dados["agenda_nota"])

    def test_documento_em_erro_e_fila_parada(self):
        dados = _rodar("erro_doc")
        self.assertEqual(dados["nivel"], "atencao")
        self.assertTrue(any("em erro desde 09/12" in m
                            for m in dados["motivos"]))
        self.assertTrue(any("Fila de documentos parada" in m
                            for m in dados["motivos"]))

    def test_falha_recente_sem_sucesso_depois(self):
        dados = _rodar("falha")
        self.assertEqual(dados["nivel"], "atencao")
        self.assertTrue(any("falhou" in m for m in dados["motivos"]))

    def test_snapshot_velho(self):
        dados = _rodar("snapshot_velho")
        self.assertTrue(any("Fechamento de acoes parado" in m
                            for m in dados["motivos"]))

    def test_erro_de_consulta_nunca_vira_ok(self):
        dados = _rodar("snapshot_erro")
        self.assertEqual(dados["nivel"], "atencao")
        self.assertIn("erro", dados["sinais"]["snapshot_fiis"])

    def test_neon_fora_e_problema(self):
        dados = _rodar("neon_fora")
        self.assertEqual(dados["nivel"], "problema")
        self.assertEqual(dados["sinais"]["servicos"]["neon"], "error")

    def test_servico_externo_fora(self):
        dados = _rodar(externa={"drive": "error", "github": "ok"})
        self.assertEqual(dados["nivel"], "atencao")
        self.assertTrue(any("Google Drive" in m for m in dados["motivos"]))

    def test_endpoint_exige_admin(self):
        app = Flask(__name__)
        app.register_blueprint(admin_api)
        with patch.dict(os.environ, {"ADMIN_DASHBOARD_TOKEN": "segredo"}):
            cliente = app.test_client()
            self.assertEqual(cliente.get("/api/admin/saude").status_code, 401)
            with patch("services.admin_api._saude_para_painel",
                       return_value={"nivel": "ok"}):
                resposta = cliente.get(
                    "/api/admin/saude",
                    headers={"Authorization": "Bearer segredo"})
            self.assertEqual(resposta.status_code, 200)
            self.assertEqual(resposta.get_json()["nivel"], "ok")


if __name__ == "__main__":
    unittest.main()
