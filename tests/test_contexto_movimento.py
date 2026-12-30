"""Replay TRXF11 e falhas de coleta, sem rede, IA ou banco real."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import Mock

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.contexto_movimento import (
    ConsultaOficial, buscar_contexto_movimento, _consulta_fnet,
    _extrair_pdf, _trecho_material, MAX_TRECHO, MAX_PDF,
)

OBSERVADO = datetime(2026, 12, 30, 15, 8, tzinfo=timezone.utc)
CNPJ = "28548288000152"
DRIVE = "https://drive.google.com/file/d/arquivoTRXF123/view"
FATO = ("APEX GROUP DTVM e TRX GESTORA comunicam aos cotistas "
        "que o rendimento do Fundo referente a dezembro de 2026 será de "
        "R$ 0,60 por cota, com pagamento em 15 de janeiro de 2027. "
        "O valor reflete a decisão de ajustar a distribuição a um patamar "
        "sustentável, compatível com a geração de resultados do fundo.")


def _vazio(*args):
    return ConsultaOficial()


def _sem_pdf(*args):
    return None


def _google_drive(existe=True, leitura=True, tamanho=100):
    drive = Mock()
    drive.root_folder_id = "pastaraiz123"
    drive.arquivo_existe.return_value = existe
    drive.service.files.return_value.get.return_value.execute.return_value = {
        "size": str(tamanho), "mimeType": "application/pdf"}
    if leitura:
        drive.baixar_arquivo.return_value = b"%PDF-fake"
    else:
        drive.baixar_arquivo.side_effect = OSError("falha simulada")
    drive.service.files.return_value.list.return_value.execute.return_value = {
        "files": []}
    return drive


class ContextoMovimentoTeste(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        self.sf = sessionmaker(bind=self.engine)
        with self.engine.begin() as conn:
            conn.execute(text("""CREATE TABLE ativos (
                 id INTEGER PRIMARY KEY, ticker TEXT, tipo TEXT, cnpj TEXT)"""))
            conn.execute(text("""CREATE TABLE documentos_qualitativos (
                 id INTEGER PRIMARY KEY, ativo_id INTEGER, id_b3 TEXT,
                 tipo_documento TEXT, data_entrega DATE, entregue_em TEXT,
                 data_referencia DATE, url_pdf TEXT, url_origem TEXT,
                 texto_extraido TEXT, resumo_ia TEXT,
                 descoberto_em TEXT)"""))
            conn.execute(text("INSERT INTO ativos VALUES (1,'TRXF11','FII',:cnpj),"
                              "(2,'OUTR11','FII','99999999000199'),"
                              "(3,'PETR4','ACAO','33000167000101')"),
                         {"cnpj": "28.548.288/0001-52"})

    def tearDown(self):
        self.engine.dispose()

    def _doc(self, *, id_doc=8394, protocolo="1423398", ativo=1,
             entrega="2026-12-30", instante="2026-12-30T12:40:00+00:00",
             tipo="Fato Relevante", url=DRIVE, texto=None, resumo=None):
        with self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO documentos_qualitativos
                (id, ativo_id, id_b3, tipo_documento, data_entrega,
                 entregue_em, data_referencia, url_pdf, texto_extraido,
                 resumo_ia, descoberto_em)
                VALUES (:id,:ativo,:protocolo,:tipo,:entrega,:instante,
                        :entrega,:url,:texto,:resumo,'2026-12-30T18:46:50Z')"""),
                         dict(id=id_doc, ativo=ativo, protocolo=protocolo,
                              tipo=tipo, entrega=entrega, instante=instante,
                              url=url, texto=texto, resumo=resumo))

    def _buscar(self, *, consulta=None, drive=None, ler_pdf=None,
                extrair=None, estado=OBSERVADO):
        return buscar_contexto_movimento(
            "TRXF11", "FII", estado, session_factory=self.sf,
            consulta_oficial=consulta or _vazio,
            drive_manager=drive if drive is not None else _google_drive(False),
            ler_pdf_publico=ler_pdf or _sem_pdf,
            extrair_pdf=extrair or (lambda _: ""),
        )

    def test_replay_trxf_fato_antes_da_cotacao_detectado_posteriormente(self):
        # O fato chegou ao mercado 09h40 BRT; o robo o descobriu 15h46.
        # Replay da cotacao de 12h08 considera a hora oficial, nao
        # a descoberta/competencia ou a hora atual de execucao.
        self._doc()
        drive = _google_drive()
        consulta = Mock(return_value=ConsultaOficial([
            {"id_b3": "1423398", "tipo_documento": "Fato Relevante",
             "entregue_em": "30/12/2026 09:40"},
            {"id_b3": "1424124", "tipo_documento": "Rendimentos e Amortizações",
             "entregue_em": "30/12/2026 15:46"},
        ]))
        r = self._buscar(consulta=consulta, drive=drive,
                         extrair=lambda bytes_: FATO if bytes_ else "")
        d = r.para_dict()["documentos"][0]
        self.assertEqual(r.status, "ENCONTRADO")
        self.assertTrue(r.busca_completa)
        self.assertEqual(d["id_origem"], "1423398")
        self.assertEqual(d["publicado_em"], "2026-12-30T12:40:00+00:00")
        self.assertEqual(d["url_drive"], DRIVE)
        self.assertEqual(d["status_drive"], "EXISTE_LIDO")
        self.assertEqual(d["origem_trecho"], "PDF_DRIVE")
        self.assertEqual(d["status_evidencia"], "TRECHO_MATERIAL")
        self.assertIn("R$ 0,60", d["trecho"])
        self.assertNotIn("0,93", d["trecho"])  # fonte atual nao diz isso
        self.assertNotIn("35,5", d["trecho"])
        self.assertTrue(any("causalidade" in a for a in r.avisos))
        consulta.assert_called_once()
        self.assertEqual(len(r.documentos), 1)  # aviso das 15h46 e futuro no replay
        drive.baixar_arquivo.assert_called_once_with("arquivoTRXF123", max_bytes=MAX_PDF)
        json.dumps(r.para_dict(), ensure_ascii=False)

    def test_fonte_oficial_direta_quando_documento_nao_indexado(self):
        oficial = ConsultaOficial([{
            "id_b3": "1423398", "tipo_documento": "Fato Relevante",
            "entregue_em": "30/12/2026 09:40:00",
        }])
        consulta = Mock(return_value=oficial)
        ler = Mock(return_value=b"%PDF-fake")
        r = self._buscar(consulta=consulta, ler_pdf=ler,
                         extrair=lambda b: FATO if b else "")
        d = r.documentos[0]
        self.assertEqual(d.origem_trecho, "PDF_OFICIAL")
        self.assertEqual(d.url_publica,
                         "https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=1423398")
        ler.assert_called_once_with("https://fnet.bmfbovespa.com.br/fnet/publico/downloadDocumento?id=1423398")
        self.assertIsNone(d.url_drive)
        self.assertEqual(d.status_drive, "NAO_LOCALIZADO_NA_BUSCA")
        consulta.assert_called_once()

    def test_fonte_oficial_com_hora_enriquece_link_indexado_do_mesmo_protocolo(self):
        self._doc(instante=None)
        oficial = ConsultaOficial([{"id_b3": "1423398", "tipo_documento": "Fato Relevante",
                                    "entregue_em": "30/12/2026 09:40"}])
        r = self._buscar(consulta=lambda *a: oficial, drive=_google_drive(),
                         extrair=lambda b: FATO if b else "")
        self.assertEqual(r.documentos[0].url_drive, DRIVE)
        self.assertEqual(r.documentos[0].status_drive, "EXISTE_LIDO")

    def test_sem_drive_preserva_texto_indexado_e_nao_afirma_ausencia(self):
        self._doc(texto=FATO)
        drive = _google_drive(None)
        r = self._buscar(drive=drive)
        self.assertEqual(r.documentos[0].status_drive, "INCONCLUSIVO")
        self.assertEqual(r.documentos[0].origem_trecho, "TEXTO_INDEXADO")
        self.assertIsNone(r.documentos[0].url_drive)
        drive.baixar_arquivo.assert_not_called()

    def test_drive_existe_mas_leitura_falha_fallback_oficial(self):
        self._doc()
        drive = _google_drive(True, leitura=False)
        r = self._buscar(drive=drive, ler_pdf=lambda _: b"%PDF-fake",
                         extrair=lambda b: FATO if b else "")
        self.assertEqual(r.documentos[0].status_drive, "EXISTE_NAO_LIDO")
        self.assertEqual(r.documentos[0].url_drive, DRIVE)
        self.assertEqual(r.documentos[0].origem_trecho, "PDF_OFICIAL")

    def test_pdf_acima_limite_nao_baixa(self):
        self._doc(texto=FATO)
        drive = _google_drive(True, tamanho=MAX_PDF + 1)
        r = self._buscar(drive=drive)
        self.assertEqual(r.documentos[0].status_drive, "EXISTE_NAO_LIDO")
        drive.baixar_arquivo.assert_not_called()

    def test_link_fora_drive_nao_e_seguido(self):
        self._doc(url="https://host-externo.example/file/d/arquivoTRXF123/view",
                  texto=FATO)
        drive = _google_drive(True)
        r = self._buscar(drive=drive)
        self.assertIsNone(r.documentos[0].url_drive)
        drive.baixar_arquivo.assert_not_called()

    def test_ignora_ativo_errado_futuro_e_antigo(self):
        self._doc(ativo=2, id_doc=1, protocolo="111")
        self._doc(instante="2026-12-30T16:00:00+00:00", id_doc=2, protocolo="222")
        self._doc(entrega="2026-12-25", instante="2026-12-25T12:00:00+00:00",
                  id_doc=3, protocolo="333")
        r = self._buscar()
        self.assertEqual(r.status, "SEM_DOCUMENTO_CONHECIDO")
        self.assertEqual(r.documentos, [])

    def test_data_do_dia_sem_hora_nao_prova_precedencia(self):
        self._doc(instante=None)
        r = self._buscar()
        self.assertEqual(r.status, "INCONCLUSIVO")
        self.assertEqual(r.documentos, [])
        self.assertTrue(any("sem horario" in a for a in r.avisos))

    def test_resultado_parcial_com_documento_indexado_explicito(self):
        self._doc(texto=FATO)
        r = self._buscar(consulta=lambda *a: ConsultaOficial(completa=False))
        self.assertEqual(r.status, "ENCONTRADO")
        self.assertFalse(r.busca_completa)
        self.assertFalse(r.para_dict()["busca_completa"])

    def test_resultado_parcial_sem_documento_nao_finge_ausencia(self):
        r = self._buscar(consulta=lambda *a: ConsultaOficial(completa=False))
        self.assertEqual(r.status, "INCONCLUSIVO")

    def test_falha_oficial_sem_documento(self):
        def falha(*args):
            raise TimeoutError("FNET indisponivel")
        r = self._buscar(consulta=falha)
        self.assertEqual(r.status, "INCONCLUSIVO")
        self.assertTrue(any("oficial indisponivel" in a for a in r.avisos))

    def test_sem_conteudo_nao_gera_causa(self):
        self._doc(resumo="Texto antigo gerado por IA, não confirmado.")
        r = self._buscar()
        self.assertEqual(r.status, "ENCONTRADO")
        self.assertEqual(r.documentos[0].status_evidencia, "RESUMO_PREEXISTENTE_NAO_VERIFICADO")
        self.assertTrue(any("motivo nao identificado" in a for a in r.avisos))

    def test_limites_materialidade_e_deduplicacao(self):
        for i in range(7):
            self._doc(id_doc=8000+i, protocolo=str(900+i), texto=FATO)
        r = self._buscar()
        self.assertEqual(len(r.documentos), 3)
        self.assertTrue(all(len(d.trecho) <= MAX_TRECHO for d in r.documentos))

    def test_hora_sem_fuso_nao_consulta(self):
        r = self._buscar(estado=datetime(2026, 12, 30, 12, 8))
        self.assertEqual(r.status, "INCONCLUSIVO")
        self.assertEqual(r.documentos, [])


