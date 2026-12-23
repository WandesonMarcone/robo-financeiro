"""Backfill das logos de todos os ativos do sistema (item 76, 09/12/2026).

O endpoint do robô (``services/logo_service.resolver_logo_raiz``) resolve a
logo sob demanda quando alguém abre o ativo, mas ele não está no ar no
Render (404 em 09/12/2026) e só cobre ações. Este backfill busca as logos
de TODAS as classes de uma vez — 107 raízes de ações, 35 FIIs, 62 ETFs e
58 BDRs — direto da CDN do Logo.dev, salva no Drive (Ícones B3) e deixa a
sincronização horária registrar tudo no catálogo e no cache.

Fluxo por ativo:
1. pula quem já tem logo verificada no catálogo (idempotente);
2. baixa da CDN do Logo.dev pelo ticker negociado (ação: ticker canônico
   da raiz, ex.: PETR4.SA; FII/ETF/BDR: ticker cheio, ex.: MXRF11.SA);
3. primeira tentativa com ``fallback=404`` (formato exato do endpoint):
   200 é logo real; qualquer outra coisa tenta o monograma (URL sem o
   parâmetro ``fallback``, que é o padrão do Logo.dev);
4. salva no Drive como ``<RAIZ>.png`` (ações) ou ``<TICKER>.png``
   (FIIs/ETFs/BDRs), na subpasta certa — ETFs e BDRs têm subpastas
   próprias (``ETFs`` e ``BDRs``), com a chave do catálogo igual à que a
   carteira usa para essas classes (ticker cheio, como em
   ``raizLogo`` do frontend: só ação usa a raiz);
5. no fim, roda a sincronização (``services.sincronizacao_logos``) para
   registrar as logos novas no catálogo e no cache — é ela que garante a
   miniatura pública e o espelho no ``cache_logos_telegram``.

Token do Logo.dev: lido dentro da execução a partir da variável de
ambiente ``LOGO_DEV_TOKEN`` (chave publicável ``pk_``, guardada como
segredo do repositório), com fallback para uma URL Logo.dev já existente
no Neon (``cache_logos_telegram.url_origem``). O token guardado no Neon
é a chave ``sk_`` do bot e o CDN do Logo.dev o rejeita com HTTP 401
(run real de 09/12/2026: ABCB, ABEV e ALOS falharam), por isso ele é só
fallback — o segredo do ambiente vence sempre que existir. Qualquer
token é usado só dentro desta execução, no servidor, para baixar as
imagens — nunca aparece em log, resumo ou erro (as URLs são registradas
sem a querystring) e nunca é gravado no Drive, no catálogo ou no cache
(esses guardam só a URL pública do Drive). Ao cobrir cada ativo, o
backfill substitui a URL Logo.dev do cache pela URL do Drive, então a
chave deixa de ser servida à carteira.

Sem Brand API: só a CDN (500 mil requisições/mês no plano gratuito; o
backfill faz no máximo 2 por ativo). Uso:
    python -m scripts.backfill_logos [--classe acao|fii|etf|bdr|todas]
        [--limite N] [--dry-run]
"""

from __future__ import annotations

import logging
import os
import re
from urllib.parse import parse_qs, urlparse

import requests
from sqlalchemy import text

from services.sincronizacao_logos import sincronizar_logos

logger = logging.getLogger("robo.logos.backfill")

CLASSES = ("acao", "fii", "etf", "bdr")
_TIMEOUT_LOGO_DEV = 10

_SQL_TICKERS_ACOES = "SELECT ticker FROM ativos WHERE tipo = 'ACAO'"
_SQL_TICKERS_FIIS = "SELECT ticker FROM ativos WHERE tipo = 'FII'"
_SQL_TICKERS_INTERNACIONAIS = (
    "SELECT ticker, tipo FROM instrumentos_internacionais "
    "WHERE tipo IN ('ETF', 'BDR')"
)
_SQL_TOKEN_NEON = (
    "SELECT url_origem FROM cache_logos_telegram "
    "WHERE url_origem LIKE '%img.logo.dev%' LIMIT 1"
)
_SQL_CATALOGO_VERIFICADO = (
    "SELECT ticker FROM carteira_api.logo_drive_catalog "
    "WHERE verified_public IS TRUE"
)

