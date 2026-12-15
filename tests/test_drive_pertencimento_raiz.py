"""Auditoria de segurança 15/12/2026 (item a): operações por ID no Drive.

Ler/mover/excluir documento só pode acontecer para arquivo cuja cadeia de
pais chega à pasta raiz do robô (DRIVE_ROOT_FOLDER_ID). Fora dela, sem raiz
configurada ou com consulta inconclusiva, a operação é recusada sem tocar
no arquivo (falha fechado). Estes testes falhariam no código anterior, que
operava direto pelo file_id vindo de ``url_pdf`` no banco.
"""
import unittest
from unittest.mock import patch

from modules.GoogleDriveManager import GoogleDriveManager

RAIZ = "raiz-dados-financeiros"


class _Erro404(Exception):
    status_code = 404


class _Requisicao:
    def __init__(self, resultado=None, erro=None):
        self._resultado = resultado
        self._erro = erro

    def execute(self):
        if self._erro is not None:
            raise self._erro
        return self._resultado


class _ArquivosFalsos:
    """Drive falso: mapa id -> metadado; registra update/delete/get_media."""

    def __init__(self, metas):
        self.metas = metas
        self.updates = []
        self.deletes = []
        self.medias = []

    def get(self, fileId, fields=None, supportsAllDrives=None):
        if fileId not in self.metas:
            return _Requisicao(erro=_Erro404("file not found"))
        return _Requisicao(resultado=dict(self.metas[fileId]))

    def update(self, fileId, **kwargs):
        self.updates.append((fileId, kwargs))
        return _Requisicao(resultado={"id": fileId, "webViewLink": "https://x/d"})

    def delete(self, fileId, supportsAllDrives=None):
        self.deletes.append(fileId)
        return _Requisicao(resultado={})

    def get_media(self, fileId, supportsAllDrives=None):
        self.medias.append(fileId)
        return object()


class _ServicoFalso:
    def __init__(self, metas):
        self._arquivos = _ArquivosFalsos(metas)

    def files(self):
        return self._arquivos


def _gerente(metas, raiz=RAIZ):
    gerente = GoogleDriveManager.__new__(GoogleDriveManager)
    gerente.root_folder_id = raiz
    gerente.service = _ServicoFalso(metas)
    return gerente


def _metas_base():
    return {
        # documento do robô: raiz -> Documentos -> REVISÃO -> doc
        "doc-robo": {"id": "doc-robo", "parents": ["revisao"], "trashed": False},
        "revisao": {"id": "revisao", "parents": ["documentos"]},
        "documentos": {"id": "documentos", "parents": [RAIZ]},
        # arquivo pessoal fora da pasta do robô
        "doc-pessoal": {"id": "doc-pessoal", "parents": ["pasta-pessoal"], "trashed": False},
        "pasta-pessoal": {"id": "pasta-pessoal", "parents": []},
    }


class TestPertencimentoRaiz(unittest.TestCase):
    def test_documento_do_robo_esta_dentro(self):
        gerente = _gerente(_metas_base())
        estado, _ = gerente._pertencimento_raiz("doc-robo")
        self.assertEqual("dentro", estado)

    def test_arquivo_pessoal_esta_fora(self):
        gerente = _gerente(_metas_base())
        estado, _ = gerente._pertencimento_raiz("doc-pessoal")
        self.assertEqual("fora", estado)

    def test_propria_raiz_nao_e_documento(self):
        gerente = _gerente(_metas_base())
        estado, _ = gerente._pertencimento_raiz(RAIZ)
        self.assertEqual("fora", estado)

    def test_inexistente_e_ausente(self):
        gerente = _gerente(_metas_base())
        estado, _ = gerente._pertencimento_raiz("nao-existe")
        self.assertEqual("ausente", estado)

    def test_sem_raiz_configurada_e_inconclusivo(self):
        gerente = _gerente(_metas_base(), raiz="")
        estado, _ = gerente._pertencimento_raiz("doc-robo")
        self.assertEqual("inconclusivo", estado)

    def test_erro_de_consulta_e_inconclusivo(self):
        metas = _metas_base()
        gerente = _gerente(metas)
        with patch.object(
            gerente.service._arquivos,
            "get",
            return_value=_Requisicao(erro=RuntimeError("drive fora do ar")),
        ):
            estado, _ = gerente._pertencimento_raiz("doc-robo")
        self.assertEqual("inconclusivo", estado)

    def test_ciclo_de_pais_nao_trava_e_recusa(self):
        metas = {
            "a": {"id": "a", "parents": ["b"]},
            "b": {"id": "b", "parents": ["a"]},
        }
        gerente = _gerente(metas)
        estado, _ = gerente._pertencimento_raiz("a")
        self.assertIn(estado, ("fora", "inconclusivo"))


class TestOperacoesRecusamForaDaRaiz(unittest.TestCase):
    def test_baixar_fora_da_raiz_retorna_none_sem_get_media(self):
        gerente = _gerente(_metas_base())
        self.assertIsNone(gerente.baixar_arquivo("doc-pessoal"))
        self.assertEqual([], gerente.service._arquivos.medias)

    def test_deletar_fora_da_raiz_retorna_false_sem_delete(self):
        gerente = _gerente(_metas_base())
        self.assertFalse(gerente.deletar_arquivo("doc-pessoal"))
        self.assertEqual([], gerente.service._arquivos.deletes)

    def test_deletar_inexistente_conta_como_ja_apagado(self):
        gerente = _gerente(_metas_base())
        self.assertTrue(gerente.deletar_arquivo("nao-existe"))
        self.assertEqual([], gerente.service._arquivos.deletes)

    def test_deletar_dentro_da_raiz_apaga(self):
        gerente = _gerente(_metas_base())
        self.assertTrue(gerente.deletar_arquivo("doc-robo"))
        self.assertEqual(["doc-robo"], gerente.service._arquivos.deletes)

    def test_mover_fora_da_raiz_retorna_none_sem_update(self):
        gerente = _gerente(_metas_base())
        self.assertIsNone(
            gerente.mover_arquivo_da_revisao_por_id(
                "doc-pessoal", "MXRF11", "2026-12", "novo.pdf"
            )
        )
        self.assertIsNone(gerente.mover_arquivo("doc-pessoal", "MXRF11", "2026-12"))
        self.assertEqual([], gerente.service._arquivos.updates)

    def test_arquivo_existe_fora_da_raiz_e_inconclusivo(self):
        # None (não False): a auditoria não apaga o registro no banco com
        # base num arquivo que não pertence ao robô.
        gerente = _gerente(_metas_base())
        self.assertIsNone(gerente.arquivo_existe("doc-pessoal"))

    def test_arquivo_existe_dentro_e_ausente(self):
        gerente = _gerente(_metas_base())
        self.assertTrue(gerente.arquivo_existe("doc-robo"))
        self.assertFalse(gerente.arquivo_existe("nao-existe"))


if __name__ == "__main__":
    unittest.main()