class FonteOficialTeste(unittest.TestCase):
    @staticmethod
    def _http(itens, total):
        resposta = Mock()
        resposta.headers = {}
        resposta.status_code = 200
        resposta.iter_content.return_value = [
            json.dumps({"data": itens, "recordsFiltered": total}).encode()]
        resposta.__enter__ = lambda self: self
        resposta.__exit__ = lambda self, *a: False
        http = Mock()
        http.get.return_value = resposta
        return http

    def test_fnet_identidade_cnpj_sem_aceitar_ticker_de_cnpj_divergente(self):
        base = {"tipoDocumento": "Fato Relevante", "dataEntrega": "30/12/2026 09:40:00",
                "descricaoFundo": "TRXF11 TRX REAL ESTATE"}
        itens = [dict(base, id=1423398, cnpjFundo=CNPJ),
                 dict(base, id=7777, cnpjFundo="99999999000199"),
                 dict(base, id=8888, descricaoFundo="OUTR11", cnpjFundo=None)]
        http = self._http(itens, 3)
        r = _consulta_fnet(http, "TRXF11", CNPJ, OBSERVADO)
        self.assertFalse(r.completa)  # filtro devolveu outro CNPJ, sinal de parcial
        self.assertEqual([d["id_b3"] for d in r.documentos], ["1423398"])
        http.get.assert_called_once()
        self.assertEqual(http.get.call_args.kwargs["params"]["dataInicial"], "30/12/2026")
        self.assertEqual(http.get.call_args.kwargs["params"]["cnpjFundo"], CNPJ)
        self.assertFalse(http.get.call_args.kwargs["allow_redirects"])

    def test_fnet_cnpj_filtro_e_nome_oficial_corrobora_campo_ausente(self):
        # Shape verificado publicamente: cnpjFundo/idFundo nulos na
        # resposta filtrada do dia de TRXF11, nome legal presente.
        itens = [{"id": 1423398, "descricaoFundo": "TRX REAL ESTATE FUNDO DE INVESTIMENTO IMOBILIÁRIO RESPONSABILIDADE LIMITADA",
                  "cnpjFundo": None, "categoriaDocumento": "Fato Relevante",
                  "situacaoDocumento": "A", "dataEntrega": "30/12/2026 09:40"}]
        http = self._http(itens, 1)
        r = _consulta_fnet(http, "TRXF11", CNPJ, OBSERVADO, ("TRX REAL ESTATE",))
        self.assertTrue(r.completa)
        self.assertEqual(r.documentos[0]["id_b3"], "1423398")
        sem_nome = _consulta_fnet(http, "TRXF11", CNPJ, OBSERVADO)
        self.assertFalse(sem_nome.completa)
        self.assertEqual(sem_nome.documentos, [])
        sem_cnpj = Mock()
        r = _consulta_fnet(sem_cnpj, "TRXF11", None, OBSERVADO)
        self.assertFalse(r.completa)
        sem_cnpj.get.assert_not_called()

    def test_fnet_truncamento_explicito(self):
        itens = [{"id": i, "descricaoFundo": "OUTR11",
                  "cnpjFundo": "99999999000199"} for i in range(50)]
        http = self._http(itens, 400)
        r = _consulta_fnet(http, "TRXF11", CNPJ, OBSERVADO)
        self.assertFalse(r.completa)
        self.assertEqual(http.get.call_count, 3)

    def test_pdf_real_e_trecho_material(self):
        import fitz
        with fitz.open() as pdf:
            pagina = pdf.new_page()
            pagina.insert_text((35, 70), "Rendimento do fundo ajustado para R$ 0,60 por cota.")
            dados = pdf.tobytes()
        texto = _extrair_pdf(dados)
        trecho, material = _trecho_material(texto)
        self.assertTrue(material)
        self.assertIn("R$ 0,60", trecho)


if __name__ == "__main__":
    unittest.main()