_PADRAO_CHAVE = re.compile(r"^[A-Z0-9]{4,6}$")
_PNG_ASSINATURA = b"\x89PNG\r\n\x1a\n"
_JPEG_ASSINATURA = b"\xff\xd8\xff"
_WEBP_RIFF = b"RIFF"
_WEBP_WEBP = b"WEBP"
_GIF_ASSINATURA = b"GIF8"

_HEADERS_LOGO_DEV = {"User-Agent": "robo-financeiro/backfill-logos"}


class BackfillLogosError(Exception):
    """Falha prévia do backfill (token, universo ou catálogo)."""


def normalizar_ticker(ticker):
    """Normaliza o ticker para comparação (A-Z e 0-9, maiúsculo)."""
    if ticker is None:
        return ""
    return re.sub(r"[^A-Z0-9]", "", str(ticker).strip().upper())


def chave_logo(classe, ticker):
    """Chave do catálogo para o ativo: raiz para ação, ticker cheio no resto.

    Igual à chave que a carteira usa (``raizLogo`` do frontend): só ação
    compartilha a logo entre classes (PETR3/PETR4 -> PETR). FIIs, ETFs e
    BDRs usam o ticker cheio.
    """
    normalizado = normalizar_ticker(ticker)
    if not normalizado:
        return ""
    if str(classe or "").strip().lower() == "acao":
        return normalizado[:4]
    return normalizado


def escolher_representante(tickers):
    """Ticker canônico para baixar a logo de uma raiz: prefere classe 4.

    O Logo.dev precisa de um ticker negociado (PETR4.SA); a raiz (PETR.SA)
    pode não resolver lá. Ordem: qualquer ticker terminado em 4, depois em
    3, depois o primeiro em ordem alfabética.
    """
    ordenados = sorted({normalizar_ticker(t) for t in tickers or []} - {""})
    if not ordenados:
        return ""
    for sufixo in ("4", "3"):
        for ticker in ordenados:
            if ticker.endswith(sufixo):
                return ticker
    return ordenados[0]


def url_logo_dev(ticker_download, token, monograma=False):
    """URL da CDN do Logo.dev no formato exato do endpoint do robô.

    Real: ``/ticker/{TICKER}.SA?token=...&size=200&format=png&fallback=404``.
    Monograma: a mesma URL sem o parâmetro ``fallback`` (o padrão do
    Logo.dev devolve um monograma quando não há logo). O monograma é um
    desvio deliberado do endpoint — que prefere "sem logo, null" — porque
    o objetivo do backfill é um arquivo para cada ativo, inclusive FIIs e
    ETFs, que não têm marca.
    """
    base = (
        f"https://img.logo.dev/ticker/{ticker_download}.SA"
        f"?token={token}&size=200&format=png"
    )
    return base if monograma else base + "&fallback=404"


def url_sem_token(url):
    """Remove a querystring (token) antes de qualquer log."""
    if not url:
        return ""
    return str(url).split("?", 1)[0]


def extrair_token_url_logo_dev(url):
    """Extrai o token de uma URL Logo.dev; None quando inválida.

    Aceita qualquer token não vazio: o token guardado no Neon é a chave
    ``sk_`` do bot, usada só dentro desta execução, no servidor, para
    baixar a imagem — nunca em log, resumo ou dado gravado.
    """
    texto = str(url or "")
    if "img.logo.dev" not in texto:
        return None
    try:
        valores = parse_qs(urlparse(texto).query).get("token") or []
    except Exception:
        return None
    token = (valores[0] if valores else "").strip()
    return token or None


