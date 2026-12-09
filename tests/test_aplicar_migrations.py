"""Testes do runner de migrations (scripts/aplicar_migrations.py).

Duas camadas:
- Testes SQLite (sempre rodam, sem rede e sem Postgres): logica pura e
  orquestracao do runner com fixtures de uma so instrucao por arquivo
  (o driver SQLite nao aceita varias instrucoes numa so chamada).
- Testes Postgres (pulados sem TEST_POSTGRES_URL; rodam no job
  migrations-postgres do CI): mesmos mecanismos no Postgres real,
  incluindo bloco DO $$, arquivo com varias instrucoes e o CLI de
  verdade (subprocesso com DATABASE_URL).

Nada aqui toca o Neon de producao: os testes usam banco em memoria
(SQLite) ou o service Postgres do CI (TEST_POSTGRES_URL).
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from scripts.aplicar_migrations import (
    aplicar_migration,
    executar,
    garantir_ledger,
    listar_aplicadas,
    listar_migrations,
    versao_de_arquivo,
)

RAIZ = Path(__file__).resolve().parents[1]
DIRETORIO_REAL = RAIZ / "migrations" / "versions"
TEST_POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL")

# Fixtures SQLite: uma instrucao por arquivo.
SQLITE_FIXTURES = {
    "0001_criar_tabela.sql": (
        "CREATE TABLE IF NOT EXISTS teste_valores "
        "(id INTEGER PRIMARY KEY, valor TEXT)"
    ),
    "0002_inserir_linha.sql": (
        "INSERT INTO teste_valores (id, valor) VALUES (1, 'um')"
    ),
    "0003_outra_tabela.sql": (
        "CREATE TABLE IF NOT EXISTS teste_outra (id INTEGER PRIMARY KEY)"
    ),
}

# Fixtures Postgres: incluem varias instrucoes e bloco DO $$.
POSTGRES_FIXTURES = {
    "0001_criar_tabela.sql": (
        "CREATE TABLE IF NOT EXISTS teste_valores "
        "(id INTEGER PRIMARY KEY, valor TEXT);\n"
        "INSERT INTO teste_valores (id, valor) VALUES (1, 'um') "
        "ON CONFLICT (id) DO NOTHING;"
    ),
    "0002_bloco_do.sql": (
        "DO $$ BEGIN "
        "INSERT INTO teste_valores (id, valor) VALUES (2, 'dois') "
        "ON CONFLICT (id) DO NOTHING; END $$;"
    ),
    "0003_criar_vista.sql": (
        "CREATE OR REPLACE VIEW teste_vista AS "
        "SELECT id, valor FROM teste_valores;"
    ),
    "0004_adicionar_coluna.sql": (
        "ALTER TABLE teste_valores "
        "ADD COLUMN IF NOT EXISTS extra TEXT;"
    ),
}

FALHA_FIXTURES = {
    "0001_valida.sql": "CREATE TABLE IF NOT EXISTS teste_ok (id INTEGER PRIMARY KEY)",
    # Arquivo com instrucao valida seguida de instrucao invalida: nada
    # dele pode ficar aplicado (nem a tabela, nem a linha no ledger).
    "0002_quebra.sql": (
        "CREATE TABLE teste_quebra (id INTEGER PRIMARY KEY); "
        "INSERT INTO tabela_inexistente VALUES (1);"
    ),
}


def _escrever_diretorio(arquivos):
    tmp = tempfile.TemporaryDirectory()
    diretorio = Path(tmp.name)
    for nome, sql in arquivos.items():
        (diretorio / nome).write_text(sql, encoding="utf-8")
    return tmp, diretorio


def _tabelas(engine):
    return set(inspect(engine).get_table_names())


class VersaoTest(unittest.TestCase):
    def test_versao_tira_extensao_sql(self):
        self.assertEqual(
            versao_de_arquivo("0035_catalogo_acoes_fiis.sql"),
            "0035_catalogo_acoes_fiis")

    def test_versao_sem_extensao_fica_igual(self):
        self.assertEqual(versao_de_arquivo("0035_catalogo_acoes_fiis"),
                         "0035_catalogo_acoes_fiis")

    def test_listar_ordena_por_nome_do_arquivo(self):
        tmp, diretorio = _escrever_diretorio({
            "0002_b.sql": "SELECT 1",
            "0001_a.sql": "SELECT 1",
            "0010_c.sql": "SELECT 1",
        })
        try:
            versoes = [v for v, _ in listar_migrations(diretorio)]
            self.assertEqual(versoes, ["0001_a", "0002_b", "0010_c"])
        finally:
            tmp.cleanup()

    def test_listar_ignora_arquivos_sem_sql(self):
        tmp, diretorio = _escrever_diretorio({
            "0001_a.sql": "SELECT 1",
            "leia-me.md": "# nada",
        })
        try:
            versoes = [v for v, _ in listar_migrations(diretorio)]
            self.assertEqual(versoes, ["0001_a"])
        finally:
            tmp.cleanup()

    def test_numero_duplicado_com_nome_diferente_vira_version_diferente(self):
        tmp, diretorio = _escrever_diretorio({
            "0012_indices_mercado_diario.sql": "SELECT 1",
            "0012_sobreposicoes_manuais_ativos.sql": "SELECT 1",
        })
        try:
            versoes = [v for v, _ in listar_migrations(diretorio)]
            self.assertEqual(versoes, ["0012_indices_mercado_diario",
                                       "0012_sobreposicoes_manuais_ativos"])
        finally:
            tmp.cleanup()

    def test_diretorio_inexistente_levanta_erro_claro(self):
        with self.assertRaises(FileNotFoundError):
            listar_migrations("/tmp/diretorio-que-nao-existe-migrations")

    def test_diretorio_real_tem_as_duplicatas_como_versions_distintas(self):
        migs = listar_migrations(DIRETORIO_REAL)
        versoes = [v for v, _ in migs]
        self.assertGreaterEqual(len(migs), 31)
        self.assertEqual(len(set(versoes)), len(versoes))
        self.assertNotIn("0011_classificacoes_ativos", versoes)
        for esperada in ("0012_indices_mercado_diario",
                         "0012_sobreposicoes_manuais_ativos",
                         "0027_auditoria_completude_ativos",
                         "0027_historico_universo_acoes",
                         "0031_alertas_movimento",
                         "0031_carteira_capital_acoes",
                         "0032_carteira_gerenciais_fiis",
                         "0032_mercado_amplo_eod",
                         "0036_url_origem_documentos",
                         "0037_retry_erros_documentos",
                         "0038_cnpj_ativos_cadastro"):
            self.assertIn(esperada, versoes)


class RunnerSQLiteTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")

    def tearDown(self):
        self.engine.dispose()

    def test_aplica_tudo_e_registra_no_ledger(self):
        tmp, diretorio = _escrever_diretorio(SQLITE_FIXTURES)
        try:
            resumo, codigo = executar(diretorio=diretorio, engine=self.engine)
            self.assertEqual(codigo, 0)
            self.assertEqual(resumo["aplicadas_agora"],
                             ["0001_criar_tabela", "0002_inserir_linha",
                              "0003_outra_tabela"])
            self.assertEqual(listar_aplicadas(self.engine),
                             {"0001_criar_tabela", "0002_inserir_linha",
                              "0003_outra_tabela"})
            self.assertIn("teste_valores", _tabelas(self.engine))
            with self.engine.connect() as conn:
                linhas = conn.execute(
                    text("SELECT COUNT(*) FROM teste_valores")).scalar()
            self.assertEqual(linhas, 1)
        finally:
            tmp.cleanup()

    def test_segunda_execucao_e_noop(self):
        tmp, diretorio = _escrever_diretorio(SQLITE_FIXTURES)
        try:
            executar(diretorio=diretorio, engine=self.engine)
            resumo, codigo = executar(diretorio=diretorio, engine=self.engine)
            self.assertEqual(codigo, 0)
            self.assertEqual(resumo["aplicadas_agora"], [])
            self.assertEqual(resumo["pendentes"], [])
        finally:
            tmp.cleanup()

    def test_check_sai_com_erro_quando_ha_pendente_e_zero_quando_nao_ha(self):
        tmp, diretorio = _escrever_diretorio(SQLITE_FIXTURES)
        try:
            resumo, codigo = executar(diretorio=diretorio, check=True,
                                      engine=self.engine)
            self.assertEqual(codigo, 1)
            self.assertEqual(resumo["status"], "PENDENTE")
            self.assertEqual(len(resumo["pendentes"]), 3)
            executar(diretorio=diretorio, engine=self.engine)
            _, codigo = executar(diretorio=diretorio, check=True,
                                 engine=self.engine)
            self.assertEqual(codigo, 0)
        finally:
            tmp.cleanup()

    def test_dry_run_nao_escreve_nada_nem_cria_o_ledger(self):
        tmp, diretorio = _escrever_diretorio(SQLITE_FIXTURES)
        try:
            resumo, codigo = executar(diretorio=diretorio, dry_run=True,
                                      engine=self.engine)
            self.assertEqual(codigo, 0)
            self.assertEqual(len(resumo["pendentes"]), 3)
            self.assertFalse(inspect(self.engine).has_table("schema_migrations"))
            self.assertNotIn("teste_valores", _tabelas(self.engine))
        finally:
            tmp.cleanup()

    def test_arquivo_aplica_so_um(self):
        tmp, diretorio = _escrever_diretorio(SQLITE_FIXTURES)
        try:
            resumo, codigo = executar(diretorio=diretorio,
                                      arquivo="0002_inserir_linha",
                                      engine=self.engine)
            # 0002 depende da tabela da 0001: falha, e nada dela e aplicado.
            self.assertEqual(codigo, 1)
            self.assertEqual(resumo["erros"][0]["version"], "0002_inserir_linha")
            self.assertNotIn("0002_inserir_linha", listar_aplicadas(self.engine))
        finally:
            tmp.cleanup()

    def test_arquivo_com_extensao_sql_tambem_funciona(self):
        tmp, diretorio = _escrever_diretorio(SQLITE_FIXTURES)
        try:
            resumo, codigo = executar(diretorio=diretorio,
                                      arquivo="0001_criar_tabela.sql",
                                      engine=self.engine)
            self.assertEqual(codigo, 0)
            self.assertEqual(resumo["aplicadas_agora"], ["0001_criar_tabela"])
            self.assertEqual(resumo["pendentes"], ["0001_criar_tabela"])
        finally:
            tmp.cleanup()

    def test_arquivo_inexistente_e_erro(self):
        tmp, diretorio = _escrever_diretorio(SQLITE_FIXTURES)
        try:
            _, codigo = executar(diretorio=diretorio, arquivo="9999_falta",
                                 engine=self.engine)
            self.assertEqual(codigo, 1)
        finally:
            tmp.cleanup()

    def test_arquivo_ja_aplicado_e_noop(self):
        tmp, diretorio = _escrever_diretorio(SQLITE_FIXTURES)
        try:
            executar(diretorio=diretorio, engine=self.engine)
            resumo, codigo = executar(diretorio=diretorio,
                                      arquivo="0001_criar_tabela",
                                      engine=self.engine)
            self.assertEqual(codigo, 0)
            self.assertEqual(resumo["aplicadas_agora"], [])
        finally:
            tmp.cleanup()

    def test_arquivo_invalido_nao_aplica_nada_dele(self):
        tmp, diretorio = _escrever_diretorio(FALHA_FIXTURES)
        try:
            resumo, codigo = executar(diretorio=diretorio, engine=self.engine)
            self.assertEqual(codigo, 1)
            self.assertEqual(resumo["aplicadas_agora"], ["0001_valida"])
            self.assertIn("0001_valida", listar_aplicadas(self.engine))
            # Nada da migration que quebrou: nem a tabela, nem a linha.
            self.assertNotIn("teste_quebra", _tabelas(self.engine))
            self.assertNotIn("0002_quebra", listar_aplicadas(self.engine))
        finally:
            tmp.cleanup()

    def test_aplicar_migration_invalida_nao_deixa_linha_no_ledger(self):
        garantir_ledger(self.engine)
        with self.assertRaises(Exception):
            aplicar_migration(self.engine, "0009_ruim", "CREATE TABLEE x (id INT)")
        self.assertNotIn("0009_ruim", listar_aplicadas(self.engine))

    def test_arquivo_vazio_e_registrado_sem_executar_nada(self):
        tmp, diretorio = _escrever_diretorio({
            "0001_vazio.sql": "-- so um comentario\n",
        })
        try:
            resumo, codigo = executar(diretorio=diretorio, engine=self.engine)
            self.assertEqual(codigo, 0)
            self.assertEqual(resumo["aplicadas_agora"], ["0001_vazio"])
        finally:
            tmp.cleanup()

    def test_garantir_ledger_e_idempotente(self):
        garantir_ledger(self.engine)
        garantir_ledger(self.engine)
        self.assertEqual(listar_aplicadas(self.engine), set())

    def test_dry_run_do_diretorio_real_lista_todos_como_pendentes(self):
        resumo, codigo = executar(diretorio=DIRETORIO_REAL, dry_run=True,
                                  engine=self.engine)
        self.assertEqual(codigo, 0)
        self.assertEqual(len(resumo["pendentes"]), len(listar_migrations(DIRETORIO_REAL)))
        self.assertFalse(inspect(self.engine).has_table("schema_migrations"))


@unittest.skipUnless(TEST_POSTGRES_URL, "sem Postgres (TEST_POSTGRES_URL ausente)")
class RunnerPostgresTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(TEST_POSTGRES_URL)
        with self.engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS schema_migrations CASCADE"))
            conn.execute(text("DROP VIEW IF EXISTS teste_vista CASCADE"))
            conn.execute(text("DROP TABLE IF EXISTS teste_valores CASCADE"))
            conn.execute(text("DROP TABLE IF EXISTS teste_outra CASCADE"))
            conn.execute(text("DROP TABLE IF EXISTS teste_ok CASCADE"))
            conn.execute(text("DROP TABLE IF EXISTS teste_quebra CASCADE"))

    def tearDown(self):
        self.engine.dispose()

    def test_aplica_tudo_no_postgres_e_ledger_igual_ao_numero_de_arquivos(self):
        tmp, diretorio = _escrever_diretorio(POSTGRES_FIXTURES)
        try:
            resumo, codigo = executar(diretorio=diretorio, engine=self.engine)
            self.assertEqual(codigo, 0)
            self.assertEqual(len(resumo["aplicadas_agora"]), len(POSTGRES_FIXTURES))
            self.assertEqual(len(listar_aplicadas(self.engine)),
                             len(POSTGRES_FIXTURES))
            with self.engine.connect() as conn:
                total = conn.execute(
                    text("SELECT COUNT(*) FROM teste_valores")).scalar()
                vista = conn.execute(
                    text("SELECT COUNT(*) FROM teste_vista")).scalar()
            self.assertEqual(total, 2)  # linhas do CREATE e do bloco DO
            self.assertEqual(vista, 2)
            # Segunda execucao: no-op.
            resumo2, codigo2 = executar(diretorio=diretorio, engine=self.engine)
            self.assertEqual(codigo2, 0)
            self.assertEqual(resumo2["aplicadas_agora"], [])
        finally:
            tmp.cleanup()

    def test_arquivo_com_erro_no_meio_desfaz_tudo_dele(self):
        tmp, diretorio = _escrever_diretorio(FALHA_FIXTURES)
        try:
            resumo, codigo = executar(diretorio=diretorio, engine=self.engine)
            self.assertEqual(codigo, 1)
            self.assertEqual(resumo["aplicadas_agora"], ["0001_valida"])
            # O CREATE da 0002 rodou, o INSERT falhou: a transacao desfez o CREATE.
            self.assertNotIn("teste_quebra", _tabelas(self.engine))
            self.assertNotIn("0002_quebra", listar_aplicadas(self.engine))
        finally:
            tmp.cleanup()

    def test_cli_check_devolve_codigo_correto(self):
        tmp, diretorio = _escrever_diretorio(POSTGRES_FIXTURES)
        try:
            ambiente = dict(os.environ)
            ambiente["DATABASE_URL"] = TEST_POSTGRES_URL
            cmd = [sys.executable, "-m", "scripts.aplicar_migrations",
                   "--check", "--diretorio", str(diretorio)]
            antes = subprocess.run(cmd, cwd=RAIZ, env=ambiente,
                                   capture_output=True, text=True)
            self.assertEqual(antes.returncode, 1)
            executar(diretorio=diretorio, engine=self.engine)
            depois = subprocess.run(cmd, cwd=RAIZ, env=ambiente,
                                    capture_output=True, text=True)
            self.assertEqual(depois.returncode, 0)
        finally:
            tmp.cleanup()

    def test_cli_dry_run_nao_escreve_nada(self):
        tmp, diretorio = _escrever_diretorio(POSTGRES_FIXTURES)
        try:
            ambiente = dict(os.environ)
            ambiente["DATABASE_URL"] = TEST_POSTGRES_URL
            cmd = [sys.executable, "-m", "scripts.aplicar_migrations",
                   "--dry-run", "--diretorio", str(diretorio)]
            proc = subprocess.run(cmd, cwd=RAIZ, env=ambiente,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(inspect(self.engine).has_table("schema_migrations"))
            self.assertNotIn("teste_valores", _tabelas(self.engine))
        finally:
            tmp.cleanup()


@unittest.skipUnless(TEST_POSTGRES_URL, "sem Postgres (TEST_POSTGRES_URL ausente)")
class BackfillCnpjAtivosPostgresTest(unittest.TestCase):
    """Aplica a migration real 0038 num Postgres de teste com dados de exemplo.

    Cobre o backfill do CNPJ em ``ativos`` (item 44): ON/PN da mesma
    emissora, marcador PENDENTE-RENT4 que não pode ser resolvido, CNPJ
    real divergente que não pode ser sobrescrito e idempotência.
    """

    def setUp(self):
        self.engine = create_engine(TEST_POSTGRES_URL)
        with self.engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS schema_migrations CASCADE"))
            conn.execute(text("DROP TABLE IF EXISTS ativos CASCADE"))
            conn.execute(text("DROP TABLE IF EXISTS cadastro_cnpj_acoes CASCADE"))
            conn.execute(text("DROP TABLE IF EXISTS cadastro_cnpj_fiis CASCADE"))
            conn.execute(text(
                "CREATE TABLE ativos (id SERIAL PRIMARY KEY, ticker TEXT UNIQUE,"
                " cnpj TEXT UNIQUE, tipo TEXT)"))
            conn.execute(text(
                "CREATE TABLE cadastro_cnpj_acoes (ticker TEXT PRIMARY KEY,"
                " cnpj TEXT NOT NULL)"))
            conn.execute(text(
                "CREATE TABLE cadastro_cnpj_fiis (ticker TEXT PRIMARY KEY,"
                " cnpj TEXT NOT NULL)"))
            conn.execute(text(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('PETR3', NULL, 'ACAO'), ('PETR4', NULL, 'ACAO'),"
                " ('VALE3', NULL, 'ACAO'),"
                " ('RENT3', '16.670.085/0001-55', 'ACAO'),"
                " ('RENT4', 'PENDENTE-RENT4', 'ACAO'),"
                " ('KNCR11', NULL, 'FII'), ('HSRE11', NULL, 'FII'),"
                " ('DIVER3', '11.111.111/0001-11', 'ACAO'),"
                " ('SEMCD3', NULL, 'ACAO')"))
            conn.execute(text(
                "INSERT INTO cadastro_cnpj_acoes (ticker, cnpj) VALUES"
                " ('PETR3', '33000167000101'), ('PETR4', '33000167000101'),"
                " ('VALE3', '33592510000154'),"
                " ('RENT3', '16670085000155'), ('RENT4', '16670085000155'),"
                " ('DIVER3', '22222222000122')"))
            conn.execute(text(
                "INSERT INTO cadastro_cnpj_fiis (ticker, cnpj) VALUES"
                " ('KNCR11', '16706958000132'), ('HSRE11', '12345678000199')"))

    def tearDown(self):
        self.engine.dispose()

    def _cnpjs(self):
        with self.engine.connect() as conn:
            return dict(conn.execute(
                text("SELECT ticker, cnpj FROM ativos")).all())

    def test_backfill_preenche_nulos_respeitando_unicidade(self):
        sql = (DIRETORIO_REAL / "0038_cnpj_ativos_cadastro.sql").read_text(
            encoding="utf-8")
        # aplicar_migration pressupõe o ledger criado (o executar() chama
        # garantir_ledger antes); aqui o setUp derrubou o ledger.
        garantir_ledger(self.engine)
        aplicar_migration(self.engine, "0038_cnpj_ativos_cadastro", sql)
        linhas = self._cnpjs()
        # ON/PN: só o primeiro em ordem alfabética recebe o CNPJ.
        self.assertEqual(linhas["PETR3"], "33000167000101")
        self.assertIsNone(linhas["PETR4"])
        self.assertEqual(linhas["VALE3"], "33592510000154")
        self.assertEqual(linhas["KNCR11"], "16706958000132")
        self.assertEqual(linhas["HSRE11"], "12345678000199")
        # RENT4 fica com o marcador de propósito: RENT3 já guarda o CNPJ
        # da Localiza (mesmo em formato com pontuação) — decisão da 0020.
        self.assertEqual(linhas["RENT4"], "PENDENTE-RENT4")
        self.assertEqual(linhas["RENT3"], "16.670.085/0001-55")
        # CNPJ real divergente não é sobrescrito; sem cadastro, segue NULL.
        self.assertEqual(linhas["DIVER3"], "11.111.111/0001-11")
        self.assertIsNone(linhas["SEMCD3"])
        self.assertIn("0038_cnpj_ativos_cadastro",
                      listar_aplicadas(self.engine))
        # Segunda execução: idempotente, nada muda.
        with self.engine.begin() as conn:
            conn.exec_driver_sql(sql)
        self.assertEqual(self._cnpjs(), linhas)


if __name__ == "__main__":
    unittest.main()

