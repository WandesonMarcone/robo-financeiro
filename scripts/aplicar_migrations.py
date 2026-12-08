"""Runner de migrations do Neon (ledger ``schema_migrations``).

Aplica os arquivos ``migrations/versions/*.sql`` que ainda nao estao
registrados no ledger, na ordem do nome do arquivo. Para cada migration
pendente, o SQL do arquivo e o registro no ledger acontecem NA MESMA
transacao: se qualquer parte falhar, nada daquela migration e aplicado
(nem o SQL, nem a linha no ledger).

Convencoes (ver ``migrations/README.md``):
- ``version`` = nome do arquivo sem ``.sql`` (ex.: ``0012_indices_mercado_diario``).
  Numeros duplicados (0012, 0027, 0031, 0032) sao arquivos diferentes e
  viram linhas diferentes no ledger -- nunca renomear arquivos.
- O ledger e criado com ``CREATE TABLE IF NOT EXISTS`` quando nao existe.
- A aplicacao NUNCA roda no boot: uso manual pelo operador.

Uso:
    python -m scripts.aplicar_migrations --dry-run
    python -m scripts.aplicar_migrations --check
    python -m scripts.aplicar_migrations --arquivo 0036_nova_tabela
    python -m scripts.aplicar_migrations --arquivo 0036_nova_tabela.sql
    python -m scripts.aplicar_migrations --diretorio migrations/versions

Requer ``DATABASE_URL`` (string de conexao do Neon). Sem ela, o script
falha com erro controlado e nao cria nenhum banco local.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from pipeline_dados.conexao import BancoNaoConfiguradoError, obter_engine

DIRETORIO_PADRAO = "migrations/versions"
TABELA_LEDGER = "schema_migrations"

DDL_LEDGER = f"""CREATE TABLE IF NOT EXISTS {TABELA_LEDGER} (
    version VARCHAR(255) PRIMARY KEY,
    aplicada_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
)"""

SQL_LISTAR_APLICADAS = f"SELECT version FROM {TABELA_LEDGER}"
SQL_REGISTRAR = (
    f"INSERT INTO {TABELA_LEDGER} (version) VALUES (:version) "
    "ON CONFLICT (version) DO NOTHING"
)


def versao_de_arquivo(nome_arquivo):
    """``0035_catalogo_acoes_fiis.sql`` -> ``0035_catalogo_acoes_fiis``."""
    nome = Path(str(nome_arquivo)).name
    return nome[:-4] if nome.endswith(".sql") else nome


def listar_migrations(diretorio):
    """Lista ``(version, caminho)`` dos ``*.sql`` do diretorio, por nome.

    Levanta ``ValueError`` se dois arquivos mapearem para a mesma version
    (nao deve acontecer: version e o nome do arquivo).
    """
    diretorio = Path(diretorio)
    if not diretorio.is_dir():
        raise FileNotFoundError(f"Diretorio de migrations nao encontrado: {diretorio}")
    entradas = []
    for caminho in sorted(diretorio.glob("*.sql")):
        if not caminho.is_file():
            continue
        entradas.append((versao_de_arquivo(caminho.name), caminho))
    versoes = [versao for versao, _ in entradas]
    if len(set(versoes)) != len(versoes):
        duplicadas = sorted({v for v in versoes if versoes.count(v) > 1})
        raise ValueError(f"Versions duplicadas no diretorio: {duplicadas}")
    return entradas


def _tem_conteudo_sql(sql):
    """True se o texto tem algum comando alem de comentarios e brancos.

    Usado so para decidir se ha algo a executar; a execucao usa o texto
    original. Blocos ``DO $$`` com ``;`` dentro nao sao divididos: o SQL
    do arquivo e executado inteiro, como um so comando do driver.
    """
    for linha in str(sql).splitlines():
        texto = linha.strip()
        if not texto or texto.startswith("--"):
            continue
        return True
    return False


def _ledger_existe(engine):
    return inspect(engine).has_table(TABELA_LEDGER)


def garantir_ledger(engine):
    """Cria o ledger se ele nao existir (idempotente)."""
    with engine.begin() as conn:
        conn.execute(text(DDL_LEDGER))


def listar_aplicadas(engine):
    """Versoes ja registradas; conjunto vazio se o ledger nao existir."""
    if not _ledger_existe(engine):
        return set()
    with engine.connect() as conn:
        linhas = conn.execute(text(SQL_LISTAR_APLICADAS)).all()
    return {str(linha[0]) for linha in linhas}


def aplicar_migration(engine, version, sql):
    """Aplica UMA migration + registro no ledger, numa so transacao.

    Em erro, nada e aplicado (nem o SQL, nem a linha no ledger).
    Arquivo vazio (ou so comentarios) e registrado sem executar nada.
    """
    with engine.begin() as conn:
        if _tem_conteudo_sql(sql):
            conn.exec_driver_sql(sql)
        conn.execute(text(SQL_REGISTRAR), {"version": version})


def executar(diretorio=DIRETORIO_PADRAO, dry_run=False, check=False,
             arquivo=None, engine=None):
    """Orquestra a aplicacao. Retorna ``(resumo, codigo_saida)``.

    - ``dry_run``: so lista o que esta pendente; nao escreve nada (nem
      cria o ledger).
    - ``check``: sai com 1 se houver pendente, 0 se nao houver; tambem
      nao escreve nada. Tem precedencia sobre ``dry_run``.
    - ``arquivo``: aplica so esse arquivo (nome com ou sem ``.sql``).
    - ``engine``: injecao para testes; sem ele, usa ``obter_engine()``
      (``DATABASE_URL``).
    """
    if engine is None:
        engine = obter_engine()
    migs = listar_migrations(diretorio)
    if arquivo:
        alvo = versao_de_arquivo(arquivo)
        migs = [m for m in migs
                if m[0] == alvo or m[1].name == str(arquivo)]
        if not migs:
            return ({"status": "ERRO",
                     "erro": f"Migration nao encontrada no diretorio: {arquivo}",
                     "diretorio": str(diretorio)}, 1)

    aplicadas = listar_aplicadas(engine)
    pendentes = [(versao, caminho) for versao, caminho in migs
                 if versao not in aplicadas]
    resumo = {
        "status": "OK",
        "total_arquivos": len(migs),
        "ja_aplicadas": sorted(aplicadas & {versao for versao, _ in migs}),
        "pendentes": [versao for versao, _ in pendentes],
        "aplicadas_agora": [],
        "erros": [],
    }
    if check:
        if pendentes:
            resumo["status"] = "PENDENTE"
            return resumo, 1
        return resumo, 0
    if dry_run:
        return resumo, 0

    garantir_ledger(engine)
    aplicadas = listar_aplicadas(engine)
    pendentes = [(versao, caminho) for versao, caminho in migs
                 if versao not in aplicadas]
    resumo["pendentes"] = [versao for versao, _ in pendentes]
    for versao, caminho in pendentes:
        try:
            sql = caminho.read_text(encoding="utf-8")
            aplicar_migration(engine, versao, sql)
        except Exception as exc:  # noqa: BLE001 - erro vira resumo, nao traceback
            resumo["status"] = "ERRO"
            resumo["erros"].append({
                "version": versao,
                "erro": type(exc).__name__,
                "mensagem": str(exc),
            })
            return resumo, 1
        resumo["aplicadas_agora"].append(versao)
    return resumo, 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="Lista o que esta pendente sem gravar nada")
    parser.add_argument("--check", action="store_true",
                        help="Sai com erro se houver migration pendente (para o CI)")
    parser.add_argument("--arquivo", default="",
                        help="Aplica so este arquivo (nome com ou sem .sql)")
    parser.add_argument("--diretorio", default=DIRETORIO_PADRAO,
                        help="Diretorio com os arquivos *.sql")
    args = parser.parse_args(argv)
    try:
        resumo, codigo = executar(
            diretorio=args.diretorio,
            dry_run=args.dry_run,
            check=args.check,
            arquivo=args.arquivo or None,
        )
    except (BancoNaoConfiguradoError, FileNotFoundError, ValueError) as exc:
        print(json.dumps({"status": "ERRO", "erro": str(exc)},
                         ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(resumo, ensure_ascii=False, indent=2))
    return codigo


if __name__ == "__main__":
    raise SystemExit(main())