def resolver_token(session_factory):
    """Token do Logo.dev: primeiro do ambiente, depois do Neon.

    A variável ``LOGO_DEV_TOKEN`` guarda a chave publicável (``pk_``) do
    Logo.dev; ela vence sempre. O Neon guarda URLs Logo.dev no
    ``cache_logos_telegram`` (registradas pelo bot), e o token delas é
    usado só como fallback — ele é a chave ``sk_`` do bot, que o CDN
    rejeita com HTTP 401. O valor nunca é registrado em log.
    """
    token = (os.environ.get("LOGO_DEV_TOKEN") or "").strip()
    if token:
        return token
    try:
        linhas = _consultar(session_factory, _SQL_TOKEN_NEON)
    except Exception:
        logger.debug("Não foi possível ler o token do Logo.dev no Neon")
        linhas = []
    for linha in linhas or []:
        token = extrair_token_url_logo_dev((linha or {}).get("url_origem"))
        if token:
            return token
    return None


def _consultar(session_factory, sql, params=None):
    with session_factory() as sessao:
        return [
            dict(linha)
            for linha in sessao.execute(text(sql), params or {})
            .mappings()
            .all()
        ]


def carregar_universo(session_factory, classes=CLASSES):
    """Universo do backfill: {classe: [(chave, ticker_download)]}.

    Ações: uma entrada por raiz (``LEFT(ticker, 4)``), com o ticker
    representativo para o download. FIIs/ETFs/BDRs: uma entrada por ticker
    cheio. Devolve também os inválidos [(classe, ticker, motivo)].
    """
    universo = {}
    invalidos = []
    classes = [str(c or "").strip().lower() for c in classes or []]
    if "acao" in classes:
        linhas = _consultar(session_factory, _SQL_TICKERS_ACOES)
        grupos = {}
        for linha in linhas or []:
            ticker = normalizar_ticker((linha or {}).get("ticker"))
            if not ticker:
                continue
            grupos.setdefault(ticker[:4], []).append(ticker)
        entradas = []
        for raiz in sorted(grupos):
            if not _PADRAO_CHAVE.fullmatch(raiz):
                invalidos.append(("acao", raiz, "raiz inválida"))
                continue
            entradas.append((raiz, escolher_representante(grupos[raiz])))
        universo["acao"] = entradas
    if "fii" in classes:
        linhas = _consultar(session_factory, _SQL_TICKERS_FIIS)
        entradas = []
        for linha in linhas or []:
            ticker = normalizar_ticker((linha or {}).get("ticker"))
            if not ticker:
                continue
            if not _PADRAO_CHAVE.fullmatch(ticker):
                invalidos.append(("fii", ticker, "ticker inválido"))
                continue
            entradas.append((ticker, ticker))
        universo["fii"] = sorted(entradas)
    if "etf" in classes or "bdr" in classes:
        linhas = _consultar(session_factory, _SQL_TICKERS_INTERNACIONAIS)
        por_classe = {"etf": [], "bdr": []}
        for linha in linhas or []:
            classe = str((linha or {}).get("tipo") or "").strip().lower()
            if classe not in por_classe:
                continue
            ticker = normalizar_ticker((linha or {}).get("ticker"))
            if not ticker:
                continue
            if not _PADRAO_CHAVE.fullmatch(ticker):
                invalidos.append((classe, ticker, "ticker inválido"))
                continue
            por_classe[classe].append((ticker, ticker))
        for classe in ("etf", "bdr"):
            if classe in classes:
                universo[classe] = sorted(set(por_classe[classe]))
    return universo, invalidos


def carregar_catalogo_verificado(session_factory):
    """Chaves do catálogo com logo verificada (``verified_public``)."""
    linhas = _consultar(session_factory, _SQL_CATALOGO_VERIFICADO)
    return {
        normalizar_ticker((linha or {}).get("ticker"))
        for linha in linhas or []
    } - {""}


