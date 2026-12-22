"""Pergunta no Telegram para FII sem classificação + composição diária."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.pergunta_classificacao_fii import (
    montar_mensagem_pergunta,
    montar_teclado_pergunta,
    processar_callback_pergunta,
    responder_pergunta_classificacao,
    sincronizar_perguntas_classificacao,
)
from services.taxonomia_fiis_automatica import corrigir_taxonomia_fiis


def _linha_cvm(imoveis=0, papel=0, cotas=0, spe=0, total=100.0):
    return {
        "Data_Referencia": "2026-10-01", "Versao": "1",
        "Total_Investido": str(total),
        "Direitos_Bens_Imoveis": str(imoveis),
        "CRI_CRA": str(papel), "FII": str(cotas),
        "Cotas_Sociedades_Atividades_FII": str(spe),
    }


def _planilha(linhas):
    aba = Mock()
    aba.get_all_values.return_value = [["Ticker", "Tipo", "Segmento"]] + linhas
    planilha = Mock()
    planilha.worksheet.return_value = aba
    return planilha, aba


def _corrigir(planilha, **kwargs):
    sincronizador = kwargs.pop("sincronizador", Mock(return_value={}))
    with patch("services.taxonomia_fiis_automatica._documentos_por_ticker",
               return_value=kwargs.pop("documentos", {})), \
         patch("services.taxonomia_fiis_automatica._tickers_manualmente_bloqueados",
               return_value=kwargs.pop("bloqueados", set())), \
         patch("services.taxonomia_fiis_automatica._ativos_fii_por_ticker",
               return_value=kwargs.pop("ativos", {})), \
         patch("services.taxonomia_fiis_automatica._detalhes_ativos_fii",
               return_value=kwargs.pop("detalhes", {})), \
         patch("services.taxonomia_fiis_automatica._classificacoes_evidencia_aplicada",
               return_value=kwargs.pop("evidencias_aplicadas", {})), \
         patch("services.taxonomia_fiis_automatica._evidencias_ja_registradas",
               return_value=set()), \
         patch("services.taxonomia_fiis_automatica._registrar_evidencias") as registrar, \
         patch("services.taxonomia_fiis_automatica._sincronizar_catalogo_fiis",
               return_value=0):
        resultado = corrigir_taxonomia_fiis(
            planilha=planilha, sincronizador_perguntas=sincronizador, **kwargs)
    return resultado, registrar, sincronizador


class FluxoDiarioTaxonomiaTests(unittest.TestCase):
    def test_processamento_diario_liga_contingencia_e_pergunta(self):
        from scripts import processar_documentos_pendentes as script

        lote = SimpleNamespace(
            fila=0, lote=0, processados=0, salvo_drive=0, revisao=0,
            erros=0, sem_fonte=0, adiados=0, notificados=0, itens=[],
            erro=None, tentados=0, recuperados=0, ainda_em_erro=0,
            esgotados=0, persistentes=0)
        corrigir = Mock(return_value={"quantidade_corrigida": 0})
        with patch.object(script, "iniciar_evento", return_value=1), \
             patch.object(script, "concluir_evento"), \
             patch.object(script, "registrar_resultado"), \
             patch.object(script, "medir_fila", return_value={
                 "fii": 0, "acoes": 0, "acima_24h": 0, "sem_horario": 0, "revisao": 0}), \
             patch.object(script, "arquivar_fora_da_janela", return_value={
                 "fiis": 0, "acoes": 0, "inicio_fiis": "2026-12-01",
                 "inicio_acoes": "2026-12-01", "fim": "2026-12-11"}), \
             patch.object(script, "reclassificar_apresentacoes_resultados_acoes",
                          return_value=0), \
             patch.object(script, "rotina_retry_erros_documentos",
                          return_value=lote), \
             patch.object(script, "rotina_processar_pendentes",
                          return_value=lote), \
             patch.object(script, "rotina_processar_acoes",
                          return_value=lote), \
             patch.object(script, "corrigir_taxonomia_fiis", corrigir), \
             patch("atualizador_documentos.enviar_relatorio_processamento_documental",
                   return_value=True):
            script.main()
        corrigir.assert_called_once_with(
            usar_contingencia=True,
            perguntar_sem_classificacao=True,
        )

    def test_nd_com_composicao_inconclusiva_gera_candidato_com_contexto(self):
        cnpj = "12345678000190"
        planilha, _aba = _planilha([["NOVO11", "N/D", "N/D"]])
        resultado, _registrar, sincronizador = _corrigir(
            planilha, usar_contingencia=True, segmentos={"NOVO11": "Outros"},
            composicoes_cvm={cnpj: (_linha_cvm(papel=20, cotas=80), "Outros")},
            ativos={"NOVO11": (1, cnpj)},
            detalhes={"NOVO11": {"nome": "Fundo Novo", "setor_catalogo": None}},
            perguntar_sem_classificacao=True)
        self.assertEqual(resultado["sem_evidencia"], ["NOVO11"])
        candidato = resultado["detalhes_sem_evidencia"][0]
        self.assertEqual(candidato["nome"], "Fundo Novo")
        self.assertEqual(
            candidato["composicao"]["percentuais"]["cotas_fii"], 0.8)
        self.assertFalse(candidato["adiada"])
        sincronizador.assert_called_once()
        self.assertEqual(
            sincronizador.call_args.args[0][0]["ticker"], "NOVO11")
        self.assertTrue(sincronizador.call_args.kwargs["fechar_ausentes"])

    def test_rztr_fora_da_planilha_e_alcancado_com_sugestao_do_catalogo(self):
        cnpj = "12345678000190"
        planilha, _aba = _planilha([])
        resultado, _registrar, sincronizador = _corrigir(
            planilha, usar_contingencia=True, segmentos={},
            composicoes_cvm={cnpj: (_linha_cvm(papel=20, cotas=80), "Outros")},
            ativos={"RZTR11": (7, cnpj)},
            detalhes={"RZTR11": {"nome": "Riza Terrax",
                                 "setor_catalogo": None}},
            perguntar_sem_classificacao=True)
        candidato = resultado["detalhes_sem_evidencia"][0]
        self.assertEqual(candidato["ticker"], "RZTR11")
        self.assertTrue(candidato["fora_da_planilha"])
        self.assertEqual(candidato["sugestao_catalogo"],
                         {"tipo": "Híbrido", "segmento": "Misto"})
        sincronizador.assert_called_once()

    def test_classificado_bloqueado_e_evidencia_nao_geram_pergunta(self):
        planilha, _aba = _planilha([["KNSC11", "N/D", "N/D"]])
        resultado, _registrar, sincronizador = _corrigir(
            planilha, usar_contingencia=True, segmentos={},
            composicoes_cvm={},
            ativos={"KNSC11": (1, None), "BLOQ11": (2, None),
                    "EVID11": (3, None)},
            bloqueados={"BLOQ11"},
            evidencias_aplicadas={"EVID11": ("Papel", "CRI")},
            perguntar_sem_classificacao=True)
        self.assertEqual(resultado["sem_evidencia"], [])
        self.assertEqual(sincronizador.call_args.args[0], [])

    def test_falha_cvm_adia_pergunta_e_nao_pergunta_classificado(self):
        cnpj = "12345678000190"
        planilha, _aba = _planilha([
            ["NOVO11", "N/D", "N/D"],
            ["KNSC11", "N/D", "N/D"],
        ])
        resultado, _registrar, sincronizador = _corrigir(
            planilha, usar_contingencia=True, segmentos={},
            composicoes_cvm={},  # rede/formato: nenhuma composição voltou
            ativos={"NOVO11": (1, cnpj), "KNSC11": (2, cnpj)},
            perguntar_sem_classificacao=True)
        self.assertEqual(resultado["sem_evidencia"], ["NOVO11"])
        candidato = sincronizador.call_args.args[0][0]
        self.assertTrue(candidato["adiada"])
        self.assertTrue(candidato["composicao_indisponivel"])

    def test_composicao_resolve_fii_fora_da_planilha_sem_pergunta(self):
        cnpj = "12345678000190"
        planilha, _aba = _planilha([])
        resultado, registrar, sincronizador = _corrigir(
            planilha, usar_contingencia=True, segmentos={},
            composicoes_cvm={
                cnpj: (_linha_cvm(papel=90, cotas=10), "Multicategoria")},
            ativos={"NOVO11": (1, cnpj)},
            perguntar_sem_classificacao=True)
        self.assertEqual(resultado["sem_evidencia"], [])
        self.assertEqual(resultado["corrigidos"][0]["tipo"], "Papel")
        evidencias = registrar.call_args.args[0]
        self.assertEqual(evidencias[0]["fonte"],
                         "CVM_COMPOSICAO_INFORME_MENSAL")
        self.assertEqual(sincronizador.call_args.args[0], [])


class _AbaFake:
    def __init__(self, linhas):
        self.linhas = [list(linha) for linha in linhas]
        self.atualizacoes = []

    def get_all_values(self):
        return [list(linha) for linha in self.linhas]

    def batch_update(self, atualizacoes, value_input_option=None):
        self.atualizacoes.extend(atualizacoes)
        for item in atualizacoes:
            celula = item["range"]
            coluna = "".join(ch for ch in celula if ch.isalpha())
            indice = int("".join(ch for ch in celula if ch.isdigit()))
            while len(self.linhas) < indice:
                self.linhas.append([])
            posicao = ord(coluna) - ord("A")
            while len(self.linhas[indice - 1]) <= posicao:
                self.linhas[indice - 1].append("")
            self.linhas[indice - 1][posicao] = item["values"][0][0]


class _PlanilhaFake:
    def __init__(self, linhas):
        self.aba = _AbaFake(linhas)

    def worksheet(self, nome):
        assert nome == "BD_FIIs"
        return self.aba


class PerguntaDuravelTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        with self.engine.begin() as conexao:
            conexao.execute(text("""
                CREATE TABLE ativos (
                    id INTEGER PRIMARY KEY, ticker TEXT, tipo TEXT)"""))
            conexao.execute(text("""
                CREATE TABLE sobreposicoes_manuais_ativos (
                    ativo_id INTEGER PRIMARY KEY, classe TEXT, segmento TEXT,
                    estrategia TEXT, bloqueado BOOLEAN, origem TEXT,
                    atualizado_em TIMESTAMP)"""))
            conexao.execute(text("""
                CREATE TABLE evidencias_taxonomia_ativos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, ativo_id INTEGER,
                    classe TEXT, segmento TEXT, fonte TEXT,
                    documento_id INTEGER, trecho TEXT, confianca TEXT,
                    aplicado BOOLEAN, criado_em TIMESTAMP
                        DEFAULT CURRENT_TIMESTAMP)"""))
            conexao.execute(text("""
                CREATE TABLE ativos_catalogo (
                    ticker TEXT, tipo TEXT, setor TEXT,
                    data_atualizacao TIMESTAMP)"""))
            conexao.execute(text("""
                CREATE TABLE perguntas_classificacao_fii (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, ativo_id INTEGER,
                    ticker TEXT, status TEXT, chat_id TEXT,
                    message_id INTEGER, contexto TEXT,
                    tentativas_envio INTEGER DEFAULT 0,
                    resposta_tipo TEXT, resposta_segmento TEXT,
                    criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    enviado_em TIMESTAMP, respondido_em TIMESTAMP,
                    encerrado_em TIMESTAMP)"""))
            conexao.execute(text("""
                CREATE UNIQUE INDEX uq_pergunta_pendente
                ON perguntas_classificacao_fii (upper(ticker))
                WHERE status = 'PENDENTE'"""))
            conexao.execute(text(
                "INSERT INTO ativos VALUES (7, 'RZTR11', 'FII')"))
            conexao.execute(text(
                "INSERT INTO ativos VALUES (8, 'NOVO11', 'FII')"))
        self.session_factory = sessionmaker(bind=self.engine)

    def _candidato(self, **extras):
        candidato = {
            "ticker": "RZTR11", "ativo_id": 7, "nome": "Riza Terrax",
            "tipo_atual": "N/D", "segmento_atual": "N/D",
            "fora_da_planilha": True,
            "sugestao_catalogo": {"tipo": "Híbrido", "segmento": "Misto"},
            "composicao": {
                "referencia": "2026-10-01",
                "percentuais": {"imoveis_spe": 0.1, "papel": 0.1,
                                "cotas_fii": 0.8},
            },
        }
        candidato.update(extras)
        return candidato

    def _perguntas(self):
        with self.engine.connect() as conexao:
            return conexao.execute(text(
                "SELECT ticker, status, message_id, resposta_tipo "
                "FROM perguntas_classificacao_fii ORDER BY id"
            )).mappings().all()

    def test_envia_uma_unica_vez_e_encerra_quando_resolvido(self):
        enviar = Mock(return_value=123)
        primeira = sincronizar_perguntas_classificacao(
            [self._candidato()], enviar=enviar,
            session_factory=self.session_factory)
        segunda = sincronizar_perguntas_classificacao(
            [self._candidato()], enviar=enviar,
            session_factory=self.session_factory)
        self.assertEqual(primeira["enviadas"], ["RZTR11"])
        self.assertEqual(segunda["ja_pendentes"], ["RZTR11"])
        enviar.assert_called_once()
        terceira = sincronizar_perguntas_classificacao(
            [], enviar=enviar, session_factory=self.session_factory)
        self.assertEqual(terceira["encerradas"], 1)
        self.assertEqual(self._perguntas()[0]["status"], "ENCERRADA")

    def test_falha_de_envio_tenta_na_proxima_rodada(self):
        enviar = Mock(side_effect=[None, 456])
        primeira = sincronizar_perguntas_classificacao(
            [self._candidato()], enviar=enviar,
            session_factory=self.session_factory)
        segunda = sincronizar_perguntas_classificacao(
            [self._candidato()], enviar=enviar,
            session_factory=self.session_factory)
        self.assertEqual(primeira["falhas_envio"], ["RZTR11"])
        self.assertEqual(segunda["enviadas"], ["RZTR11"])
        self.assertEqual(len(self._perguntas()), 1)
        self.assertEqual(self._perguntas()[0]["message_id"], 456)

    def test_mensagem_e_botoes_tem_contexto_e_quatro_opcoes(self):
        mensagem = montar_mensagem_pergunta(self._candidato())
        self.assertIn("RZTR11", mensagem)
        self.assertIn("Riza Terrax", mensagem)
        self.assertIn("Híbrido / Misto", mensagem)
        self.assertIn("cotas de FIIs 80%", mensagem)
        teclado = montar_teclado_pergunta(9)
        botoes = [b for linha in teclado["inline_keyboard"] for b in linha]
        self.assertEqual(
            [b["callback_data"] for b in botoes],
            ["classfii_9_papel", "classfii_9_tijolo",
             "classfii_9_hibrido", "classfii_9_fof"])

    def test_resposta_grava_bloqueio_evidencia_e_cria_linha_planilha(self):
        sincronizar_perguntas_classificacao(
            [self._candidato()], enviar=Mock(return_value=123),
            session_factory=self.session_factory)
        pergunta_id = self._perguntas()[0]["message_id"] and 1
        planilha = _PlanilhaFake([["Ticker", "Tipo", "Segmento"]])
        resultado = responder_pergunta_classificacao(
            pergunta_id, "hibrido", planilha=planilha,
            session_factory=self.session_factory)
        self.assertEqual(resultado["status"], "respondida")
        self.assertEqual(planilha.aba.linhas[1][:3],
                         ["RZTR11", "Híbrido", "Misto"])
        with self.engine.connect() as conexao:
            manual = conexao.execute(text(
                "SELECT classe, segmento, bloqueado, origem "
                "FROM sobreposicoes_manuais_ativos WHERE ativo_id = 7"
            )).mappings().one()
            evidencias = conexao.execute(text(
                "SELECT fonte FROM evidencias_taxonomia_ativos"
            )).scalars().all()
        self.assertEqual(
            (manual["classe"], manual["segmento"], manual["origem"]),
            ("Híbrido", "Misto", "TELEGRAM_ADMIN"))
        self.assertTrue(manual["bloqueado"])
        self.assertEqual(evidencias, ["DECISAO_MANUAL_TELEGRAM"])
        # Clique repetido não duplica evidência nem reescreve a decisão.
        repetido = responder_pergunta_classificacao(
            pergunta_id, "papel", planilha=planilha,
            session_factory=self.session_factory)
        self.assertEqual(repetido["status"], "ja_encerrada")
        with self.engine.connect() as conexao:
            total = conexao.execute(text(
                "SELECT COUNT(*) FROM evidencias_taxonomia_ativos"
            )).scalar()
        self.assertEqual(total, 1)

    def test_resposta_atualiza_bc_de_linha_existente(self):
        sincronizar_perguntas_classificacao(
            [self._candidato(ticker="NOVO11", ativo_id=8,
                             fora_da_planilha=False,
                             sugestao_catalogo=None,
                             segmento_fonte="Logística")],
            enviar=Mock(return_value=123),
            session_factory=self.session_factory)
        planilha = _PlanilhaFake([
            ["Ticker", "Tipo", "Segmento"],
            ["NOVO11", "N/D", "Logística"],
        ])
        resultado = responder_pergunta_classificacao(
            1, "tijolo", planilha=planilha,
            session_factory=self.session_factory)
        self.assertEqual(
            (resultado["tipo"], resultado["segmento"]),
            ("Tijolo", "Logística"))
        self.assertEqual(planilha.aba.linhas[1],
                         ["NOVO11", "Tijolo", "Logística"])

    def test_classificado_por_outra_via_encerra_sem_sobrescrever(self):
        sincronizar_perguntas_classificacao(
            [self._candidato()], enviar=Mock(return_value=123),
            session_factory=self.session_factory)
        with self.engine.begin() as conexao:
            conexao.execute(text("""
                INSERT INTO evidencias_taxonomia_ativos
                    (ativo_id, classe, segmento, fonte, confianca, aplicado)
                VALUES (7, 'Papel', 'CRI', 'DOCUMENTO_OFICIAL', 'ALTA', TRUE)
            """))
        planilha = _PlanilhaFake([["Ticker", "Tipo", "Segmento"]])
        resultado = responder_pergunta_classificacao(
            1, "tijolo", planilha=planilha,
            session_factory=self.session_factory)
        self.assertEqual(resultado["status"], "encerrada_outra_via")
        self.assertEqual(resultado["tipo"], "Papel")
        self.assertEqual(len(planilha.aba.linhas), 1)
        with self.engine.connect() as conexao:
            manuais = conexao.execute(text(
                "SELECT COUNT(*) FROM sobreposicoes_manuais_ativos"
            )).scalar()
        self.assertEqual(manuais, 0)
        self.assertEqual(self._perguntas()[0]["status"], "ENCERRADA")


class CallbackPerguntaTests(unittest.TestCase):
    def _call(self, autor_id=1):
        return SimpleNamespace(
            id="cb1", data="classfii_9_papel",
            from_user=SimpleNamespace(id=autor_id),
            message=SimpleNamespace(
                chat=SimpleNamespace(id=10), message_id=20))

    def test_callback_e_admin_e_nao_admin_e_ignorado(self):
        from bot.permissoes import operacao_de_callback

        self.assertEqual(operacao_de_callback("classfii_9_papel")[1], 2)
        bot = Mock()
        responder = Mock()
        resultado = processar_callback_pergunta(
            self._call(autor_id=2), bot,
            obter_papel=lambda _id: "user", papel_admin="admin",
            responder=responder)
        self.assertEqual(resultado["status"], "negado")
        responder.assert_not_called()
        bot.edit_message_text.assert_not_called()

    def test_admin_confirma_e_botoes_sao_removidos(self):
        bot = Mock()
        responder = Mock(return_value={
            "status": "respondida", "ticker": "NOVO11",
            "tipo": "Papel", "segmento": "CRI"})
        resultado = processar_callback_pergunta(
            self._call(), bot,
            obter_papel=lambda _id: "admin", papel_admin="admin",
            responder=responder)
        self.assertEqual(resultado["status"], "respondida")
        responder.assert_called_once_with(9, "papel")
        bot.edit_message_text.assert_called_once()
        self.assertIsNone(
            bot.edit_message_text.call_args.kwargs["reply_markup"])
        self.assertIn("NOVO11", bot.edit_message_text.call_args.args[0])

    def test_migration_0040_tem_trava_de_pendente_unica(self):
        sql = Path(
            "migrations/versions/0040_perguntas_classificacao_fii.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS perguntas_classificacao_fii",
                      sql)
        self.assertIn("WHERE status = 'PENDENTE'", sql)


if __name__ == "__main__":
    unittest.main()
