"""Cobertura de conjunto da Central: GET /api/admin/cobertura.

Dimensões por classe com X de N e tickers que faltam, erro isolado por
dimensão e exige_admin. Sessão do Neon é dublê — nada real é lido.
"""
import os
import sys
import types
import unittest
from unittest.mock import patch

from flask import Flask

from services.admin_api import _cobertura_conjunto, admin_api


class _Resultado:
    def __init__(self, linhas):
        self._linhas = linhas

    def all(self):
        return self._linhas


class _SessaoFalsa:
    """Responde por trecho do SQL, como o Neon responderia."""

    def __init__(self, falhar_logo=False):
        self.falhar_logo = falhar_logo

    def execute(self, sql):
        texto = str(sql)
        if "FROM ativos ORDER BY" in texto:
            return _Resultado([("PETR4", "ACAO"), ("VALE3", "ACAO"),
                               ("HGLG11", "FII"), ("RZTR11", "FII")])
        if "instrumentos_internacionais WHERE ativo" in texto \
                and "nome, setor" in texto:
            return _Resultado([("BOVA11", "ETF", "iShares Ibovespa", None),
                               ("NVDC34", "BDR", "NVIDIA", "Tecnologia")])
        if "logo_drive_catalog" in texto:
            if self.falhar_logo:
                raise RuntimeError("logo fora")
            return _Resultado([("PETR",), ("HGLG11",), ("NVDC34",)])
        if "documentos_qualitativos" in texto and "gerencial" in texto:
            return _Resultado([("HGLG11",)])
        if "documentos_qualitativos" in texto:
            return _Resultado([("PETR4",)])
        if "indicador='lpa'" in texto:
            return _Resultado([("PETR4",), ("VALE3",)])
        if "indicador='vpa'" in texto:
            return _Resultado([("PETR4",)])
        if "evidencias_taxonomia" in texto:
            return _Resultado([("HGLG11",)])
        if "ativos_catalogo" in texto:
            return _Resultado([("PETR4",), ("VALE3",), ("HGLG11",)])
        if "snapshots_acoes" in texto:
            return _Resultado([("PETR4",), ("VALE3",)])
        if "snapshots_fiis" in texto:
            return _Resultado([("HGLG11",), ("RZTR11",)])
        if "observacoes_instrumentos" in texto:
            return _Resultado([("BOVA11",), ("NVDC34",)])
        if "proventos_ativos" in texto:
            return _Resultado([("PETR4",), ("HGLG11",)])
        raise AssertionError(f"SQL inesperado: {texto[:80]}")

    def rollback(self):
        pass

    def close(self):
        pass


def _com_sessao(sessao):
    modulo = types.ModuleType("atualizador_documentos")
    modulo.SessionDB = lambda: sessao
    return patch.dict(sys.modules, {"atualizador_documentos": modulo})


class CoberturaConjuntoTest(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(admin_api)
        self.client = app.test_client()
        self.headers = {"Authorization": "Bearer teste"}
        self._env = patch.dict(
            os.environ, {"ADMIN_DASHBOARD_TOKEN": "teste"}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_exige_admin(self):
        self.assertEqual(self.client.get("/api/admin/cobertura").status_code,
                         401)

    def test_dimensoes_por_classe_com_faltam(self):
        with _com_sessao(_SessaoFalsa()):
            dados = _cobertura_conjunto()
        classes = {c["classe"]: c for c in dados["classes"]}
        self.assertEqual(classes["ACAO"]["total"], 2)
        dims = {d["id"]: d for d in classes["ACAO"]["dimensoes"]}
        self.assertEqual(dims["documentos_drive"]["faltam"], ["VALE3"])
        self.assertEqual(dims["lpa"]["cobertos"], 2)
        self.assertEqual(dims["vpa"]["faltam"], ["VALE3"])
        self.assertEqual(dims["logo"]["faltam"], ["VALE3"])  # raiz PETR
        fii = {d["id"]: d for d in classes["FII"]["dimensoes"]}
        self.assertEqual(fii["classificacao"]["faltam"], ["RZTR11"])
        self.assertEqual(fii["gerencial_drive"]["faltam"], ["RZTR11"])
        self.assertEqual(fii["logo"]["cobertos"], 1)
        etf = {d["id"]: d for d in classes["ETF"]["dimensoes"]}
        self.assertEqual(etf["nome_setor"]["faltam"], ["BOVA11"])
        self.assertEqual(etf["preco_recente"]["cobertos"], 1)
        bdr = {d["id"]: d for d in classes["BDR"]["dimensoes"]}
        self.assertEqual(bdr["logo"]["cobertos"], 1)
        # Dimensão que não se aplica não aparece na classe.
        self.assertNotIn("lpa", fii)
        self.assertNotIn("documentos_drive", etf)

    def test_documentos_contam_por_empresa_nao_so_representante(self):
        # Migração 0039: documento é da empresa; ON/PN/unit compartilham.
        # Contar só por ativo_id mostrava 32/119 ações quando 41 já
        # tinham documento via empresa (11/12/2026).
        consultas = []

        class _SessaoRegistra(_SessaoFalsa):
            def execute(self, sql):
                consultas.append(str(sql))
                return super().execute(sql)

        with _com_sessao(_SessaoRegistra()):
            _cobertura_conjunto()
        documentais = [c for c in consultas
                       if "documentos_qualitativos" in c]
        self.assertEqual(len(documentais), 2)
        for consulta in documentais:
            self.assertIn("empresa_ativos", consulta)
            self.assertIn("d.empresa_id=ea.empresa_id", consulta)

    def test_erro_isolado_nao_derruba_as_outras(self):
        with _com_sessao(_SessaoFalsa(falhar_logo=True)):
            dados = _cobertura_conjunto()
        for classe in dados["classes"]:
            dims = {d["id"]: d for d in classe["dimensoes"]}
            self.assertIn("erro", dims["logo"])
            self.assertIsNone(dims["logo"]["cobertos"])
            self.assertTrue(any("erro" not in d
                                for d in classe["dimensoes"]))

    @patch("services.admin_api._cobertura_conjunto",
           return_value={"classes": []})
    def test_rota_devolve_payload(self, _mock):
        resposta = self.client.get("/api/admin/cobertura",
                                   headers=self.headers)
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.get_json(), {"classes": []})


if __name__ == "__main__":
    unittest.main()
