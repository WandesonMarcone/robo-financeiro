import unittest
from datetime import date, timedelta
from unittest.mock import Mock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pipeline_dados.modelos_catalogo
from pipeline_dados.banco_dados import Base, DocumentosQualitativos as Doc
from atualizador_documentos import _selecionar_lote_documental
from services.alerta_documental import avisos
from services.datas_documentais import hoje
from fnet_scraper import FnetDownloader


class TestIntradia(unittest.TestCase):
    @patch("fnet_scraper.time.sleep")
    def test_fnet_fato_sem_tipo_e_comunicado(self, _):
        f = FnetDownloader()
        f.session = Mock()
        f.session.get.return_value.json.return_value = {"recordsFiltered": 2, "data": [
            {"id": 1, "tipoDocumento": "", "categoriaDocumento": "Fato Relevante"},
            {"id": 2, "tipoDocumento": "Outros Comunicados Não Considerados Fatos Relevantes",
             "categoriaDocumento": "Comunicado ao Mercado"}]}
        self.assertEqual([d["tipo_doc"] for d in f.capturar_tudo("01/12/2026")],
                         ["Fato Relevante", "Comunicado Ao Mercado"])

    def test_prioridade_por_entrega_nao_competencia(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            anterior = hoje() - timedelta(days=10)
            for i, (tipo, dia) in enumerate([("Informe Mensal", anterior),
                    ("Relatorio Gerencial", hoje()), ("Fato Relevante", hoje())], 1):
                s.add(Doc(id=i, ativo_id=1, tipo_documento=tipo,
                          data_publicacao=anterior, data_entrega=dia))
            s.flush()
            self.assertEqual(_selecionar_lote_documental(s.query(Doc.id), 2), (3, [3, 2]))

    def test_aviso_official_unico_sem_legado(self):
        dia = date(2026,12,23)
        d = dict(tipo="Fato Relevante", ticker="TEST11", entrega="2026-12-23", id_origem="123")
        linhas = avisos([d, d, dict(d, entrega=None), dict(d, entrega="2026-12-01"),
                         dict(d, id_origem="", origem="https://example.org")], dia)
        self.assertEqual(len(linhas), 1)
        self.assertIn("fnet.bmfbovespa.com.br", linhas[0])

    def test_portal_exige_interacao_nao_consulta(self):
        from services.rad_cvm import consultar
        http = Mock()
        http.get.return_value.text = '<input id="hdnHabilitaCaptcha" value="S">'
        with self.assertRaises(ValueError):
            consultar(http, {"9512":"PETR"}, set(), hoje(), hoje())
        http.post.assert_not_called()

    def test_cvm_data_recente_primeiro(self):
        from services.rad_cvm import consultar
        http = Mock()
        http.get.return_value.text = ('<input id="hdnHabilitaCaptcha" value="N">'
            '<select id="cboCategorias"><option value="-1">TODAS</option></select>')
        http.post.return_value.json.return_value = {"d":{"dados":"", "SolicitarCaptcha":"N"}}
        consultar(http, {"9512":"PETR"}, set(), hoje()-timedelta(days=8), hoje())
        self.assertEqual(http.post.call_count,4)
        self.assertEqual(http.post.call_args_list[0].kwargs["json"]["dataDe"],hoje().strftime("%d/%m/%Y"))
