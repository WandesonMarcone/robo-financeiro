"""Sincronização automática das logos do Drive com o catálogo no Neon.

Contexto (item 76, 09/12/2026): a pasta Ícones B3 no Drive é onde as logos
vivem, mas o catálogo ``carteira_api.logo_drive_catalog`` só era alimentado
pelo script manual ``scripts/aquecer_logos_web_carteira.py`` (ticker por
ticker, no máximo 10) e pelo endpoint da PR #151 (sob demanda, quando
alguém abre o ativo). Um arquivo colocado na pasta (ex.: ITUB4.png,
enviado em 07/12/2026) ficava invisível até alguém lembrar de registrar.

Este serviço espelha a pasta no catálogo: arquivos novos entram, arquivos
removidos do Drive saem do catálogo. Não busca no Logo.dev — isso continua
sendo papel do endpoint (``services/logo_service.resolver_logo_raiz``).
A chave do catálogo é a RAIZ B3 da empresa para ações (PETR3/PETR4 -> PETR)
e o ticker cheio para FIIs, ETFs e BDRs, igual ao desenho do item 74 e à
chave que a carteira usa (``raizLogo`` do frontend: só ação usa a raiz).

ETFs e BDRs vivem em subpastas próprias (``ETFs`` e ``BDRs``), criadas sob
demanda pelo backfill de logos. Uma subpasta nova que ainda não existe
não é erro: significa "ainda não há logos dessa classe" e a sincronização
a trata como vazia. Ações e FIIs continuam obrigatórias — a ausência
delas aborta a sincronização, como antes.

Só o catálogo não basta para a logo aparecer: a carteira lê a VIEW
``carteira_api.logos``, que nasce de ``cache_logos_telegram`` (o catálogo
entra nela só como colunas extras) e só serve linhas com ``url_origem``
preenchida. Por isso a sincronização também registra a miniatura pública
de cada logo verificada nesse cache
(``RepositorioLogos.registrar_url_origem``) — o mesmo mecanismo que o
endpoint já usa — e limpa essa URL quando o arquivo sai do Drive. O
``file_id`` do Telegram nunca é tocado: o bot continua resolvendo o envio
pelo fluxo dele.

Regras de segurança:
* a listagem de uma pasta que falha (exceção ou pasta não encontrada)
  aborta a sincronização inteira, sem escrever nada — uma lista vazia por
  erro nunca pode ser confundida com "a pasta esvaziou" e apagar o catálogo;
* linhas antigas por ticker (ex.: PETR4) não são tocadas: só saem as linhas
  cujo ``drive_file_id`` não existe mais em nenhuma das pastas;
* o catálogo é escrito numa única transação (upserts + remoções) — erro no
  banco desfaz tudo. O cache do Telegram é atualizado DEPOIS, num passo
  best-effort: cada registro é um commit próprio e uma falha ali não
  desfaz o catálogo nem derruba a sincronização — o erro vai para o resumo
  e a próxima execução retenta, porque o passo decide pelo estado atual
  do cache, não pelo diff do catálogo.
"""

from __future__ import annotations

import logging
import os
import re

import requests
from sqlalchemy import text

from pipeline_dados.identidade_visual import CANONICO_VISUAL, raiz_ticker
from pipeline_dados.modelos_catalogo import STATUS_LOGO_ATIVO
from pipeline_dados.repositorio_logos import RepositorioLogos

logger = logging.getLogger("robo.logos.sincronizacao")

_EXTENSOES_IMAGEM = (".png", ".jpg", ".jpeg", ".webp", ".gif")
_PADRAO_BASE_ARQUIVO = re.compile(r"^[A-Z0-9]{4,6}$")

_SQL_LER_CATALOGO = (
    "SELECT ticker, drive_file_id, verified_public "
    "FROM carteira_api.logo_drive_catalog"
)

