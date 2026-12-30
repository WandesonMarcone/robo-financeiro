"""Regressões de cotação datada, Replay TRXF11 e outbox, sem rede ou Neon."""
import io
import json
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.radar_intradiario import (
    CAUTELA_EVENTO, CotacaoIntradiaria, CotacaoInvalida, FechamentoAnterior, FUSO,
    avaliar_movimento, buscar_cotacao_brapi, buscar_cotacao_yahoo, carregar_pendentes,
    executar_radar_intradiario, finalizar_entrega, registrar_movimento,
    reivindicar_entrega, resumo_pendencias_intradiarias, validar_watchlist,
)

DIA = date(2026, 12, 30)
AGORA = datetime(2026, 12, 30, 12, 25, tzinfo=FUSO)
COTADO = AGORA.replace(hour=12, minute=8, second=15)
ANTERIOR = date(2026, 12, 29)
REF = FechamentoAnterior(ANTERIOR, Decimal("47.18"), "BRAPI_LIST")
REPLAY = CotacaoIntradiaria("TRXF11", Decimal("43.81"), COTADO, Decimal("47.18"),
                          "BRL", "YAHOO_FINANCE_ATRASO_POSSIVEL", Decimal("-7.14"))
MIGRATION = Path(__file__).resolve().parents[1] / "migrations/versions/0044_radar_intradiario_movimentos.sql"


class AvaliacaoTest(unittest.TestCase):
    def avaliar(self, cotacao=REPLAY, ref=REF, agora=AGORA, **kwargs):
        return avaliar_movimento("FII", "TRXF11", cotacao, ref, agora=agora, **kwargs)

    def test_replay_usuario_movimento_e_proveniencia(self):
        evento, status = self.avaliar()
        self.assertEqual(status, "MOVIMENTO_VALIDADO")
        self.assertEqual(evento.variacao_percentual.quantize(Decimal("0.01")), Decimal("-7.14"))
        self.assertEqual(evento.preco, Decimal("43.81"))
        self.assertEqual(evento.fechamento_anterior, Decimal("47.18"))
        self.assertEqual(evento.direcao, "queda")
        self.assertEqual(evento.status_evento_corporativo, CAUTELA_EVENTO)
        self.assertEqual(evento.cotado_em, COTADO)
        self.assertEqual(evento.atraso_minutos, 16.75)
        self.assertEqual(evento.chave, "TRXF11:FII:intradiario:2026-12-30:queda:7.00")

    def test_limite_inclusivo_sem_arredondar_antes_de_classificar(self):
        exato = replace(REPLAY, preco=REF.preco * Decimal("0.93"), variacao_fonte=None)
        self.assertIsNotNone(self.avaliar(exato)[0])
        quase = replace(exato, preco=exato.preco + Decimal("0.000001"))
        self.assertEqual(self.avaliar(quase)[1], "ABAIXO_LIMITE")
        self.assertEqual(self.avaliar(limite=8)[1], "ABAIXO_LIMITE")
        alta = replace(REPLAY, preco=Decimal("51.00"), variacao_fonte=None)
        self.assertEqual(self.avaliar(alta)[0].direcao, "alta")

    def test_rejeita_horario_invalido_ou_futuro(self):
        for instante, esperado in [
            (None, "SEM_HORARIO_FONTE"),
            (COTADO.replace(tzinfo=None), "SEM_HORARIO_FONTE"),
            (AGORA + timedelta(seconds=1), "COTACAO_FUTURA"),
            (COTADO - timedelta(days=1), "COTACAO_FORA_SESSAO"),
            (COTADO.replace(hour=9), "COTACAO_FORA_SESSAO"),
            (AGORA - timedelta(minutes=46), "COTACAO_DESATUALIZADA"),
        ]:
            with self.subTest(instante=instante):
                self.assertEqual(self.avaliar(replace(REPLAY, cotado_em=instante))[1], esperado)

    def test_feriados_fim_de_semana_cinzas_e_ano_sem_cobertura(self):
        for dia in [date(2026,12,31), date(2027,1,2), date(2027,2,10), date(2030,1,2)]:
            with self.subTest(dia=dia):
                instante = datetime.combine(dia, AGORA.timetz())
                self.assertEqual(self.avaliar(agora=instante)[1], "FORA_JANELA")
        self.assertEqual(self.avaliar(agora=AGORA.replace(hour=17))[1], "FORA_JANELA")

    def test_simbolo_moeda_fonte_unidade_e_ajuste(self):
        for campos, esperado in [
            ({"ticker":"MXRF11"}, "SIMBOLO_OU_MOEDA_DIVERGENTE"),
            ({"moeda":"USD"}, "SIMBOLO_OU_MOEDA_DIVERGENTE"),
            ({"fonte":"BRAPI_LIST"}, "FONTE_NAO_HABILITADA"),
            ({"preco":Decimal("NaN")}, "PRECO_INVALIDO"),
            ({"fechamento_anterior":Decimal("23.59")}, "FECHAMENTO_FONTE_DIVERGENTE_POSSIVEL_AJUSTE"),
            ({"variacao_fonte":Decimal("-1.00")}, "VARIACAO_FONTE_DIVERGENTE_POSSIVEL_AJUSTE"),
        ]:
            with self.subTest(campos=campos):
                self.assertEqual(self.avaliar(replace(REPLAY, **campos))[1], esperado)
        e, motivo = avaliar_movimento("ACAO", "RAIZ55", REPLAY, REF, agora=AGORA)
        self.assertIsNone(e)
        self.assertEqual(motivo, "UNIDADE_ESPECIAL_NAO_HABILITADA")

    def test_base_exata_do_ultimo_pregao(self):
        for ref in (None, replace(REF, data=date(2026,12,28)), replace(REF, fonte="Google Sheets")):
            self.assertEqual(self.avaliar(ref=ref)[1], "SEM_FECHAMENTO_CANONICO_D1")

    def test_configuracao_invalida(self):
        for watch in ([], [("FII","TRXF11")]*2, [("FII",f"TEST{i}") for i in range(6)],
                      [("FII","TRXF11/")] ):
            with self.assertRaises(ValueError):
                validar_watchlist(watch)
        for kwargs in ({"limite":float("nan")}, {"limite":"7.001"}, {"max_idade_minutos":99}):
            with self.assertRaises(ValueError):
                self.avaliar(**kwargs)


