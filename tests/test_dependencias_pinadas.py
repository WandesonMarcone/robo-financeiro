"""Dependências pinadas e lockfile presente (auditoria 2026-12-08, área 1).

O defeito: ``requirements.txt`` deixava soltos Flask, pandas,
requests, yfinance, openai, groq, SQLAlchemy etc. (só 6 pacotes
pinados) e não havia lockfile — cada instalação podia resolver
versões diferentes. Estes testes travam a correção:

- toda linha de requisito direto em ``requirements.txt`` é ``==``
  (nada solto, nada com ``>=``/``~=``);
- ``requirements-lock.txt`` existe e tem tudo pinado;
- cada pin direto aparece no lockfile com a mesma versão.

Contra o ``requirements.txt`` antigo o teste falha (ex.: ``Flask``
sem versão, ``setuptools>=65.0.0``) e sem lockfile falha por
``FileNotFoundError``. Os valores pinados são os resolvidos em
2026-12-11 num venv limpo Python 3.12 — travar, não subir major.
"""
import re
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PIN = re.compile(r"^([A-Za-z0-9_.\-]+)(\[[^\]]+\])?==([^\s;]+)$")


def _requisitos(caminho):
    requisitos = {}
    for linha in Path(caminho).read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#"):
            continue
        match = PIN.match(linha)
        if match is None:
            return None, linha
        nome = match.group(1).lower().replace("_", "-")
        requisitos[nome] = match.group(3)
    return requisitos, None


class DependenciasPinadasTest(unittest.TestCase):
    def test_requirements_txt_todo_pinado(self):
        requisitos, invalida = _requisitos(RAIZ / "requirements.txt")
        self.assertIsNone(
            invalida,
            f"requisito sem pin exato (==) em requirements.txt: {invalida!r}")
        self.assertGreater(len(requisitos), 0)

    def test_lockfile_existe_e_todo_pinado(self):
        lock = RAIZ / "requirements-lock.txt"
        self.assertTrue(lock.exists(), "requirements-lock.txt ausente")
        requisitos, invalida = _requisitos(lock)
        self.assertIsNone(
            invalida, f"linha sem pin exato (==) no lockfile: {invalida!r}")
        self.assertGreater(len(requisitos), 0)

    def test_lockfile_cobre_os_pins_diretos(self):
        diretos, invalida = _requisitos(RAIZ / "requirements.txt")
        self.assertIsNone(invalida)
        travados, invalida_lock = _requisitos(RAIZ / "requirements-lock.txt")
        self.assertIsNone(invalida_lock)
        for nome, versao in diretos.items():
            with self.subTest(pacote=nome):
                self.assertIn(nome, travados,
                              f"{nome} pinado em requirements.txt "
                              "mas ausente do lockfile")
                self.assertEqual(travados[nome], versao,
                                 f"{nome}: requirements.txt tem {versao} "
                                 f"mas o lockfile tem {travados.get(nome)}")

    def test_nenhum_operador_frouxo(self):
        texto = (RAIZ / "requirements.txt").read_text(encoding="utf-8")
        for linha in texto.splitlines():
            linha = linha.strip()
            if not linha or linha.startswith("#"):
                continue
            self.assertNotRegex(
                linha, r"(>=|~=|>|<|!=)",
                f"operador frouxo em requirements.txt: {linha!r}")


if __name__ == "__main__":
    unittest.main()