# Mesmo upsert do endpoint (``_registrar_catalogo_raiz`` em
# ``services/logo_service``), espelhado aqui de propósito para o endpoint
# não ser tocado por esta correção.
_SQL_UPSERT_CATALOGO = """
INSERT INTO carteira_api.logo_drive_catalog
    (ticker, drive_file_id, drive_file_name, drive_view_url,
     public_image_url, verified_public)
VALUES (:ticker, :file_id, :nome, :view_url, :public_url, :verificado)
ON CONFLICT (ticker) DO UPDATE SET
    drive_file_id = EXCLUDED.drive_file_id,
    drive_file_name = EXCLUDED.drive_file_name,
    drive_view_url = EXCLUDED.drive_view_url,
    public_image_url = EXCLUDED.public_image_url,
    verified_public = EXCLUDED.verified_public,
    updated_at = NOW()
"""

_SQL_REMOVER_CATALOGO = (
    "DELETE FROM carteira_api.logo_drive_catalog WHERE ticker = :ticker"
)


class SincronizacaoLogosError(Exception):
    """Falha da sincronização; nada foi escrito no catálogo."""


def _base_arquivo(nome):
    """(base normalizada, extensão) de um nome de arquivo."""
    if not nome:
        return "", ""
    base, ext = os.path.splitext(str(nome).strip())
    base = re.sub(r"[^A-Z0-9]", "", base.upper())
    return base, (ext or "").lower()


def chave_catalogo(nome_arquivo, eh_fii=False):
    """Chave do catálogo para um arquivo da pasta de logos.

    Ações: raiz B3 (``ITUB4.png`` -> ``ITUB``; ``PETR.png`` -> ``PETR``).
    FIIs: ticker cheio (``MXRF11.png`` -> ``MXRF11``).
    Devolve ``""`` quando o nome não é uma logo válida (não-imagem, base
    curta/longa demais ou sem letras). A pasta é curada — espera-se que só
    contenha arquivos ``<TICKER>.<ext>``.
    """
    base, ext = _base_arquivo(nome_arquivo)
    if ext not in _EXTENSOES_IMAGEM:
        return ""
    if not _PADRAO_BASE_ARQUIVO.fullmatch(base):
        return ""
    if not re.search(r"[A-Z]", base):
        return ""
    if eh_fii:
        return base
    return raiz_ticker(base)


def _classe_canonica_da_raiz(raiz):
    """Ticker canônico da empresa para uma raiz (``PETR`` -> ``PETR4``)."""
    for canonico in set(CANONICO_VISUAL.values()):
        if raiz_ticker(canonico) == raiz:
            return canonico
    return ""


def _desempatar(grupo, chave, eh_fii):
    """Escolhe um arquivo quando vários caem na mesma chave.

    Ordem: o arquivo cujo nome é exatamente a chave (``<RAIZ>.png``);
    senão, a classe canônica da empresa (``PETR4`` antes de ``PETR3``);
    senão, o primeiro nome em ordem alfabética. Determinístico entre runs.
    """
    exatos = [a for a in grupo if _base_arquivo(a.get("name"))[0] == chave]
    if exatos:
        return sorted(exatos, key=lambda a: str(a.get("name") or ""))[0]
    if not eh_fii:
        canonico = _classe_canonica_da_raiz(chave)
        if canonico:
            da_classe = [
                a for a in grupo if _base_arquivo(a.get("name"))[0] == canonico
            ]
            if da_classe:
                return sorted(da_classe, key=lambda a: str(a.get("name") or ""))[0]
    return sorted(grupo, key=lambda a: str(a.get("name") or ""))[0]


def mapear_arquivos(arquivos, eh_fii=False):
    """Mapeia arquivos do Drive para chaves do catálogo.

    ``arquivos``: lista de dicts com ``id`` e ``name`` (como devolve
    ``GoogleDriveManager.listar_logos_pasta``).
    Devolve ``(mapa, colisoes)``: ``mapa`` é ``{chave: arquivo}`` e
    ``colisoes`` lista os arquivos ignorados porque outra logo já ocupa a
    mesma chave (com o arquivo escolhido para comparação).
    """
    candidatos = {}
    for arquivo in arquivos or []:
        chave = chave_catalogo((arquivo or {}).get("name"), eh_fii=eh_fii)
        if not chave:
            continue
        candidatos.setdefault(chave, []).append(arquivo)
    mapa = {}
    colisoes = []
    for chave in sorted(candidatos):
        grupo = candidatos[chave]
        escolhido = _desempatar(grupo, chave, eh_fii)
        mapa[chave] = escolhido
        for outro in grupo:
            if outro is not escolhido:
                colisoes.append(
                    {
                        "chave": chave,
                        "arquivo": outro,
                        "escolhido": escolhido,
                    }
                )
    return mapa, colisoes


