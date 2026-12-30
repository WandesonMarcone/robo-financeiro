"""Carry-forward de WALT/alavancagem no snapshot diario dos FIIs.

Cenario da auditoria de 08/12/2026 (item 43): WALT e alavancagem aparecem
no snapshot de um dia (04/12) e somem no seguinte — no snapshot mais
recente de cada FII (07/12), 0 dos 35 FIIs tinham WALT e 0 tinham
alavancagem. Causa: o diario de mercado cria uma linha nova por dia e
nao preenche esses campos (so a extracao gerencial os escreve, e so na
linha mais recente, quando a dupla checagem concorda). A correcao carrega
o ultimo valor conhecido do snapshot anterior quando o dia nasce sem
eles, em vez de gravar vazio.

Regras provadas aqui:
* valor anterior conhecido e reutilizado quando nao ha extracao nova no
  dia (inclusive quando a extracao diverge e nada grava — a divergencia
  continua sem criar dado novo);
* fundo de papel continua sem WALT numerico (a marcacao "N/A — fundo de
  papel" vive na planilha; no Neon o valor fica null) e carrega a
  alavancagem normalmente, porque ela existe em fundo de papel;
* sem snapshot anterior, continua vazio — nunca se inventa valor.
"""

import unittest
from datetime import date, datetime


def _banco_memoria(tickers):
    """Engine SQLite em memoria com ativos e snapshots_fiis.

    ``tickers``: lista de (id, ticker). Devolve (engine, fabrica).
    """
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from pipeline_dados.modelos_snapshots import BaseSnapshots

    engine = create_engine("sqlite:///:memory:")
    BaseSnapshots.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE ativos (id INTEGER PRIMARY KEY, "
                "ticker VARCHAR(10), cnpj VARCHAR(20))"
            )
        )
        for ativo_id, ticker in tickers:
            conn.execute(
                text(
                    "INSERT INTO ativos (id, ticker, cnpj) "
                    "VALUES (:id, :ticker, '00000000000000')"
                ),
                {"id": ativo_id, "ticker": ticker},
            )
    return engine, sessionmaker(bind=engine)


def _semear_snapshot(engine, ativo_id, data_ref, walt, alavancagem):
    from sqlalchemy import text

    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO snapshots_fiis "
                "(ativo_id, data_referencia, data_coleta, walt, alavancagem) "
                "VALUES (:ativo_id, :data_ref, :data_coleta, :walt, :alavancagem)"
            ),
            {
                "ativo_id": ativo_id,
                "data_ref": data_ref.isoformat(),
                "data_coleta": datetime(2026, 12, 4, 10, 0, 0).isoformat(),
                "walt": walt,
                "alavancagem": alavancagem,
            },
        )


def _linhas_snapshot(engine):
    from sqlalchemy import text

    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT a.ticker, s.data_referencia, s.walt, s.alavancagem "
                "FROM snapshots_fiis s JOIN ativos a ON a.id = s.ativo_id "
                "ORDER BY a.ticker, s.data_referencia"
            )
        ).fetchall()


def _payload_fii(ticker, preco=10.5, tipo_fii=None):
    payload = {
        "ticker": ticker,
        "data_coleta": datetime(2026, 12, 7, 10, 0, 0),
        "preco": preco,
    }
    if tipo_fii is not None:
        payload["tipo_fii"] = tipo_fii
    return payload