def _mime_imagem(conteudo, content_type=""):
    if not conteudo or len(conteudo) < 12:
        return None
    if conteudo.startswith(_PNG_ASSINATURA):
        return "image/png"
    if conteudo.startswith(_JPEG_ASSINATURA):
        return "image/jpeg"
    if conteudo.startswith(_WEBP_RIFF) and conteudo[8:12] == _WEBP_WEBP:
        return "image/webp"
    if conteudo.startswith(_GIF_ASSINATURA):
        return "image/gif"
    tipo = (content_type or "").split(";", 1)[0].strip().lower()
    if tipo.startswith("image/") and tipo != "image/svg+xml":
        return tipo
    return None


def baixar_logo(url, get=requests.get):
    """Baixa uma imagem da CDN; devolve (conteúdo, mime, status ou motivo).

    A URL nunca é registrada com a querystring (token).
    """
    try:
        resposta = get(
            url,
            headers=_HEADERS_LOGO_DEV,
            timeout=_TIMEOUT_LOGO_DEV,
            allow_redirects=True,
        )
    except requests.RequestException:
        logger.debug("Logo.dev indisponível (rede): %s", url_sem_token(url))
        return None, None, "rede indisponível"
    except Exception:
        logger.debug("Falha inesperada no Logo.dev", exc_info=True)
        return None, None, "falha inesperada"
    status = getattr(resposta, "status_code", None)
    if status != 200:
        logger.debug(
            "Logo.dev HTTP %s para %s", status, url_sem_token(url)
        )
        return None, None, f"Logo.dev HTTP {status}"
    conteudo = getattr(resposta, "content", None) or b""
    headers = getattr(resposta, "headers", None) or {}
    mime = _mime_imagem(conteudo, headers.get("Content-Type", ""))
    if not mime:
        return None, None, "conteúdo não-imagem"
    return conteudo, mime, status


def _resumo_classe_vazio(total=0):
    return {
        "total": total,
        "pulados": 0,
        "buscados": 0,
        "reais": 0,
        "monogramas": 0,
        "falhados": 0,
        "falhas": [],
    }


