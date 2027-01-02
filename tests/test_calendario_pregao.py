"""Calendário B3: feriado não é pregão em nenhum caminho.

Regressão do Natal de 2026 (auditoria 27/12): snapshot datado de
24-25/12 com preço repetido, alerta de Oportunidades em feriado e
Radar falhando seis vezes por "sem pregão novo". Feriados dos ofícios
circulares oficiais 003/2026-VNC e 057/2026-VNC.
"""
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from modules.calendario_pregao import (
    ANOS_COBERTOS,
    eh_dia_pregao,
    motivo_sem_pregao,
    ultimo_pregao_antes,
    ultimo_pregao_ate,
)
from modules.eod_snapshots import data_referencia_eod, eod_apos_fechamento
from scripts.mercado_amplo_eod import (
    _ultimo_dia_util,
    decidir_ranking_automatico,
    referencia_importar,
)
from scripts.persistir_fechamento_eod import codigo_saida, executar

SP = ZoneInfo("America/Sao_Paulo")


class CalendarioTest(unittest.TestCase):
    def test_natal_e_ano_novo_sem_pregao(self):
        for dia in (date(2026, 12, 24), date(2026, 12, 25),
                    date(2026, 12, 31), date(2027, 1, 1)):
            self.assertFalse(eh_dia_pregao(dia), dia)
            self.assertIn("feriado B3", motivo_sem_pregao(dia))
        self.assertTrue(eh_dia_pregao(date(2026, 12, 23)))
        self.assertTrue(eh_dia_pregao(date(2026, 12, 28)))
        self.assertTrue(eh_dia_pregao(date(2026, 12, 30)))

    def test_fim_de_semana_e_cinzas(self):
        self.assertFalse(eh_dia_pregao(date(2026, 12, 26)))  # sábado
        self.assertFalse(eh_dia_pregao(date(2026, 12, 27)))  # domingo
        # Quarta-feira de Cinzas tem pregão (abertura às 13h).
        self.assertTrue(eh_dia_pregao(date(2026, 2, 18)))
        self.assertTrue(eh_dia_pregao(date(2027, 2, 10)))
        # Feriado municipal de SP tem pregão normal.
        self.assertTrue(eh_dia_pregao(date(2027, 7, 9)))

    def test_ultimo_pregao_atravessa_feriado_e_virada_de_ano(self):
        self.assertEqual(ultimo_pregao_antes(date(2026, 12, 28)),
                         date(2026, 12, 23))
        self.assertEqual(ultimo_pregao_antes(date(2027, 1, 4)),
                         date(2026, 12, 30))
        self.assertEqual(ultimo_pregao_ate(date(2027, 1, 1)),
                         date(2026, 12, 30))
        self.assertEqual(ultimo_pregao_ate(date(2026, 12, 23)),
                         date(2026, 12, 23))

    def test_cobertura_ano_corrente_e_seguinte(self):
        # Trava da atualização anual: o ano corrente sempre precisa
        # estar na lista. O ano seguinte só é exigido a partir de
        # novembro, quando a B3 publica o ofício novo — exigir em
        # janeiro (01/01/2027 pediu 2028) avermelha o CI o ano todo
        # por um calendário que ainda não existe.
        agora = datetime.now(SP)
        self.assertIn(agora.year, ANOS_COBERTOS)
        if agora.month >= 11:
            self.assertIn(agora.year + 1, ANOS_COBERTOS)


class EodSnapshotsTest(unittest.TestCase):
    def test_referencia_recua_feriado(self):
        natal_noite = datetime(2026, 12, 25, 20, 0, tzinfo=SP)
        self.assertEqual(data_referencia_eod(natal_noite),
                         date(2026, 12, 23))
        segunda_manha = datetime(2026, 12, 28, 9, 0, tzinfo=SP)
        self.assertEqual(data_referencia_eod(segunda_manha),
                         date(2026, 12, 23))
        pregao_noite = datetime(2026, 12, 23, 20, 0, tzinfo=SP)
        self.assertEqual(data_referencia_eod(pregao_noite),
                         date(2026, 12, 23))

    def test_sem_janela_eod_em_feriado(self):
        self.assertFalse(eod_apos_fechamento(
            datetime(2026, 12, 25, 20, 0, tzinfo=SP)))
        self.assertFalse(eod_apos_fechamento(
            datetime(2027, 1, 1, 20, 0, tzinfo=SP)))
        self.assertTrue(eod_apos_fechamento(
            datetime(2026, 12, 23, 20, 0, tzinfo=SP)))
        self.assertFalse(eod_apos_fechamento(
            datetime(2026, 12, 23, 10, 0, tzinfo=SP)))


def _vela(indice, dia):
    return {"indice": indice, "data_pregao": dia, "fechamento": 100.0}


