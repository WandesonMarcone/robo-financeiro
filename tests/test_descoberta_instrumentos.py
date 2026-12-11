import unittest

from services.coletor_etfs_bdrs import registrar_instrumento
from services.descoberta_instrumentos import candidatos_b3, candidatos_cripto, descobrir_e_cadastrar
from services.planilha_instrumentos import COLUNAS_PLANILHA_INSTRUMENTOS, _atualizar_com_retry


class Resposta:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class Aba:
    def __init__(self, eventos, linhas=None):
        self.eventos = eventos
        self.linhas = linhas or [list(COLUNAS_PLANILHA_INSTRUMENTOS)]

    def get_all_values(self):
        return self.linhas

    def update(self, valores, intervalo, value_input_option=None):
        self.eventos.append(("planilha", intervalo, valores))

    def insert_row(self, valores, index=1, value_input_option=None):
        self.eventos.append(("cabecalho", index, valores))

    def freeze(self, **_kwargs):
        return None


class APIError(Exception):
    response = None


class AbaInstavel(Aba):
    def __init__(self, eventos):
        super().__init__(eventos)
        self.tentativas = 0

    def update(self, valores, intervalo, value_input_option=None):
        self.tentativas += 1
        if self.tentativas < 3:
            raise APIError("quota temporária")
        return super().update(valores, intervalo, value_input_option)


class Planilha:
    def __init__(self, aba):
        self.aba = aba

    def worksheet(self, _nome):
        return self.aba


class PlanilhaIndisponivel:
    def worksheet(self, _nome):
        raise RuntimeError("Sheets indisponível")


class ResultadoSQL:
    def mappings(self):
        return self

    def one(self):
        return {"id": 1, "ticker": "NOVO11", "tipo": "ETF"}


class Sessao:
    def __init__(self, eventos):
        self.eventos = eventos

    def execute(self, *_args, **_kwargs):
        self.eventos.append(("neon",))
        return ResultadoSQL()

    def commit(self):
        self.eventos.append(("commit",))

    def rollback(self):
        self.eventos.append(("rollback",))

    def close(self):
        pass


