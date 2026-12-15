"""Regressões da deduplicação de documentos de ações pelo link original.

Causa (item 10 do espaço): o coletor deduplicava por
`url_pdf == link`, mas o atualizador sobrescreve `url_pdf` com o link
do Drive depois do upload — na coleta seguinte o documento não era
reconhecido e virava duplicata. A correção guarda o link original em
`url_origem` (nunca sobrescrito) e deduplica por ele, com fallback
para `url_pdf` (linhas antigas ainda não processadas).
"""

import csv
import io
import unittest
import zipfile
from datetime import date
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import pipeline_dados.modelos_catalogo  # registra a tabela empresas no Base
from pipeline_dados.banco_dados import Ativo, Base, DocumentosQualitativos, TipoAtivo
from pipeline_dados.coletor_docs_acoes import RelatoriosAcoesCVM

CNPJ_BBAS3 = "00.000.000/0001-91"
LINK_CVM = "https://cvm.example/atual.pdf"
LINK_DRIVE = "https://drive.google.com/file/d/XYZ/view"
DATA_DOC = date(2026, 12, 2)
DATA_INICIO = date(2026, 12, 1)
DATA_FIM = date(2026, 12, 3)


def _zip_ipe(linhas):
    texto = io.StringIO()
    escritor = csv.DictWriter(
        texto,
        fieldnames=["CNPJ_Companhia", "Link_Download", "Data_Referencia", "Categoria", "Assunto"],
        delimiter=";",
    )
    escritor.writeheader()
    escritor.writerows(linhas)
    conteudo = io.BytesIO()
    with zipfile.ZipFile(conteudo, "w") as pacote:
        pacote.writestr("ipe_cia_aberta_2026.csv", texto.getvalue().encode("latin1"))
    return conteudo.getvalue()


def _linha(link, data=DATA_DOC, categoria="Apresentação de Resultados", assunto="Resultado do trimestre"):
    return {
        "CNPJ_Companhia": CNPJ_BBAS3,
        "Link_Download": link,
        "Data_Referencia": data.isoformat(),
        "Categoria": categoria,
        "Assunto": assunto,
    }


def _sessao_com_ativo():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    sessao.add(Ativo(ticker="BBAS3", cnpj=CNPJ_BBAS3, tipo=TipoAtivo.ACAO))
    sessao.commit()
    return engine, sessao


def _coletar(sessao, linhas):
    resposta = SimpleNamespace(status_code=200, content=_zip_ipe(linhas))
    return RelatoriosAcoesCVM(
        session=sessao,
        http_get=lambda *_args, **_kwargs: resposta,
    ).vasculhar_documentos(data_inicio=DATA_INICIO, data_fim=DATA_FIM)