class FechamentoEodTest(unittest.TestCase):
    def test_vela_de_feriado_nao_data_snapshot(self):
        # Yahoo repete a vela em 24/12: a referência é o pregão de
        # 23/12, nunca o feriado.
        natal = datetime(2026, 12, 24, 20, 0, tzinfo=SP)
        resultado = executar(
            natal,
            buscar_indices=lambda: [
                _vela("Ibovespa", date(2026, 12, 23)),
                _vela("IFIX", date(2026, 12, 23)),
                _vela("Ibovespa", date(2026, 12, 24)),
                _vela("IFIX", date(2026, 12, 24)),
            ],
            abrir_planilha=lambda: "planilha",
            validar_planilha=lambda *_: None,
            salvar_snapshots=lambda planilha, data: {
                "acoes_gravadas": 117, "fiis_gravados": 35},
            salvar_indices=lambda *_: None,
            auditar_cobertura=lambda *_: {"completa": True},
        )
        self.assertEqual(resultado["data_referencia"], "2026-12-23")

    def test_saida_limpa_em_feriado_e_falha_em_pregao(self):
        sem = {"status": "sem_pregao_confirmado"}
        self.assertEqual(codigo_saida(
            sem, datetime(2026, 12, 25, 20, 0, tzinfo=SP)), 0)
        self.assertEqual(codigo_saida(
            sem, datetime(2027, 1, 1, 20, 0, tzinfo=SP)), 0)
        self.assertEqual(codigo_saida(
            sem, datetime(2026, 12, 23, 20, 0, tzinfo=SP)), 1)
        self.assertEqual(codigo_saida(
            {"status": "sem_pregao_novo"},
            datetime(2026, 12, 25, 20, 0, tzinfo=SP)), 0)


def _engine_radar(carga, entregue=False):
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE mercado_cargas_eod (data_referencia DATE)")
        conn.exec_driver_sql(
            "CREATE TABLE alertas_movimento_mercado ("
            "chave TEXT, periodo TEXT, data_referencia DATE)")
        conn.exec_driver_sql(
            "CREATE TABLE entregas_alertas_movimento (chave TEXT)")
        if carga:
            conn.exec_driver_sql(
                "INSERT INTO mercado_cargas_eod VALUES (?)", (carga,))
        if entregue:
            conn.exec_driver_sql(
                "INSERT INTO alertas_movimento_mercado VALUES "
                "('k1', 'diario', ?)", (carga,))
            conn.exec_driver_sql(
                "INSERT INTO entregas_alertas_movimento VALUES ('k1')")
    return engine


class RadarTest(unittest.TestCase):
    def test_referencia_importar_recua_feriado_sem_yahoo(self):
        self.assertEqual(_ultimo_dia_util(date(2026, 12, 28)),
                         date(2026, 12, 23))
        # Yahoo fora do ar na segunda pós-Natal: fallback pelo calendário.
        referencia = referencia_importar(
            date(2026, 12, 28), buscar_indices=lambda: [])
        self.assertEqual(referencia, date(2026, 12, 23))

    def test_vela_recente_de_feriado_recua_para_pregao_real(self):
        velas = [_vela("IFIX", date(2026, 12, 24)),
                 _vela("Ibovespa", date(2026, 12, 24))]
        referencia = referencia_importar(
            date(2026, 12, 25), buscar_indices=lambda: velas,
            agora=datetime(2026, 12, 25, 2, 0, tzinfo=SP))
        self.assertEqual(referencia, date(2026, 12, 23))

    def test_diario_feriado_com_ranking_entregue_sai_limpo(self):
        engine = _engine_radar("2026-12-23", entregue=True)
        with Session(engine) as sessao:
            referencia, sem_pregao = decidir_ranking_automatico(
                sessao, "diario", date(2026, 12, 25))
        self.assertIsNone(referencia)
        self.assertEqual(sem_pregao["status"], "sem_pregao_novo")
        self.assertEqual(sem_pregao["data"], "2026-12-23")

    def test_diario_feriado_sem_entrega_ainda_roda(self):
        # Pregão de 23/12 importado mas ranking não entregue: a rodada
        # de 24/12 gera o ranking em vez de recusar por frescor civil.
        engine = _engine_radar("2026-12-23", entregue=False)
        with Session(engine) as sessao:
            referencia, sem_pregao = decidir_ranking_automatico(
                sessao, "diario", date(2026, 12, 24))
        self.assertIsNone(sem_pregao)
        self.assertEqual(str(referencia), "2026-12-23")

    def test_carga_atrasada_alem_do_feriado_e_falha(self):
        # Última carga 22/12 com pregão de 23/12 existindo: importação
        # faltando é falha de verdade, não feriado.
        engine = _engine_radar("2026-12-22", entregue=True)
        with Session(engine) as sessao:
            with self.assertRaisesRegex(RuntimeError, "importação faltando"):
                decidir_ranking_automatico(
                    sessao, "diario", date(2026, 12, 28))

    def test_semanal_pos_natal_usa_ultimo_pregao(self):
        engine = _engine_radar("2026-12-23", entregue=False)
        with Session(engine) as sessao:
            referencia, sem_pregao = decidir_ranking_automatico(
                sessao, "semanal", date(2026, 12, 26))
        self.assertIsNone(sem_pregao)
        self.assertEqual(str(referencia), "2026-12-23")

    def test_virada_de_ano(self):
        engine = _engine_radar("2026-12-30", entregue=True)
        with Session(engine) as sessao:
            referencia, sem_pregao = decidir_ranking_automatico(
                sessao, "diario", date(2027, 1, 1))
        self.assertIsNone(referencia)
        self.assertEqual(sem_pregao["data"], "2026-12-30")


if __name__ == "__main__":
    unittest.main()
