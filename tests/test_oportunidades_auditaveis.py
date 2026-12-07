import json
import unittest
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from services.oportunidades_auditaveis import (
    _para_json_seguro,
    motivos_acao,
    registrar,
)


def _engine_sqlite():
    """SQLite com NOW() registrado: o registrar usa NOW() no
    ON CONFLICT (função do Postgres)."""
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _registrar_now(dbapi_conn, _rec):
        dbapi_conn.create_function(
            "NOW", 0, lambda: datetime.now().isoformat(sep=" ")
        )

    return engine


def test_motivos_expoem_valor_e_limites():
    _, motivos=motivos_acao(8,1.2,.08,.15,6_000_000,{"liquidez_min":5_000_000})
    assert all("criterio" in x and "resultado" in x for x in motivos)
    assert next(x for x in motivos if x["criterio"]=="liquidez")["resultado"]=="APROVADO"


class RegistrarDecimalTest(unittest.TestCase):
    """Regressão 05/12/2026: o Neon devolve numeric como Decimal e o
    json.dumps de motivos/critérios quebrava o ranking diário do mercado
    amplo (TypeError: Object of type Decimal is not JSON serializable)."""

    def _engine_com_tabela(self):
        engine = _engine_sqlite()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT,"
                " referencia_em DATE, score INTEGER, elegivel BOOLEAN,"
                " motivos TEXT, criterios TEXT, fonte TEXT, criado_em DATETIME,"
                " UNIQUE(ticker, classe, referencia_em, fonte))"
            )
        return engine

    def test_para_json_seguro_converte_decimal_aninhado(self):
        entrada = {
            "pvp": Decimal("0.95"),
            "detalhe": {"limite": Decimal("0.06"), "serie": [Decimal("0.1"), Decimal("0.2")]},
            "data": date(2026, 12, 3),
            "nan": float("nan"),
            "texto": "Logística",
        }
        saida = _para_json_seguro(entrada)
        self.assertEqual(saida["pvp"], 0.95)
        self.assertIsInstance(saida["pvp"], float)
        self.assertEqual(saida["detalhe"], {"limite": 0.06, "serie": [0.1, 0.2]})
        self.assertEqual(saida["data"], "2026-12-03")
        self.assertIsNone(saida["nan"])
        self.assertEqual(saida["texto"], "Logística")
        # O resultado sempre serializa.
        json.dumps(saida, ensure_ascii=False)

    def test_registrar_grava_decimal_como_float(self):
        # O CAST(... AS jsonb) do SQLite converte o JSON ligado para 0 ao
        # ler de volta (artefato só do SQLite); por isso o conteúdo é
        # verificado nos parâmetros ligados ao INSERT, capturados aqui.
        engine = self._engine_com_tabela()
        guardadas = {}

        @event.listens_for(engine, "before_execute")
        def _ouvir(_conn, clauseelement, _multiparams, params, _opts):
            if "INSERT INTO oportunidades_triagem" in str(clauseelement) and isinstance(params, dict):
                guardadas.update(params)

        motivos = [
            {"criterio": "pvp", "resultado": "APROVADO", "valor": Decimal("0.95")},
            {"criterio": "dy", "resultado": "APROVADO", "valor": Decimal("0.12"),
             "detalhe": {"limite": Decimal("0.06"), "serie": [Decimal("0.1"), Decimal("0.2")]}},
        ]
        criterios = {"pvp": Decimal("0.95"), "dy": Decimal("0.12"),
                     "liquidez": Decimal("10000000"), "nan": float("nan")}
        with Session(engine) as sessao:
            ok = registrar(sessao, "BOOM11", "FII", date(2026, 12, 3), True,
                           criterios, motivos, 2)
            sessao.commit()
            self.assertTrue(ok)
            linha = sessao.execute(text(
                "SELECT ticker, score FROM oportunidades_triagem"
                " WHERE ticker='BOOM11'"
            )).first()
        self.assertIsNotNone(linha)
        self.assertEqual(linha[1], 2)
        motivos_ligados = json.loads(guardadas["motivos"])
        criterios_ligados = json.loads(guardadas["criterios"])
        self.assertEqual(motivos_ligados[0]["valor"], 0.95)
        self.assertEqual(motivos_ligados[1]["detalhe"], {"limite": 0.06, "serie": [0.1, 0.2]})
        self.assertEqual(criterios_ligados["pvp"], 0.95)
        self.assertEqual(criterios_ligados["liquidez"], 10000000.0)
        self.assertIsNone(criterios_ligados["nan"])


if __name__ == "__main__":
    unittest.main()
