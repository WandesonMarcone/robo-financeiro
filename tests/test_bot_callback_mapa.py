"""O mapa de callbacks de ``bot/comandos.py`` sem importar o modulo.

Importar ``bot.comandos`` puxa o telebot e credenciais; por isso o teste le
o arquivo e analisa com ``ast``.
"""

import ast
import unittest
from pathlib import Path

# Chaves ``cmd_`` citadas no guia de ajuda (``bot/telegram_utils.py``,
# ``COMANDOS_AJUDA_USUARIO`` + ``COMANDOS_AJUDA_ADMIN``) que o mapa de
# ``callback_executar_comando`` deve continuar cobrindo.
CHAVES_DO_GUIA_DE_AJUDA = {
    "cmd_start",
    "cmd_menu",
    "cmd_relatorios",
    "cmd_docs",
    "cmd_help",
    "cmd_cancelar",
    "cmd_status",
    "cmd_forcar_varredura",
    "cmd_atualizar_ativo",
    "cmd_forcar_documentos",
    "cmd_forcar_docs_acoes",
    "cmd_processar_acoes_ia",
    "cmd_forcar_cvm",
    "cmd_forcar_fiis",
    "cmd_corrigir_setores_fiis",
    "cmd_gerar_resumos_ia",
    "cmd_alimentar_ia",
    "cmd_auditar_drive",
    "cmd_mapear_nomes",
    "cmd_resetar_docs",
    "cmd_revisao",
    "cmd_controles",
}


def _mapa_callback_executar_comando():
    caminho = Path(__file__).resolve().parents[1] / "bot" / "comandos.py"
    arvore = ast.parse(caminho.read_text(encoding="utf-8"))
    for no in ast.walk(arvore):
        if isinstance(no, ast.FunctionDef) and no.name == "callback_executar_comando":
            for stmt in ast.walk(no):
                if isinstance(stmt, ast.Assign):
                    for alvo in stmt.targets:
                        if isinstance(alvo, ast.Name) and alvo.id == "mapa":
                            mapa = {}
                            for chave, valor in zip(stmt.value.keys, stmt.value.values):
                                nome_handler = None
                                texto = None
                                if isinstance(valor, ast.Tuple) and len(valor.elts) == 2:
                                    primeiro, segundo = valor.elts
                                    if isinstance(primeiro, ast.Constant):
                                        texto = primeiro.value
                                    if isinstance(segundo, ast.Name):
                                        nome_handler = segundo.id
                                    elif isinstance(segundo, ast.Constant):
                                        nome_handler = segundo.value
                                mapa[chave.value] = (texto, nome_handler)
                            return mapa
    raise AssertionError("mapa nao encontrado em callback_executar_comando")


class TestBotCallbackMapa(unittest.TestCase):
    def test_cmd_forcar_documentos_chama_forcar_documentos_ativo(self):
        mapa = _mapa_callback_executar_comando()
        self.assertIn("cmd_forcar_documentos", mapa)
        self.assertEqual(
            mapa["cmd_forcar_documentos"],
            ("/forcar_documentos", "forcar_documentos_ativo"),
        )

    def test_chaves_do_guia_de_ajuda_continuam_no_mapa(self):
        mapa = _mapa_callback_executar_comando()
        faltando = sorted(CHAVES_DO_GUIA_DE_AJUDA - set(mapa))
        self.assertEqual(faltando, [])


if __name__ == "__main__":
    unittest.main()