def calcular_diferenca(observado, linhas_catalogo):
    """Diff puro entre o Drive observado e o catálogo atual.

    ``observado``: ``{chave: {"drive_file_id", "drive_file_name",
    "verified_public"}}``. ``linhas_catalogo``: lista de dicts com
    ``ticker``, ``drive_file_id`` e ``verified_public``.
    Devolve ``(para_upsert, para_remover)``:
    * ``para_upsert``: chaves novas ou com ``file_id``/``verified_public``
      diferente do guardado;
    * ``para_remover``: tickers do catálogo cujo ``file_id`` não existe mais
      no Drive e que não estão sendo atualizados (arquivo trocado atualiza
      a linha, não a remove). Linhas antigas por ticker (ex.: PETR4)
      sobrevivem enquanto o arquivo existir no Drive — a remoção é por
      ``file_id``, não por chave.
    """
    ids_drive = {
        str(v.get("drive_file_id") or "")
        for v in (observado or {}).values()
        if v.get("drive_file_id")
    }
    por_ticker = {
        str(linha.get("ticker") or ""): linha for linha in linhas_catalogo or []
    }
    para_upsert = []
    for chave in sorted(observado or {}):
        obs = observado[chave]
        atual = por_ticker.get(chave)
        if atual is None:
            para_upsert.append(chave)
        elif (
            str(atual.get("drive_file_id") or "")
            != str(obs.get("drive_file_id") or "")
            or bool(atual.get("verified_public"))
            != bool(obs.get("verified_public"))
        ):
            para_upsert.append(chave)
    para_remover = sorted(
        ticker
        for ticker, linha in por_ticker.items()
        if ticker not in set(para_upsert)
        and str(linha.get("drive_file_id") or "") not in ids_drive
    )
    return para_upsert, para_remover


def _url_miniatura_drive(file_id):
    """URL navegável da miniatura do Drive (só carrega se pública)."""
    return f"https://drive.google.com/thumbnail?id={file_id}&sz=w200"


def _miniatura_publica(file_id, timeout=3):
    """True se a miniatura do Drive carrega sem autenticação."""
    if not file_id:
        return False
    try:
        resposta = requests.head(
            _url_miniatura_drive(file_id),
            timeout=timeout,
            allow_redirects=True,
        )
        return resposta.status_code == 200
    except requests.RequestException:
        return False
    except Exception:
        return False


def _garantir_miniatura_publica(gerente_drive, file_id):
    """True se a miniatura é pública (tornando o arquivo público se preciso).

    Mesmo comportamento do endpoint: sem miniatura pública a carteira não
    exibe a logo. Falha aqui não aborta a sincronização — a linha entra com
    ``verified_public=False`` e o endpoint tenta de novo na próxima abertura.
    """
    if _miniatura_publica(file_id):
        return True
    try:
        tornou = bool(gerente_drive.tornar_logo_publica(file_id))
    except Exception:
        logger.warning(
            "Não foi possível tornar pública a logo %s",
            file_id,
            exc_info=True,
        )
        return False
    if not tornou:
        return False
    return _miniatura_publica(file_id)


def _url_visualizacao_drive(file_id):
    return f"https://drive.google.com/file/d/{file_id}/view?usp=drivesdk"


