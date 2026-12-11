"""Detecção de ambiente para o boot da aplicação (item 13).

O boot de produção (``inicializar_aplicacao`` no ``main.py``: registro do
webhook do Telegram, retomada de tarefas) só roda fora de teste. A detecção
antiga tratava a simples presença de ``unittest`` em ``sys.modules`` como
teste — mas ``unittest`` é importado transitivamente em produção:
``main.py`` importa ``bot.callbacks_revisao``, que importa
``modules.GoogleDriveManager``, que importa ``googleapiclient.discovery``
→ ``httplib2``/``pyparsing``, e o ``pyparsing`` importa ``unittest``.
Resultado: sob gunicorn/Render o boot nunca rodava, o ``setWebhook`` com
``secret_token`` nunca era chamado e o Telegram recebia 403 ao entregar
updates (o handler exige o header, mas o registro não o tinha).

Aqui, teste é detectado pelo executor, não por import transitivo:
``PYTEST_CURRENT_TEST``, ``pytest``/``_pytest`` carregados, ou ``argv[0]``
de um runner de testes (``pytest`` ou ``python -m unittest``).
"""
import os
import sys


def em_teste(modulos=None, argv=None, environ=None):
    """True apenas quando um runner de testes está executando o processo."""
    modulos = sys.modules if modulos is None else modulos
    argv = sys.argv if argv is None else argv
    environ = os.environ if environ is None else environ
    if environ.get("PYTEST_CURRENT_TEST"):
        return True
    if any(nome in modulos for nome in ("pytest", "_pytest")):
        return True
    argv0 = str(argv[0]) if argv else ""
    base = os.path.basename(argv0)
    if base in {"pytest", "py.test", "pytest.exe", "py.test.exe"}:
        return True
    # ``python -m unittest``: argv[0] aponta para .../unittest/__main__.py
    partes = argv0.replace("\\", "/").split("/")
    return "unittest" in partes


def eh_wsgi_producao(nome_modulo, modulos=None, argv=None, environ=None):
    """Gunicorn (e equivalentes) importam o módulo sem ``__main__``.

    Sem isso o boot de produção só subiria com ``ROBO_INICIAR_NO_IMPORT=1``
    ou ``python main.py`` — e o registro do webhook nunca aconteceria no
    Render.
    """
    modulos = sys.modules if modulos is None else modulos
    environ = os.environ if environ is None else environ
    if em_teste(modulos=modulos, argv=argv, environ=environ):
        return False
    if nome_modulo == "__main__":
        return False
    if "gunicorn" in modulos:
        return True
    servidor = (environ.get("SERVER_SOFTWARE") or "").lower()
    if "gunicorn" in servidor:
        return True
    if environ.get("RENDER"):
        return True
    return any(
        chave.startswith("GUNICORN_") or chave.startswith("RENDER_")
        for chave in environ
    )