def executar_backfill(
    gerente_drive,
    session_factory,
    classes=CLASSES,
    limite=None,
    dry_run=False,
    baixar=None,
    alternativa_fii=None,
):
    """Busca as logos de todas as classes e salva no Drive.

    ``limite`` corta o universo (na ordem acao, fii, etf, bdr) — útil para
    testar com poucos ativos. Em ``dry_run`` nada é baixado nem gravado:
    o resumo mostra o que seria feito (``buscados`` significa "a buscar").
    No fim (fora do dry-run), roda a sincronização para registrar as logos
    novas no catálogo e no cache; se ela falhar, o erro vai para ``erros``
    e a próxima sincronização horária registra os arquivos mesmo assim.
    """
    from services.logos_fiis import alternativa, validar
    alternativa_fii = alternativa_fii or alternativa
    baixar = baixar or baixar_logo
    resumo = {
        "ok": True,
        "dry_run": bool(dry_run),
        "classes": {},
        "totais": _resumo_classe_vazio(),
        "sincronizacao": None,
        "erros": [],
    }
    token = resolver_token(session_factory)
    if not token and tuple(classes) != ("fii",):
        resumo["ok"] = False
        resumo["erros"].append(
            "token do Logo.dev indisponível: LOGO_DEV_TOKEN ausente ou "
            "inválido e nenhuma URL Logo.dev no cache_logos_telegram."
        )
        return resumo
    try:
        universo, invalidos = carregar_universo(session_factory, classes)
    except Exception as exc:
        resumo["ok"] = False
        resumo["erros"].append(f"não foi possível ler o universo: {exc}")
        return resumo
    try:
        verificados = carregar_catalogo_verificado(session_factory)
    except Exception as exc:
        resumo["ok"] = False
        resumo["erros"].append(
            f"não foi possível ler o catálogo de logos: {exc}"
        )
        return resumo

    restantes = limite if limite is not None else None
    for classe in CLASSES:
        if classe not in universo:
            continue
        entradas = universo[classe]
        if restantes is not None:
            entradas = entradas[: max(restantes, 0)]
            restantes -= len(entradas)
        resumo_classe = _resumo_classe_vazio(
            total=len(entradas)
            + len([1 for (c, _t, _m) in invalidos if c == classe])
        )
        for chave, ticker_download in entradas:
            if chave in verificados:
                resumo_classe["pulados"] += 1
                continue
            if dry_run:
                resumo_classe["buscados"] += 1
                continue
            if classe == "fii" and hasattr(gerente_drive, "buscar_logo_catalogo"):
                try:
                    if gerente_drive.buscar_logo_catalogo(chave, "fii"):
                        resumo_classe["pulados"] += 1
                        continue
                except Exception:
                    resumo_classe["falhados"] += 1
                    resumo_classe["falhas"].append({"chave": chave, "motivo": "Drive indisponível"})
                    continue
            conteudo, mime, status = (baixar(url_logo_dev(ticker_download, token))
                                      if token else (None, None, "sem token"))
            origem = "real"
            if classe == "fii":
                if conteudo:
                    conteudo = validar(conteudo)
                    if not conteudo:
                        status = "imagem inválida"
                if not conteudo:
                    conteudo, origem = alternativa_fii(chave, token)
                mime = "image/png"
            elif conteudo is None:
                conteudo, mime, status = baixar(
                    url_logo_dev(ticker_download, token, monograma=True)
                )
                origem = "monograma"
            if conteudo is None:
                resumo_classe["falhados"] += 1
                resumo_classe["falhas"].append(
                    {"chave": chave, "motivo": str(status)}
                )
                continue
            try:
                salvo = gerente_drive.salvar_logo_catalogo(
                    chave, conteudo, tipo=classe, mime_type=mime
                )
            except Exception as exc:
                resumo_classe["falhados"] += 1
                resumo_classe["falhas"].append(
                    {"chave": chave, "motivo": f"falha ao salvar no Drive: {exc}"}
                )
                continue
            if not salvo:
                resumo_classe["falhados"] += 1
                resumo_classe["falhas"].append(
                    {"chave": chave, "motivo": "não foi possível salvar no Drive"}
                )
                continue
            resumo_classe["buscados"] += 1
            if classe == "fii":
                resumo_classe.setdefault("origens", {})[chave] = "logo_dev" if origem == "real" else origem
            if origem == "gestora":
                resumo_classe["gestoras"] = resumo_classe.get("gestoras", 0) + 1
            else:
                resumo_classe["monogramas" if origem == "monograma" else "reais"] += 1
        for ticker_invalido, motivo in [
            (ticker, motivo)
            for (classe_invalida, ticker, motivo) in invalidos
            if classe_invalida == classe
        ]:
            resumo_classe["falhados"] += 1
            resumo_classe["falhas"].append(
                {"chave": ticker_invalido, "motivo": motivo}
            )
        resumo["classes"][classe] = resumo_classe
        for campo in ("total", "pulados", "buscados", "reais", "monogramas", "falhados"):
            resumo["totais"][campo] += resumo_classe[campo]
        resumo["totais"]["falhas"].extend(resumo_classe["falhas"])

    if not dry_run:
        try:
            resumo["sincronizacao"] = sincronizar_logos(
                gerente_drive, session_factory
            )
        except Exception as exc:
            resumo["erros"].append(
                "sincronização final falhou (os arquivos estão no Drive; "
                f"a próxima sincronização horária registra tudo): {exc}"
            )
            resumo["sincronizacao"] = {"ok": False, "erro": str(exc)}
    return resumo