class TesteDedupDocumentosAcoes(unittest.TestCase):
    def test_documento_ja_processado_nao_e_gravado_de_novo(self):
        engine, sessao = _sessao_com_ativo()
        try:
            ativo = sessao.query(Ativo).first()
            sessao.add(DocumentosQualitativos(
                ativo_id=ativo.id,
                data_publicacao=DATA_DOC,
                tipo_documento="Apresentação de Resultados",
                url_pdf=LINK_DRIVE,
                url_origem=LINK_CVM,
                assunto="Resultado do trimestre",
                status_processamento="SALVO_DRIVE",
            ))
            sessao.commit()

            resultado = _coletar(sessao, [_linha(LINK_CVM)])

            documentos = sessao.query(DocumentosQualitativos).all()
            self.assertEqual(resultado.gravados, 0)
            self.assertEqual(resultado.ja_existentes, 1)
            self.assertEqual(len(documentos), 1)
            self.assertEqual(documentos[0].url_origem, LINK_CVM)
            self.assertEqual(documentos[0].url_pdf, LINK_DRIVE)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_legado_processado_e_reparado_em_vez_de_duplicar(self):
        """Regressao (lote 12/12): linha legada sem url_origem.

        A linha foi processada antes da migration 0036: `url_pdf` ja e
        o link do Drive e `url_origem` e NULL, entao o dedup por link
        nao a enxerga e a coleta gravaria duplicata (foi o que gerou
        os pares legado/novo de 01-04/12 em producao). O correto e
        reconhecer pela identidade restante (ativo, data, tipo,
        assunto) e REPARAR a linha com o link original, sem gravar
        nada novo.
        """
        engine, sessao = _sessao_com_ativo()
        try:
            ativo = sessao.query(Ativo).first()
            sessao.add(DocumentosQualitativos(
                ativo_id=ativo.id,
                data_publicacao=DATA_DOC,
                tipo_documento="Apresentação de Resultados",
                url_pdf=LINK_DRIVE,
                url_origem=None,
                assunto="Resultado do trimestre",
                status_processamento="SALVO_DRIVE",
            ))
            sessao.commit()

            resultado = _coletar(sessao, [_linha(LINK_CVM)])

            documentos = sessao.query(DocumentosQualitativos).all()
            self.assertEqual(resultado.gravados, 0)
            self.assertEqual(resultado.ja_existentes, 1)
            self.assertEqual(len(documentos), 1)
            self.assertEqual(documentos[0].url_origem, LINK_CVM)
            self.assertEqual(documentos[0].url_pdf, LINK_DRIVE)
        finally:
            sessao.close()
            engine.dispose()

    def test_legado_mesmo_dia_mesmo_tipo_assunto_diferente_e_gravado(self):
        """A tripla (ativo, data, tipo) sozinha NAO e chave de dedup.

        Dois comunicados distintos do mesmo dia e tipo (assuntos
        diferentes, como GGBR4 em 01/12) nao podem ser confundidos:
        a linha legada com outro assunto nao impede a gravacao do
        documento novo.
        """
        engine, sessao = _sessao_com_ativo()
        try:
            ativo = sessao.query(Ativo).first()
            sessao.add(DocumentosQualitativos(
                ativo_id=ativo.id,
                data_publicacao=DATA_DOC,
                tipo_documento="Apresentação de Resultados",
                url_pdf=LINK_DRIVE,
                url_origem=None,
                assunto="Outro assunto qualquer",
                status_processamento="SALVO_DRIVE",
            ))
            sessao.commit()

            resultado = _coletar(sessao, [_linha(LINK_CVM)])

            documentos = sessao.query(DocumentosQualitativos).all()
            self.assertEqual(resultado.gravados, 1)
            self.assertEqual(len(documentos), 2)
        finally:
            sessao.close()
            engine.dispose()

    def test_legado_assunto_vazio_nao_usa_braco_legado(self):
        """Assunto vazio nao discrimina: o braco legado nao dispara.

        Com assunto vazio no documento novo, uma linha legada do
        mesmo dia e tipo nao pode ser identificada com seguranca —
        o coletor grava o documento (comportamento conservador: e
        melhor uma possivel duplicata do que perder um documento
        real). A linha legada continua protegida pelo dedup por link
        quando o documento voltar com o link original registrado.
        """
        engine, sessao = _sessao_com_ativo()
        try:
            ativo = sessao.query(Ativo).first()
            sessao.add(DocumentosQualitativos(
                ativo_id=ativo.id,
                data_publicacao=DATA_DOC,
                tipo_documento="Apresentação de Resultados",
                url_pdf=LINK_DRIVE,
                url_origem=None,
                assunto="",
                status_processamento="SALVO_DRIVE",
            ))
            sessao.commit()

            resultado = _coletar(sessao, [_linha(LINK_CVM, assunto="")])

            documentos = sessao.query(DocumentosQualitativos).all()
            self.assertEqual(resultado.gravados, 1)
            self.assertEqual(len(documentos), 2)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_novo_e_gravado_com_url_origem(self):
        engine, sessao = _sessao_com_ativo()
        try:
            resultado = _coletar(sessao, [_linha(LINK_CVM)])

            documentos = sessao.query(DocumentosQualitativos).all()
            self.assertEqual(resultado.gravados, 1)
            self.assertEqual(len(documentos), 1)
            self.assertEqual(documentos[0].url_pdf, LINK_CVM)
            self.assertEqual(documentos[0].url_origem, LINK_CVM)
        finally:
            sessao.close()
            engine.dispose()

    def test_documento_legado_sem_url_origem_ainda_e_reconhecido(self):
        engine, sessao = _sessao_com_ativo()
        try:
            ativo = sessao.query(Ativo).first()
            sessao.add(DocumentosQualitativos(
                ativo_id=ativo.id,
                data_publicacao=DATA_DOC,
                tipo_documento="Apresentação de Resultados",
                url_pdf=LINK_CVM,
                url_origem=None,
                assunto="Resultado do trimestre",
                status_processamento="PENDENTE_ACAO",
            ))
            sessao.commit()

            resultado = _coletar(sessao, [_linha(LINK_CVM)])

            documentos = sessao.query(DocumentosQualitativos).all()
            self.assertEqual(resultado.gravados, 0)
            self.assertEqual(resultado.ja_existentes, 1)
            self.assertEqual(len(documentos), 1)
        finally:
            sessao.close()
            engine.dispose()

    def test_mesmo_ativo_outro_documento_e_gravado(self):
        engine, sessao = _sessao_com_ativo()
        try:
            ativo = sessao.query(Ativo).first()
            sessao.add(DocumentosQualitativos(
                ativo_id=ativo.id,
                data_publicacao=DATA_DOC,
                tipo_documento="Apresentação de Resultados",
                url_pdf=LINK_DRIVE,
                url_origem=LINK_CVM,
                assunto="Resultado do trimestre",
                status_processamento="SALVO_DRIVE",
            ))
            sessao.commit()

            resultado = _coletar(sessao, [_linha(
                "https://cvm.example/outro.pdf", data=date(2026, 12, 3)
            )])

            documentos = sessao.query(DocumentosQualitativos).all()
            self.assertEqual(resultado.gravados, 1)
            self.assertEqual(len(documentos), 2)
        finally:
            sessao.close()
            engine.dispose()

    def test_dois_documentos_mesmo_dia_mesmo_tipo_links_diferentes(self):
        engine, sessao = _sessao_com_ativo()
        try:
            resultado = _coletar(sessao, [
                _linha("https://cvm.example/primeiro.pdf"),
                _linha("https://cvm.example/segundo.pdf"),
            ])

            documentos = sessao.query(DocumentosQualitativos).all()
            self.assertEqual(resultado.gravados, 2)
            self.assertEqual(len(documentos), 2)
            self.assertEqual(
                {d.url_origem for d in documentos},
                {"https://cvm.example/primeiro.pdf", "https://cvm.example/segundo.pdf"},
            )
        finally:
            sessao.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