def _sincronizar_cache_logos(session_factory, observado, para_remover,
                             linhas_catalogo, dry_run=False):
    """Espelha as URLs públicas no cache do Telegram (best-effort).

    ``observado``: chaves vistas no Drive com ``drive_file_id`` e
    ``verified_public``. ``para_remover``: tickers que saíram do catálogo.
    ``linhas_catalogo``: linhas lidas do catálogo (para achar o
    ``file_id`` de cada remoção).

    Só registra a URL da miniatura quando ela é pública
    (``verified_public``) e diferente da guardada — assim a segunda
    execução não reescreve nada e uma falha aqui é retentada na próxima,
    porque o passo decide pelo estado atual do cache, não pelo diff do
    catálogo. Na remoção, só limpa a URL quando ela é a miniatura do
    arquivo removido; uma URL de outra origem (ex.: Logo.dev) nunca é
    apagada. Falha no cache não derruba a sincronização: o erro vai para
    ``erros`` no resumo. Devolve ``(cache_atualizado, cache_limpo,
    erros)``.
    """
    cache_atualizado = []
    cache_limpo = []
    erros = []
    try:
        repositorio = RepositorioLogos(session_factory)
    except Exception as exc:
        erros.append(f"cache de logos indisponível: {exc}")
        return cache_atualizado, cache_limpo, erros
    for chave in sorted(observado or {}):
        obs = observado[chave]
        if not obs.get("verified_public"):
            continue
        public_url = _url_miniatura_drive(obs["drive_file_id"])
        try:
            registro = repositorio.obter_registro(chave)
        except Exception as exc:
            erros.append(
                f"não foi possível ler o cache da logo {chave}: {exc}"
            )
            continue
        if (
            registro is not None
            and (registro.url_origem or "") == public_url
            and registro.status == STATUS_LOGO_ATIVO
        ):
            continue
        if dry_run:
            cache_atualizado.append(chave)
            continue
        try:
            repositorio.registrar_url_origem(chave, public_url)
            cache_atualizado.append(chave)
        except Exception as exc:
            erros.append(
                f"não foi possível registrar a URL da logo {chave} "
                f"no cache: {exc}"
            )
    por_ticker = {
        str(linha.get("ticker") or ""): linha
        for linha in linhas_catalogo or []
    }
    for ticker in para_remover or []:
        linha = por_ticker.get(ticker) or {}
        file_id = str(linha.get("drive_file_id") or "")
        somente_url = _url_miniatura_drive(file_id) if file_id else None
        if dry_run:
            try:
                registro = repositorio.obter_registro(ticker)
            except Exception as exc:
                erros.append(
                    f"não foi possível ler o cache da logo {ticker}: {exc}"
                )
                continue
            if (
                registro is not None
                and somente_url
                and (registro.url_origem or "") == somente_url
            ):
                cache_limpo.append(ticker)
            continue
        try:
            if repositorio.limpar_url_origem(ticker, somente_url=somente_url):
                cache_limpo.append(ticker)
        except Exception as exc:
            erros.append(
                f"não foi possível limpar a URL da logo {ticker} "
                f"no cache: {exc}"
            )
    return cache_atualizado, cache_limpo, erros


def _listar_pasta_opcional(gerente_drive, tipo):
    """Lista uma subpasta nova (ETFs/BDRs); pasta ausente = vazia.

    As pastas ETFs e BDRs só passam a existir quando o backfill grava a
    primeira logo da classe. A ausência delas significa "ainda não há logos
    dessa classe", não um erro — diferente de Ações/FIIs, que precisam
    existir (a ausência delas aborta a sincronização). Qualquer outro erro
    de listagem continua abortando: só ``ValueError`` ("subpasta não
    encontrada") vira lista vazia.
    """
    try:
        return gerente_drive.listar_logos_pasta(tipo)
    except ValueError:
        return []