class TestCarryforwardFii(unittest.TestCase):
    def test_novo_dia_carrega_walt_e_alavancagem(self):
        """Cenario da auditoria: valor de 04/12 sobrevive no snapshot de 07/12."""
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "GGRC11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "4,47 anos", "19,19%")
        resumo = persistir_snapshots(
            [], [_payload_fii("GGRC11", tipo_fii="Tijolo")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        self.assertEqual(resumo["fiis_gravados"], 1)
        linhas = _linhas_snapshot(engine)
        self.assertEqual(len(linhas), 2)
        self.assertEqual(linhas[1][1], "2026-12-07")
        self.assertEqual(linhas[1][2], "4,47 anos")
        self.assertEqual(linhas[1][3], "19,19%")
        # A linha antiga fica intacta.
        self.assertEqual(linhas[0][2], "4,47 anos")
        self.assertEqual(linhas[0][3], "19,19%")

    def test_carrega_o_mais_recente_e_nao_o_mais_antigo(self):
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "GGRC11")])
        _semear_snapshot(engine, 1, date(2026, 12, 3), "4,0 anos", "10%")
        _semear_snapshot(engine, 1, date(2026, 12, 4), "4,47 anos", "19,19%")
        persistir_snapshots(
            [], [_payload_fii("GGRC11", tipo_fii="Tijolo")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertEqual(linhas[2][2], "4,47 anos")
        self.assertEqual(linhas[2][3], "19,19%")

    def test_papel_carrega_alavancagem_mas_nao_walt(self):
        """Fundo de papel: WALT nunca existiu (null) e continua null."""
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "MXRF11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), None, "15,2%")
        persistir_snapshots(
            [], [_payload_fii("MXRF11", tipo_fii="Papel")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertIsNone(linhas[1][2])  # WALT de papel continua null
        self.assertEqual(linhas[1][3], "15,2%")

    def test_papel_com_walt_numerico_antigo_nao_carrega(self):
        """Defesa contra valor numerico anterior a trava de fundo de papel."""
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "KNCR11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "2,0 anos", "10%")
        persistir_snapshots(
            [], [_payload_fii("KNCR11", tipo_fii="Papel")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertIsNone(linhas[1][2])  # WALT numerico nao atravessa a trava
        self.assertEqual(linhas[1][3], "10%")  # alavancagem carrega

    def test_papel_cri_tambem_bloqueia_walt(self):
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "KNSC11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "3,5 anos", "8%")
        persistir_snapshots(
            [], [_payload_fii("KNSC11", tipo_fii="Papel/CRI")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertIsNone(linhas[1][2])
        self.assertEqual(linhas[1][3], "8%")

    def test_sem_snapshot_anterior_nada_inventado(self):
        """FII que nunca teve WALT/alavancagem continua com os campos vazios."""
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "SNEL11")])
        persistir_snapshots(
            [], [_payload_fii("SNEL11", tipo_fii="Tijolo")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertEqual(len(linhas), 1)
        self.assertIsNone(linhas[0][2])
        self.assertIsNone(linhas[0][3])

    def test_anterior_vazio_continua_vazio(self):
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "HSRE11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), None, None)
        persistir_snapshots(
            [], [_payload_fii("HSRE11", tipo_fii="Tijolo")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertIsNone(linhas[1][2])
        self.assertIsNone(linhas[1][3])

    def test_reexecucao_do_dia_nao_apaga_valor_carregado(self):
        """Segunda importacao do mesmo dia nao limpa o que foi carregado."""
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "GGRC11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "4,47 anos", "19,19%")
        payload = _payload_fii("GGRC11", tipo_fii="Tijolo")
        persistir_snapshots([], [payload], date(2026, 12, 7), session_factory=fabrica)
        persistir_snapshots([], [dict(payload, preco=10.6)], date(2026, 12, 7), session_factory=fabrica)
        linhas = _linhas_snapshot(engine)
        self.assertEqual(len(linhas), 2)  # sem linha duplicada
        self.assertEqual(linhas[1][2], "4,47 anos")
        self.assertEqual(linhas[1][3], "19,19%")

    def test_sem_tipo_carrega_como_antes(self):
        """Sem tipo (ex.: recomposicao historica), carrega verbatim.

        Fail-open documentado: valores anteriores so existem porque a
        extracao (com a trava de papel) os registrou; sem tipo nao ha
        como identificar papel aqui.
        """
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "GGRC11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "4,47 anos", "19,19%")
        persistir_snapshots(
            [], [_payload_fii("GGRC11")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertEqual(linhas[1][2], "4,47 anos")
        self.assertEqual(linhas[1][3], "19,19%")

    def test_cadeia_quebrada_recupera_ultimo_valor_conhecido(self):
        """Regressao (lote 12/12): a cadeia quebrou em 07/12 (linha vazia).

        Em producao, 04/12 tinha WALT/alavancagem, 07/12 nasceu vazio
        (codigo antigo) e 08-10/12 continuaram vazios: o carry-forward
        olhava so o snapshot imediatamente anterior, que ja estava vazio.
        O correto e buscar o ULTIMO valor conhecido de cada campo, mesmo
        que haja linhas vazias no meio do caminho.
        """
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "GGRC11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "4,47 anos", "19,19%")
        _semear_snapshot(engine, 1, date(2026, 12, 7), None, None)
        persistir_snapshots(
            [], [_payload_fii("GGRC11", tipo_fii="Tijolo")],
            date(2026, 12, 8), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertEqual(linhas[2][2], "4,47 anos")
        self.assertEqual(linhas[2][3], "19,19%")

    def test_cada_campo_carrega_da_propria_ultima_linha(self):
        """WALT e alavancagem podem ter vindo de dias diferentes.

        O ultimo valor conhecido e por campo: o WALT vem da linha mais
        recente que tem WALT e a alavancagem, da mais recente que tem
        alavancagem — mesmo que nao seja a mesma linha.
        """
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "GGRC11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "4,0 anos", None)
        _semear_snapshot(engine, 1, date(2026, 12, 5), None, "10%")
        persistir_snapshots(
            [], [_payload_fii("GGRC11", tipo_fii="Tijolo")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertEqual(linhas[2][2], "4,0 anos")
        self.assertEqual(linhas[2][3], "10%")

    def test_papel_com_cadeia_quebrada_carrega_so_alavancagem(self):
        """Fundo de papel com cadeia quebrada: WALT continua null."""
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "KNCR11")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "2,0 anos", "10%")
        _semear_snapshot(engine, 1, date(2026, 12, 7), None, None)
        persistir_snapshots(
            [], [_payload_fii("KNCR11", tipo_fii="Papel")],
            date(2026, 12, 8), session_factory=fabrica,
        )
        linhas = _linhas_snapshot(engine)
        self.assertIsNone(linhas[2][2])  # WALT de papel continua null
        self.assertEqual(linhas[2][3], "10%")

    def test_acoes_nao_sao_afetadas(self):
        """O carry-forward so existe para FIIs; acoes seguem iguais."""
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        engine, fabrica = _banco_memoria([(1, "GGRC11"), (2, "BBAS3")])
        _semear_snapshot(engine, 1, date(2026, 12, 4), "4,47 anos", "19,19%")
        resumo = persistir_snapshots(
            [{
                "ticker": "BBAS3",
                "data_coleta": datetime(2026, 12, 7, 10, 0, 0),
                "preco": 25.0,
            }],
            [_payload_fii("GGRC11", tipo_fii="Tijolo")],
            date(2026, 12, 7), session_factory=fabrica,
        )
        self.assertEqual(resumo["acoes_gravadas"], 1)
        self.assertEqual(resumo["fiis_gravados"], 1)


class TestPayloadFiiTipo(unittest.TestCase):
    def test_troca_codigo_fii_respeita_pregao_em_vez_do_dia_civil(self):
        from modules.eod_snapshots import montar_payloads_fiis
        linhas = [["Ticker", "Tipo", "", "Preco"],
                  ["HSRE11", "Híbrido", "", "10,50"],
                  ["BTRU11", "Tijolo", "", "11,50"]]
        agora = datetime(2026, 7, 27, 8, 0)
        historico = montar_payloads_fiis(linhas, agora, date(2026, 7, 24))
        vigente = montar_payloads_fiis(linhas, agora, date(2026, 7, 27))
        self.assertEqual([p["ticker"] for p in historico], ["HSRE11"])
        self.assertEqual([p["ticker"] for p in vigente], ["BTRU11"])
        self.assertEqual(historico[0]["preco"], 10.50)
        self.assertEqual(vigente[0]["preco"], 11.50)

    def test_montar_payloads_fiis_inclui_tipo(self):
        from modules.eod_snapshots import montar_payloads_fiis

        linhas = [
            ["Ticker", "Tipo", "", "Preco"],
            ["GGRC11", "Tijolo", "", "10,50"],
            ["MXRF11", "Papel", "", "9,80"],
            ["SNEL11", "", "", "7,30"],
        ]
        payloads = montar_payloads_fiis(linhas)
        self.assertEqual(len(payloads), 3)
        self.assertEqual(payloads[0]["tipo_fii"], "Tijolo")
        self.assertEqual(payloads[1]["tipo_fii"], "Papel")
        self.assertNotIn("tipo_fii", payloads[2])


if __name__ == "__main__":
    unittest.main()
