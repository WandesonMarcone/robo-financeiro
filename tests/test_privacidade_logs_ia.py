"""Auditoria de segurança 15/12/2026, itens (c) e (e).

(c) Cartão de novo cadastro e logs não duplicam e-mail/IDs/texto integral.
(e) IA interativa recebe trechos com redação básica e erro de conversão
    não imprime a resposta bruta.
Estes testes falhariam no código anterior.
"""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from modules.privacidade import (
    mascarar_email,
    mascarar_id_longo,
    mascarar_identificador,
    mascarar_username,
    redigir_dados_pessoais,
)


class TestMascaramento(unittest.TestCase):
    def test_email_mascarado_mantem_dominio(self):
        self.assertEqual("j***@exemplo.com", mascarar_email("joao.silva@exemplo.com"))
        self.assertEqual("Não informado", mascarar_email(""))
        self.assertEqual("Não informado", mascarar_email(None))

    def test_identificador_mascarado(self):
        self.assertEqual("***7890", mascarar_identificador(1234567890))
        self.assertEqual("***", mascarar_identificador(42))
        self.assertEqual("-", mascarar_identificador(None))

    def test_id_longo_mascara_telegram_mantem_interno(self):
        self.assertEqual("***7890", mascarar_id_longo(1234567890))
        self.assertEqual("17", mascarar_id_longo(17))

    def test_username_mascarado(self):
        self.assertEqual("@jo***", mascarar_username("joaosilva"))
        self.assertIsNone(mascarar_username(""))


class TestRedacao(unittest.TestCase):
    def test_remove_email_cpf_telefone(self):
        texto = (
            "Contato: joao.silva@exemplo.com, CPF 123.456.789-09, "
            "tel (11) 98765-4321 ou +55 11 98765-4321."
        )
        redigido = redigir_dados_pessoais(texto)
        self.assertNotIn("joao.silva@exemplo.com", redigido)
        self.assertNotIn("123.456.789-09", redigido)
        self.assertNotIn("98765-4321", redigido)

    def test_nao_remove_indicadores_financeiros(self):
        texto = "DY de 0,85% ao mês, P/VP 0,92, vacância 3,1%, CNPJ 12.345.678/0001-90."
        self.assertEqual(texto, redigir_dados_pessoais(texto))


class TestCartaoCadastro(unittest.TestCase):
    def test_cartao_sem_email_ids_integrais(self):
        from bot.cadastro import _texto_solicitacao

        dto = SimpleNamespace(
            id=17,
            nome="João da Silva",
            email="joao.silva@exemplo.com",
            telegram_user_id=1234567890,
            telegram_chat_id=1234567890,
            criado_em=None,
            status="pendente",
        )
        texto = _texto_solicitacao(
            dto, nome_telegram="João S.", username="joaosilva"
        )
        self.assertIn("Solicitação #17", texto)
        self.assertIn("João da Silva", texto)
        self.assertIn("j***@exemplo.com", texto)
        self.assertNotIn("joao.silva@exemplo.com", texto)
        self.assertNotIn("1234567890", texto)
        self.assertNotIn("@joaosilva", texto)
        self.assertNotIn("João S.", texto)


class TestAuditoriaCadastro(unittest.TestCase):
    def test_log_sem_autor_username_nome_integrais(self):
        from bot import cadastro

        with self.assertLogs("robo.auditoria", level="INFO") as capturado:
            cadastro._registrar_auditoria(
                1234567890,
                17,
                "solicitacao",
                "criada",
                username="joaosilva",
                nome_telegram="João da Silva",
            )
        linha = "\n".join(capturado.output)
        self.assertNotIn("1234567890", linha)
        self.assertNotIn("joaosilva", linha)
        self.assertNotIn("João da Silva", linha)
        self.assertIn("solicitacao=17", linha)


class TestDescreverUpdate(unittest.TestCase):
    def _update_texto(self, texto):
        return SimpleNamespace(
            message=SimpleNamespace(
                text=texto,
                chat=SimpleNamespace(id=1234567890),
                content_type="text",
            ),
            callback_query=None,
        )

    def test_texto_livre_nao_vai_para_log(self):
        from bot.telegram_utils import descrever_update

        descricao = descrever_update(self._update_texto("joao.silva@exemplo.com"))
        self.assertNotIn("joao.silva", descricao)
        self.assertNotIn("1234567890", descricao)

    def test_comando_registrado_so_pelo_nome(self):
        from bot.telegram_utils import descrever_update

        descricao = descrever_update(self._update_texto("/start segredo"))
        self.assertIn("comando=/start", descricao)
        self.assertNotIn("segredo", descricao)


class TestAuditoriaSaidaBot(unittest.TestCase):
    def test_resposta_ao_admin_nao_e_registrada_integra(self):
        from bot.loader import BotAutorizado

        bot = BotAutorizado.__new__(BotAutorizado)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TELEGRAM_AUDITORIA_DETALHADA", None)
            with self.assertLogs("robo.telegram", level="INFO") as capturado:
                bot._auditoria_saida(
                    "send_message",
                    lambda: SimpleNamespace(message_id=1),
                    chat_id=1234567890,
                    texto="E-mail: joao.silva@exemplo.com",
                )
        linha = "\n".join(capturado.output)
        self.assertNotIn("joao.silva@exemplo.com", linha)
        self.assertNotIn("1234567890", linha)
        self.assertIn("texto_len=", linha)


class TestIaInterativa(unittest.TestCase):
    def test_prompt_sem_email_cpf_telefone(self):
        from modules.module_ia import construir_prompt_interativo, montar_resumo_docs_ia

        doc = SimpleNamespace(
            data_publicacao=None,
            texto_extraido=(
                "Relatório gerencial. Contato do administrador: "
                "ri@fundo-exemplo.com.br, CPF 123.456.789-09, "
                "telefone (11) 98765-4321. DY de 0,85%."
            ),
            assunto="",
            tipo_documento="Relatório Gerencial",
        )
        resumo = montar_resumo_docs_ia([doc])
        prompt = construir_prompt_interativo(
            "MXRF11", "fii", "resumo", resumo, fatos=["Preco: 10,20"]
        )
        for vazamento in (
            "ri@fundo-exemplo.com.br",
            "123.456.789-09",
            "98765-4321",
        ):
            self.assertNotIn(vazamento, prompt)
        self.assertIn("0,85%", prompt)

    def test_erro_json_nao_imprime_resposta_bruta(self):
        import modules.module_ia as module_ia

        with patch.object(
            module_ia,
            "analisar_fatos_com_ia",
            return_value="resposta com joao.silva@exemplo.com sem json",
        ):
            with self.assertLogs("robo.ia", level="WARNING") as capturado:
                resultado = module_ia.gerar_resumo_fii_para_imagem(
                    "MXRF11", "texto do relatorio"
                )
        self.assertIsNone(resultado)
        self.assertNotIn("joao.silva@exemplo.com", "\n".join(capturado.output))


if __name__ == "__main__":
    unittest.main()