class DescobertaInstrumentosTests(unittest.TestCase):
    def test_lista_brapi_filtra_etf_com_cotacao_e_volume(self):
        payload = {"requestedAt": "2026-11-24T10:00:00Z", "stocks": [
            {"stock": "NOVO11", "name": "ETF Novo", "close": 10,
             "change": -1, "volume": 1000, "subType": "etf"},
            {"stock": "SEM11", "name": "Sem volume", "close": 10,
             "volume": 0, "subType": "etf"},
        ]}
        itens = candidatos_b3("ETF", get=lambda *_a, **_k: Resposta(payload))
        self.assertEqual(["NOVO11"], [x["ticker"] for x in itens])

    def test_lista_cripto_descarta_simbolo_interno_invalido(self):
        payload = [
            {"symbol": "figr_heloc", "market_cap_rank": 10, "current_price": 1,
             "total_volume": 100_000_000, "name": "Inválido"},
            {"symbol": "btc", "market_cap_rank": 1, "current_price": 500_000,
             "total_volume": 1_000_000_000, "name": "Bitcoin"},
        ]
        itens = candidatos_cripto(get=lambda *_a, **_k: Resposta(payload))
        self.assertEqual(["BTCBRL"], [x["ticker"] for x in itens])

    def test_planilha_repete_apierror_transitorio(self):
        eventos = []
        aba = AbaInstavel(eventos)
        esperas = []
        _atualizar_com_retry(aba, [["BOVA11"]], "A2:P2", dormir=esperas.append)
        self.assertEqual(3, aba.tentativas)
        self.assertEqual([1, 2], esperas)
        self.assertEqual("planilha", eventos[-1][0])

    def test_cadastro_grava_neon_antes_da_planilha(self):
        eventos = []
        planilha = Planilha(Aba(eventos))
        registrar_instrumento(
            "NOVO11", "ETF", nome="ETF Novo", planilha=planilha,
            session_factory=lambda: Sessao(eventos),
        )
        self.assertEqual("neon", eventos[0][0])
        self.assertEqual("planilha", eventos[-1][0])

    def test_cadastro_preserva_neon_quando_espelho_falha(self):
        eventos = []
        resultado = registrar_instrumento(
            "NOVO11", "ETF", nome="ETF Novo", planilha=PlanilhaIndisponivel(),
            session_factory=lambda: Sessao(eventos),
        )
        self.assertEqual("neon", eventos[0][0])
        self.assertEqual("PENDENTE", resultado["espelho_planilha"])
        self.assertEqual("RuntimeError", resultado["erro_espelho"])

    def test_descoberta_nao_recadastra_ticker_da_planilha(self):
        eventos = []
        linhas = [list(COLUNAS_PLANILHA_INSTRUMENTOS), ["NOVO11"]]
        planilha = Planilha(Aba(eventos, linhas=linhas))
        payload = {"stocks": [
            {"stock": "NOVO11", "name": "ETF Novo", "close": 10,
             "change": 1, "volume": 2_000_000, "subType": "etf"},
        ]}
        chamados = []
        resultado = descobrir_e_cadastrar(
            "ETF", planilha=planilha,
            buscar_existentes_neon=lambda _tipo: set(),
            get=lambda *_a, **_k: Resposta(payload),
            registrar=lambda *a, **k: chamados.append((a, k)),
        )
        self.assertEqual([], chamados)
        self.assertEqual([], resultado["adicionados"])

    def test_descoberta_continua_quando_lista_planilha_falha(self):
        payload = {"stocks": [
            {"stock": "NOVO11", "name": "ETF Novo", "close": 10,
             "change": 1, "volume": 2_000_000, "subType": "etf"},
        ]}
        chamados = []
        resultado = descobrir_e_cadastrar(
            "ETF", planilha=PlanilhaIndisponivel(),
            buscar_existentes_neon=lambda _tipo: set(),
            get=lambda *_a, **_k: Resposta(payload),
            registrar=lambda *a, **k: chamados.append((a, k)) or {"ticker": a[0]},
            enriquecer=lambda *a, **k: {},
        )
        self.assertEqual("PENDENTE", resultado["espelho_lista"])
        self.assertEqual("NOVO11", chamados[0][0][0])

    def test_descoberta_nao_reativa_desativado_no_neon(self):
        """Lápide do enxugamento: ticker desativado no Neon (ativo=FALSE)
        e já removido da planilha NÃO pode ser recadastrado — o upsert de
        registrar_instrumento o reativaria (ativo=TRUE no conflito)."""
        eventos = []
        planilha = Planilha(Aba(eventos))  # planilha sem o ticker
        payload = {"stocks": [
            {"stock": "EXTRA11", "name": "ETF Extra", "close": 10,
             "change": 1, "volume": 2_000_000, "subType": "etf"},
        ]}
        chamados = []
        resultado = descobrir_e_cadastrar(
            "ETF", planilha=planilha,
            buscar_existentes_neon=lambda _tipo: {"EXTRA11"},
            get=lambda *_a, **_k: Resposta(payload),
            registrar=lambda *a, **k: chamados.append((a, k)),
        )
        self.assertEqual([], chamados)
        self.assertEqual([], resultado["adicionados"])
        self.assertEqual("OK", resultado["cadastro_neon"])

    def test_descoberta_respeita_piso_de_qualidade(self):
        """Mesmo piso do importar/Radar: ETF novo abaixo de R$ 10M de
        volume financeiro no dia não entra pela descoberta."""
        eventos = []
        planilha = Planilha(Aba(eventos))
        payload = {"stocks": [
            {"stock": "FRACO11", "name": "ETF Fraco", "close": 10,
             "change": 1, "volume": 1000, "subType": "etf"},
        ]}
        chamados = []
        resultado = descobrir_e_cadastrar(
            "ETF", planilha=planilha,
            buscar_existentes_neon=lambda _tipo: set(),
            get=lambda *_a, **_k: Resposta(payload),
            registrar=lambda *a, **k: chamados.append((a, k)),
        )
        self.assertEqual([], chamados)
        self.assertEqual(["FRACO11"], resultado["ignorados_qualidade"])

    def test_descoberta_nao_cadastra_sem_conferir_o_neon(self):
        """Sem ler o cadastro do Neon (ativos e desativados), a
        descoberta falha fechada em vez de registrar às cegas."""
        eventos = []
        planilha = Planilha(Aba(eventos))
        payload = {"stocks": [
            {"stock": "NOVO11", "name": "ETF Novo", "close": 10,
             "change": 1, "volume": 2_000_000, "subType": "etf"},
        ]}

        def neon_indisponivel(_tipo):
            raise RuntimeError("Neon indisponível")

        chamados = []
        resultado = descobrir_e_cadastrar(
            "ETF", planilha=planilha,
            buscar_existentes_neon=neon_indisponivel,
            get=lambda *_a, **_k: Resposta(payload),
            registrar=lambda *a, **k: chamados.append((a, k)),
        )
        self.assertEqual([], chamados)
        self.assertEqual([], resultado["adicionados"])
        self.assertEqual("INDISPONIVEL", resultado["cadastro_neon"])
        self.assertTrue(resultado["falhas"])

    def test_aba_legada_sem_cabecalho_preserva_primeiro_ativo(self):
        eventos = []
        linha_legada = [
            "BOVA11", "ETF Ibovespa", "167", "0,5", "Ibovespa",
            "1", "1", "-18", "50", "8", "—", "10", "—",
            "YAHOO_FINANCE", "2026-11-17", "17/11/2026 23:08",
        ]
        aba = Aba(eventos, linhas=[linha_legada])
        planilha = Planilha(aba)
        from services.planilha_instrumentos import listar_tickers_planilha

        self.assertEqual({"BOVA11"}, listar_tickers_planilha("ETF", planilha))
        self.assertEqual("cabecalho", eventos[0][0])
        self.assertEqual("TICKER", eventos[0][2][0])
        self.assertEqual("BOVA11", aba.linhas[0][0])


if __name__ == "__main__":
    unittest.main()