class ProvedorTest(unittest.TestCase):
    def dados(self, **kwargs):
        return dict(symbol="TRXF11.SA", currency="BRL", regularMarketPrice=43.81,
                    regularMarketPreviousClose=47.18,
                    regularMarketTime=int(COTADO.timestamp()), regularMarketChangePercent=-7.14,
                    **kwargs)

    def test_yahoo_horario_preco_e_simbolo_exatos(self):
        factory = Mock()
        factory.return_value.info = self.dados()
        quote = buscar_cotacao_yahoo("TRXF11", ticker_factory=factory)
        self.assertEqual(quote.ticker, "TRXF11")
        self.assertEqual(quote.cotado_em, COTADO)
        factory.assert_called_once_with("TRXF11.SA")
        for campo, valor in [("regularMarketTime", None), ("symbol", "PETR4.SA"),
                            ("currency","USD"), ("regularMarketPreviousClose", None)]:
            dados = self.dados()
            dados[campo] = valor
            factory.return_value.info = dados
            with self.assertRaises(CotacaoInvalida):
                buscar_cotacao_yahoo("TRXF11", ticker_factory=factory)

    def test_brapi_reserva_antes_da_unica_chamada_sem_retry(self):
        abrir = Mock()
        reservar = Mock(side_effect=RuntimeError("teto"))
        with self.assertRaises(RuntimeError):
            buscar_cotacao_brapi("TRXF11", token="teste", reservar=reservar, abrir=abrir)
        abrir.assert_not_called()
        ordem = []
        dados = self.dados()
        dados["symbol"] = "TRXF11"
        def reserva():
            ordem.append("reservou")
        def abertura(*args, **kwargs):
            ordem.append("abriu")
            return io.StringIO(json.dumps({"results":[dados]}))
        quote = buscar_cotacao_brapi("TRXF11", token="teste", reservar=reserva, abrir=abertura)
        self.assertEqual(ordem, ["reservou", "abriu"])
        self.assertEqual(quote.fonte, "BRAPI_ATRASO_MINIMO_15MIN")
        reservar = Mock()
        abrir = Mock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            buscar_cotacao_brapi("TRXF11", token="teste", reservar=reservar, abrir=abrir)
        self.assertEqual(reservar.call_count, 1)
        self.assertEqual(abrir.call_count, 1)


class FluxoTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        self.factory = sessionmaker(bind=self.engine)
        with self.engine.begin() as conn:
            for ddl in [
                "CREATE TABLE mercado_cotacoes_eod (ticker TEXT, classe TEXT, data_referencia DATE, fechamento NUMERIC, fonte TEXT)",
                "CREATE TABLE mercado_cargas_eod (data_referencia DATE, fonte TEXT, cotacoes INTEGER)",
                "CREATE TABLE eventos_corporativos_ativos (ticker TEXT, classe TEXT, data_referencia DATE)",
                "CREATE TABLE proventos_ativos (ticker TEXT, classe TEXT, data_ex DATE)",
                "CREATE TABLE conciliacoes_proventos_oficiais (ticker TEXT, classe TEXT, data_com DATE)",
            ]:
                conn.execute(text(ddl))
            conn.execute(text("INSERT INTO mercado_cotacoes_eod VALUES ('TRXF11','FII','2026-12-29',47.18,'BRAPI_LIST'),"
                              "('TRXF11','FII','2026-12-30',10,'BRAPI_LIST'),"
                              "('TRXF11','ACAO','2026-12-29',1,'BRAPI_LIST')"))
            conn.execute(text("INSERT INTO mercado_cargas_eod VALUES ('2026-12-29','BRAPI_LIST',2)"))
            sql = "\n".join(linha for linha in MIGRATION.read_text(encoding="utf-8").splitlines()
                            if not linha.strip().startswith("--"))
            for comando in sql.split(";"):
                if comando.strip():
                    conn.exec_driver_sql(comando)

    def tearDown(self):
        self.engine.dispose()

    def executar(self, **kwargs):
        return executar_radar_intradiario(session_factory=self.factory, agora=AGORA,
            obter_cotacao=lambda ticker: REPLAY, **kwargs)

    def _linhas(self):
        with self.engine.connect() as conn:
            return conn.execute(text("SELECT chave,status_entrega,tentativas,contexto_json FROM radar_intradiario_movimentos")).all()

    def test_sombra_sem_escrita_e_dedup_primeiro_cruzamento(self):
        sombra = self.executar()
        self.assertEqual(len(sombra.movimentos), 1)
        self.assertEqual(self._linhas(), [])
        self.assertEqual(len(self.executar(persistir=True).movimentos), 1)
        self.assertEqual(self.executar(persistir=True).diagnosticos[0]["status"], "DUPLICADO")
        self.assertEqual(len(self._linhas()), 1)
        chave = self._linhas()[0][0]
        self.assertTrue(reivindicar_entrega(chave, self.factory, contexto={"prova":"documento"}))
        self.assertFalse(reivindicar_entrega(chave, self.factory))
        self.assertTrue(finalizar_entrega(chave, "INCERTO", self.factory))
        self.assertFalse(reivindicar_entrega(chave, self.factory))
        self.assertFalse(finalizar_entrega(chave, "ENVIADO", self.factory))
        self.assertEqual(tuple(self._linhas()[0][1:3]), ("INCERTO",1))
        self.assertEqual(json.loads(self._linhas()[0][3]), {"prova":"documento"})

    def test_recupera_pendente_original_sem_repetir_claim_ou_pregao_anterior(self):
        evento = self.executar(persistir=True).movimentos[0]
        # Simula queda depois do registro e antes da entrega.
        self.assertEqual(self.executar(persistir=True).movimentos, [])
        pendentes = carregar_pendentes(agora=AGORA, session_factory=self.factory)
        self.assertEqual(len(pendentes), 1)
        self.assertEqual(pendentes[0].chave, evento.chave)
        self.assertEqual(pendentes[0].preco, evento.preco)
        self.assertEqual(pendentes[0].cotado_em, evento.cotado_em)
        self.assertEqual(carregar_pendentes(agora=AGORA, session_factory=self.factory, limite=8), [])
        self.assertEqual(carregar_pendentes(agora=AGORA, session_factory=self.factory,
                         watchlist=["FII:MXRF11"]), [])
        passado = replace(evento, chave="anterior", data_sessao=ANTERIOR,
                         data_anterior=ANTERIOR-timedelta(days=1),
                         observado_em=evento.observado_em-timedelta(days=1),
                         cotado_em=evento.cotado_em-timedelta(days=1))
        self.assertTrue(registrar_movimento(passado, self.factory))
        self.assertEqual(len(carregar_pendentes(agora=AGORA, session_factory=self.factory)), 1)
        self.assertTrue(reivindicar_entrega(evento.chave, self.factory))
        self.assertEqual(carregar_pendentes(agora=AGORA, session_factory=self.factory), [])
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE radar_intradiario_movimentos SET atualizado_em=:hora WHERE chave=:chave"),
                         {"hora":(AGORA-timedelta(minutes=11)).isoformat(), "chave":evento.chave})
        resumo = resumo_pendencias_intradiarias(agora=AGORA, session_factory=self.factory)
        self.assertEqual(resumo["PENDENTE_ANTERIOR"], 1)
        self.assertEqual(resumo["EM_ENVIO_ATRASADO"], 1)
        self.assertTrue(finalizar_entrega(evento.chave,"INCERTO",self.factory))
        self.assertEqual(carregar_pendentes(agora=AGORA, session_factory=self.factory), [])
        self.assertEqual(resumo_pendencias_intradiarias(agora=AGORA, session_factory=self.factory)["INCERTO"],1)

    def test_data_ex_e_evento_bloqueiam_sem_chamar_provedor(self):
        for tabela, coluna, data, esperado in [
            ("eventos_corporativos_ativos","data_referencia",DIA,"EVENTO_CORPORATIVO_REGISTRADO"),
            ("proventos_ativos","data_ex",DIA,"DATA_EX_REGISTRADA"),
            ("conciliacoes_proventos_oficiais","data_com",ANTERIOR,"DATA_COM_ANTERIOR_POSSIVEL_EX"),
        ]:
            with self.subTest(tabela=tabela):
                with self.engine.begin() as conn:
                    conn.execute(text(f"INSERT INTO {tabela}(ticker,classe,{coluna}) VALUES ('TRXF11','FII',:dia)"), {"dia":data})
                provedor = Mock()
                resultado = executar_radar_intradiario(agora=AGORA, session_factory=self.factory,
                    obter_cotacao=provedor)
                provedor.assert_not_called()
                self.assertEqual(resultado.diagnosticos[0]["status"], esperado)
                self.assertEqual(resultado.movimentos, [])
                with self.engine.begin() as conn:
                    conn.execute(text(f"DELETE FROM {tabela}"))

    def test_sem_carga_validada_nunca_usa_preco_de_hoje(self):
        with self.engine.begin() as conn:
            conn.execute(text("DELETE FROM mercado_cargas_eod"))
        resultado = self.executar()
        self.assertEqual(resultado.diagnosticos[0]["status"], "SEM_FECHAMENTO_CANONICO_D1")
        self.assertEqual(resultado.movimentos, [])

    def test_feriado_nao_consulta_fonte_nem_abre_banco(self):
        factory, provedor = Mock(), Mock()
        resultado = executar_radar_intradiario(agora=AGORA + timedelta(days=1),
            session_factory=factory, obter_cotacao=provedor)
        self.assertTrue(resultado.fora_janela)
        factory.assert_not_called()
        provedor.assert_not_called()