def sincronizar_logos(gerente_drive, session_factory, dry_run=False):
    """Sincroniza as pastas Ações, FIIs, ETFs e BDRs com o catálogo.

    Devolve o resumo. Em ``dry_run`` nada é escrito: o resumo mostra o que
    mudaria. Levanta ``SincronizacaoLogosError`` em falha de listagem ou
    de banco — nesse caso nada foi escrito.
    """
    try:
        arquivos_acoes = gerente_drive.listar_logos_pasta("acao")
        arquivos_fiis = gerente_drive.listar_logos_pasta("fii")
    except Exception as exc:
        raise SincronizacaoLogosError(
            f"falha ao listar pastas de logos no Drive: {exc}"
        ) from exc
    arquivos_etfs = _listar_pasta_opcional(gerente_drive, "etf")
    arquivos_bdrs = _listar_pasta_opcional(gerente_drive, "bdr")

    mapa_acoes, colisoes_acoes = mapear_arquivos(arquivos_acoes, eh_fii=False)
    mapa_fiis, colisoes_fiis = mapear_arquivos(arquivos_fiis, eh_fii=True)
    mapa_etfs, colisoes_etfs = mapear_arquivos(arquivos_etfs, eh_fii=True)
    mapa_bdrs, colisoes_bdrs = mapear_arquivos(arquivos_bdrs, eh_fii=True)
    mapa = dict(mapa_acoes)
    mapa.update(mapa_fiis)
    mapa.update(mapa_etfs)
    mapa.update(mapa_bdrs)
    colisoes = (
        list(colisoes_acoes)
        + list(colisoes_fiis)
        + list(colisoes_etfs)
        + list(colisoes_bdrs)
    )

    observado = {}
    for chave in sorted(mapa):
        arquivo = mapa[chave]
        file_id = str(arquivo.get("id") or "")
        if not file_id:
            continue
        verificado = _garantir_miniatura_publica(gerente_drive, file_id)
        observado[chave] = {
            "drive_file_id": file_id,
            "drive_file_name": str(arquivo.get("name") or f"{chave}.png"),
            "verified_public": verificado,
        }

    try:
        with session_factory() as sessao:
            linhas = [
                dict(linha)
                for linha in sessao.execute(text(_SQL_LER_CATALOGO))
                .mappings()
                .all()
            ]
            para_upsert, para_remover = calcular_diferenca(observado, linhas)
            existentes = {str(linha.get("ticker") or "") for linha in linhas}
            resumo = {
                "adicionados": [c for c in para_upsert if c not in existentes],
                "atualizados": [c for c in para_upsert if c in existentes],
                "removidos": list(para_remover),
                "inalterados": len(observado) - len(para_upsert),
                "colisoes": [
                    {
                        "chave": c["chave"],
                        "arquivo": (c["arquivo"] or {}).get("name"),
                        "escolhido": (c["escolhido"] or {}).get("name"),
                    }
                    for c in colisoes
                ],
                "erros": [],
            }
            if not dry_run:
                for chave in para_upsert:
                    obs = observado[chave]
                    sessao.execute(
                        text(_SQL_UPSERT_CATALOGO),
                        {
                            "ticker": chave,
                            "file_id": obs["drive_file_id"],
                            "nome": obs["drive_file_name"],
                            "view_url": _url_visualizacao_drive(obs["drive_file_id"]),
                            "public_url": (
                                _url_miniatura_drive(obs["drive_file_id"])
                                if obs["verified_public"]
                                else None
                            ),
                            "verificado": bool(obs["verified_public"]),
                        },
                    )
                for ticker in para_remover:
                    sessao.execute(
                        text(_SQL_REMOVER_CATALOGO),
                        {"ticker": ticker},
                    )
                sessao.commit()
    except SincronizacaoLogosError:
        raise
    except Exception as exc:
        raise SincronizacaoLogosError(
            f"falha ao escrever no catálogo de logos: {exc}"
        ) from exc
    # O catálogo foi escrito (ou seria, em dry_run); o cache é best-effort
    # e se recupera sozinho na próxima execução.
    cache_atualizado, cache_limpo, erros_cache = _sincronizar_cache_logos(
        session_factory, observado, para_remover, linhas, dry_run=dry_run
    )
    resumo["cache_atualizado"] = cache_atualizado
    resumo["cache_limpo"] = cache_limpo
    resumo["erros"] = list(resumo.get("erros") or []) + erros_cache
    return resumo
