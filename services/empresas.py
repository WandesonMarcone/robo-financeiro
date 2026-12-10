"""Vínculo ticker <-> empresa (modelo por empresa).

O CNPJ é a chave da empresa: ON e PN da mesma emissora têm o mesmo CNPJ.
Toda vez que um ticker entra no sistema, ele é vinculado à empresa pelo
CNPJ (find-or-create); quando o CNPJ ainda não é conhecido, o vínculo é
provisório pela raiz de 4 letras do ticker (que está no próprio ticker e
não precisa de consulta externa). Quando o CNPJ chega (sync CVM semanal
ou backfill), o vínculo é confirmado pelo CNPJ.

Fluxo de captura do CNPJ para uma ação nova (consolidado)
---------------------------------------------------------
Decisão do usuário (10/12/2026): Plano A -> Plano B automático ->
contenção pela raiz. O ticker nunca fica no limbo.

1. A ação é descoberta (auto-add do Radar, garimpo da noturna,
   importar 02:00, Oportunidades ou adição manual) e entra em
   ``ativos``.
2. Plano A — buscar a empresa DENTRO do sistema, nesta ordem:
   (a) o cadastro ``cadastro_cnpj_acoes`` (consulta local no banco,
   alimentado pelo sync CVM semanal);
   (b) o ticker irmão com a mesma raiz de 4 letras que já esteja no
   sistema (o irmão já tem o CNPJ da empresa).
   Se achar, vincula a empresa pelo CNPJ na hora.
3. Plano B — busca isolada AUTOMÁTICA, sem intervenção manual: se o
   Plano A não achou, dispara-se uma busca isolada pelo CNPJ desse
   ticker na fonte oficial CVM (o FCA — Formulário Cadastral —, o
   mesmo arquivo que o sync semanal já baixa: ``baixar_dataframes``
   + ``extrair_cadastro``, filtrado para um só ticker). O ZIP da FCA
   do ano corrente tem ~360 KB, então uma busca por ticker novo é
   barata — e empresas realmente novas são raras (a maioria dos
   tickers novos é irmão de empresa já acompanhada). Por isso a busca
   isolada foi preferida a expandir o sync CVM para todo o registro
   da B3 (desproporcional para a demanda). Se achar, cria/vincula a
   empresa pelo CNPJ na hora.
4. Contenção — vínculo provisório pela raiz: se até a busca isolada
   falhar, o ticker é vinculado pela raiz de 4 letras imediatamente
   (a empresa já existe se um irmão a criou; senão cria-se uma
   provisória). Quando o CNPJ chegar (sync CVM semanal ou backfill),
   o vínculo é confirmado pelo CNPJ
   (``confirmar_empresa_por_cnpj``). Se houver divergência entre raiz
   e CNPJ, registra-se em log para revisão humana em vez de duplicar
   a empresa.

Fontes avaliadas para a busca isolada (10/12/2026):
* FCA da CVM (dados abertos, ``dados.cvm.gov.br``) — USADA: é a fonte
  oficial, o mesmo arquivo que o sync já consome, sem dependência
  nova e com download pequeno (~360 KB/ano).
* API Rigorum ``GET /v1/companies?ticker=`` — NÃO VERIFICADA: não foi
  encontrada documentação nem endereço base acessível; não entra no
  código para não depender de URL não confirmada.
* Página do ticker no Fundamentus — NÃO VIÁVEL para CNPJ: a página
  de detalhes (``detalhes.php?papel=``) não traz o campo CNPJ.
* Brapi — NÃO é fonte de CNPJ: a lista não o devolve.

O Brapi NÃO é fonte de CNPJ: a lista do Brapi não devolve CNPJ. As
fontes oficiais são o cadastro (alimentado pelo sync CVM), o sync CVM
semanal e a busca isolada na FCA; o irmão pela raiz é a contenção
local. Para FIIs a busca isolada não se aplica (o FCA é o registro de
companhias abertas; FIIs têm cadastro próprio em
``cadastro_cnpj_fiis``) — FIIs usam Plano A + raiz.

Regras (anti-limbo):
* o ticker nunca fica bloqueado por falta de CNPJ: preço, variação e
  alerta continuam valendo sem vínculo; só herdar os dados da empresa
  (documentos, fundamentos, nome/setor) depende do vínculo — e com o
  fallback pela raiz isso já vem na hora na maioria dos casos;
* se o CNPJ não for resolvível na hora, o ticker é vinculado pela raiz
  imediatamente (a empresa já existe se um irmão a criou);
* se houver divergência entre raiz e CNPJ (a raiz aponta para uma empresa
  e o CNPJ para outra, ambas com CNPJ real), registra-se em log para
  revisão humana em vez de duplicar a empresa ou apagar o vínculo.
  Uma empresa provisória (sem CNPJ) não é divergência: ela é o
  placeholder da empresa real e o vínculo é confirmado por merge.

Valor de mercado e quantidade de acionistas (dados da EMPRESA)
--------------------------------------------------------------
* Valor total da empresa (``empresas.valor_mercado_total``): fica UMA
  vez na empresa e é a SOMA do valor de cada classe (ON + PN + units),
  cada classe valendo preço × ações daquela classe
  (``valor_mercado_classe`` / ``valor_mercado_total``). Cada ticker
  guarda só o valor da sua classe e herda o total para exibição: PETR3
  mostra o valor da classe ON + o total da Petrobras; PETR4 mostra o
  valor da classe PN + o mesmo total. As métricas por ticker (P/L,
  P/VP, DY) continuam por ticker, usando o preço do ticker.
  Hoje o sistema grava o MESMO total duplicado em PETR3 e PETR4 porque
  a fonte (Brapi ``market_cap`` e Yahoo ``marketCap``) já reporta o
  total da companhia por ticker — nunca some os dois, dobraria a
  empresa. A migração 0039 preenche o total com o valor que já existe
  (MAX por empresa no catálogo).
  Verificado em 10/12/2026 no Fundamentus: PETR3 e PETR4 mostram o
  MESMO "Nro. Ações" (12.888.700.000) — é o total da empresa, não por
  classe. E o "Valor de mercado" do Fundamentus difere só porque o
  preço difere (PETR3 R$ 600,099 bi = 46,56 × 12.888.700.000; PETR4
  R$ 530,758 bi = 41,18 × 12.888.700.000) — é preço do ticker × total
  de ações, não o valor real da classe nem o total verdadeiro da
  empresa (somar os dois daria R$ 1,13 tri, o dobro da conta). O total
  verdadeiro é (preço ON × ações ON) + (preço PN × ações PN). O total
  de ações fica UMA vez na empresa (``empresas.qtd_acoes_total``).
  FOLLOW-UP (fora desta PR, por decisão do usuário): a separação por
  classe (quantas ON e quantas PN) e o cálculo do total como soma das
  classes. A quantidade por classe está na estrutura de capital da CVM
  (ITR/DFP, "Composição do Capital Social", ou Formulário de
  Referência) — o sistema já baixa esses documentos, mas extrair esse
  número é uma extração nova. Sem ela, o total da empresa continua
  sendo o número do Fundamentus/Brapi, não a soma real das classes.
* Quantidade de acionistas (``empresas.qtd_acionistas``): é dado da
  EMPRESA, não do ticker — grava-se uma vez na empresa e todos os
  tickers herdam. NUNCA some por ticker: um mesmo acionista pode ter
  ON e PN, então somar duplicaria. Se alguma fonte trouxer o número
  por classe, prefira o total que a fonte reporta no nível da
  companhia. Hoje NENHUMA fonte do sistema traz esse número (não há
  campo nem coleta) — a coluna existe para a primeira captura futura,
  sem dado inventado no backfill.

Isolamento: cada operação roda dentro de um SAVEPOINT (``begin_nested``).
Se ela falhar (ex.: a tabela ``empresas`` ainda não existe, ou um INSERT
violar uma restrição), só o savepoint é desfeito — a transação de quem
chamou (ex.: o UPDATE de CNPJ que acabou de acontecer) sobrevive. Um
rollback total aqui desfaria o trabalho do chamador, por isso ele nunca
é usado. Tudo é idempotente e nunca levanta exceção: no pior caso o
ticker entra sem vínculo e o sync semanal resolve depois. As funções
usam SQL cru (``text()``) para não depender dos modelos ORM e funcionarem
com a sessão que o chamador já tem.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime

from sqlalchemy import text

logger = logging.getLogger(__name__)

FONTE_VINCULO_RADAR = "RADAR_AUTO_ADD"
FONTE_VINCULO_PLANILHA = "SINCRONIZAR_UNIVERSO"
FONTE_VINCULO_CADASTRO = "CADASTRO_CVM"
FONTE_VINCULO_RAIZ = "RAIZ_PROVISORIA"
FONTE_VINCULO_MIGRACAO = "MIGRACAO_0039"


def normalizar_cnpj(valor):
    """Devolve o CNPJ só com dígitos (14) ou ``None`` se inválido."""
    if valor is None:
        return None
    digitos = re.sub(r"[^0-9]", "", str(valor))
    return digitos if len(digitos) == 14 else None


def raiz_ticker(ticker):
    """A raiz de 4 letras do ticker (ex.: PETR3 -> PETR) ou ``None``."""
    texto = str(ticker or "").strip().upper()
    return texto[:4] if len(texto) >= 4 else None


def _agora():
    return datetime.utcnow()


def _consultar(sessao, stmt, params=None):
    """Um SELECT dentro de um SAVEPOINT; devolve a primeira linha ou None.

    Se a consulta falhar (ex.: tabela ainda não existe), só o savepoint
    é desfeito e devolve None — a transação do chamador sobrevive.
    """
    try:
        with sessao.begin_nested():
            return sessao.execute(stmt, params or {}).first()
    except Exception:
        return None


def _consultar_todos(sessao, stmt, params=None):
    """Um SELECT dentro de um SAVEPOINT; devolve todas as linhas ou []."""
    try:
        with sessao.begin_nested():
            return sessao.execute(stmt, params or {}).all()
    except Exception:
        return []


def _executar(sessao, stmt, params=None):
    """Um INSERT/UPDATE/DELETE dentro de um SAVEPOINT; True se executou.

    Se falhar, só o savepoint é desfeito e devolve False — a transação do
    chamador sobrevive. O chamador decide o commit (ver ``_commit``).
    """
    try:
        with sessao.begin_nested():
            sessao.execute(stmt, params or {})
        return True
    except Exception:
        return False


def _commit(sessao, commit):
    """Confirma a transação só quando o chamador permite.

    Por padrão as funções deste módulo confirmam o próprio trabalho
    (``commit=True``), para funcionarem sozinhas. Quem chama de dentro de
    uma transação maior (ex.: o sync CVM, que decide o commit) passa
    ``commit=False`` e confirma no final.
    """
    if commit:
        sessao.commit()


def _ativo_id(sessao, ticker):
    """O id de ``ativos`` para o ticker, ou ``None``."""
    linha = _consultar(
        sessao,
        text("SELECT id FROM ativos WHERE ticker=:ticker"),
        {"ticker": ticker},
    )
    return linha[0] if linha else None


def _empresa_por_cnpj(sessao, cnpj):
    """A empresa com o CNPJ (id, cnpj, raiz) ou ``None``."""
    return _consultar(
        sessao,
        text("SELECT id, cnpj, raiz FROM empresas WHERE cnpj=:cnpj"),
        {"cnpj": cnpj},
    )


def _empresa_por_raiz(sessao, raiz):
    """A empresa com a raiz (id, cnpj, raiz) ou ``None``."""
    return _consultar(
        sessao,
        text("SELECT id, cnpj, raiz FROM empresas WHERE raiz=:raiz"),
        {"raiz": raiz},
    )


def _empresa_vinculada(sessao, ativo_id):
    """A empresa já vinculada ao ativo (id, cnpj, raiz) ou ``None``."""
    return _consultar(
        sessao,
        text(
            "SELECT e.id, e.cnpj, e.raiz FROM empresas e "
            "JOIN empresa_ativos ea ON ea.empresa_id = e.id "
            "WHERE ea.ativo_id = :ativo_id"
        ),
        {"ativo_id": ativo_id},
    )


def _criar_empresa(sessao, cnpj, nome, raiz, fonte, situacao, commit=True):
    """Cria a empresa e devolve o id, ou ``None`` se falhar."""
    ok = _executar(
        sessao,
        text(
            "INSERT INTO empresas "
            "(cnpj, nome, raiz, fonte, situacao, criado_em, atualizado_em) "
            "VALUES (:cnpj, :nome, :raiz, :fonte, :situacao, :agora, :agora)"
        ),
        {
            "cnpj": cnpj,
            "nome": nome,
            "raiz": raiz,
            "fonte": fonte,
            "situacao": situacao,
            "agora": _agora(),
        },
    )
    if not ok:
        return None
    _commit(sessao, commit)
    if cnpj:
        linha = _empresa_por_cnpj(sessao, cnpj)
    else:
        linha = _empresa_por_raiz(sessao, raiz)
    return linha[0] if linha else None


def _vincular(sessao, empresa_id, ativo_id, fonte, commit=True):
    """Grava o vínculo (idempotente). Devolve True se gravou ou já existia."""
    ok = _executar(
        sessao,
        text(
            "INSERT INTO empresa_ativos "
            "(empresa_id, ativo_id, fonte, evidencia, criado_em) "
            "VALUES (:empresa_id, :ativo_id, :fonte, "
            ":evidencia, :agora) ON CONFLICT DO NOTHING"
        ),
        {
            "empresa_id": empresa_id,
            "ativo_id": ativo_id,
            "fonte": fonte,
            "evidencia": "vínculo ticker→empresa (modelo por empresa)",
            "agora": _agora(),
        },
    )
    if not ok:
        return False
    _commit(sessao, commit)
    return True


def buscar_cnpj_isolado(ticker, coletor=None, anos_retroativos=3):
    """Busca isolada do CNPJ de UM ticker na FCA da CVM (Plano B).

    Só para ações: o FCA é o registro de companhias abertas (FIIs têm
    cadastro próprio e não entram aqui). Baixa o ZIP da FCA do ano
    corrente (~360 KB) e, se o ticker não estiver nele, tenta os anos
    anteriores (mesma precedência do sync semanal). Devolve o CNPJ só
    com dígitos ou ``None``. Nunca levanta exceção: falha de rede, ZIP
    inválido ou ticker ausente devolvem ``None`` e o chamador cai na
    contenção pela raiz. ``coletor`` é injetável (testes).
    """
    from datetime import date as _date

    ticker = str(ticker or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9]{3}[0-9]{1,2}", ticker):
        return None
    try:
        if coletor is None:
            from pipeline_dados.coletor_catalogo_cvm import ColetorCatalogoCVM

            coletor = ColetorCatalogoCVM()
        from services.cadastro_cnpj_oficial import extrair_cadastro
    except Exception:
        return None
    ano_atual = _date.today().year
    for ano in range(ano_atual, max(ano_atual - int(anos_retroativos), 2000) - 1, -1):
        try:
            geral, valores, _fonte = coletor.baixar_dataframes(ano)
            mapa, _ambiguos = extrair_cadastro(geral, valores)
        except Exception as exc:
            logger.info("Busca isolada FCA %s: %s: %s", ticker, ano,
                        type(exc).__name__)
            continue
        cadastro = mapa.get(ticker)
        if cadastro:
            cnpj = normalizar_cnpj(cadastro.get("cnpj"))
            if cnpj:
                logger.info("Busca isolada FCA %s: CNPJ resolvido (%s).",
                            ticker, ano)
                return cnpj
    return None


def resolver_cnpj_ticker(sessao, ticker, classe, buscar_isolado=True,
                         coletor=None):
    """Resolve o CNPJ do ticker, em camadas, sem esperar o sync semanal.

    Plano A, nesta ordem: (a) o cadastro oficial (``cadastro_cnpj_acoes`` /
    ``cadastro_cnpj_fiis``, consulta local no banco, alimentado pelo sync
    CVM semanal); (b) o ticker irmão com a mesma raiz de 4 letras que já
    esteja no sistema (a raiz identifica a empresa). Plano B (automático,
    só para ações): busca isolada na FCA da CVM (``buscar_cnpj_isolado``)
    quando o Plano A não achou. Devolve só dígitos (14) ou ``None``.
    Nunca levanta exceção.

    O Brapi NÃO é fonte de CNPJ (a lista não o devolve). Se nada resolver
    aqui, o chamador vincula pela raiz (contenção) e o sync CVM semanal
    confirma depois.
    """
    ticker = str(ticker or "").strip().upper()
    if not ticker:
        return None
    tabela = ("cadastro_cnpj_fiis" if str(classe or "").upper() == "FII"
              else "cadastro_cnpj_acoes")
    linha = _consultar(
        sessao,
        text(f"SELECT cnpj FROM {tabela} WHERE ticker=:ticker"),
        {"ticker": ticker},
    )
    if linha:
        cnpj = normalizar_cnpj(linha[0])
        if cnpj:
            return cnpj
    raiz = raiz_ticker(ticker)
    if raiz:
        linha = _consultar(
            sessao,
            text(
                "SELECT cnpj FROM ativos WHERE substr(ticker, 1, 4)=:raiz "
                "AND ticker<>:ticker AND cnpj IS NOT NULL "
                "AND cnpj NOT LIKE 'PENDENTE-%' LIMIT 1"
            ),
            {"raiz": raiz, "ticker": ticker},
        )
        if linha:
            cnpj = normalizar_cnpj(linha[0])
            if cnpj:
                return cnpj
    if buscar_isolado and str(classe or "").upper() != "FII":
        return buscar_cnpj_isolado(ticker, coletor=coletor)
    return None


def universo_sistema(sessao):
    """Universo completo do sistema, a partir do vínculo empresa-ticker.

    Devolve ``{"acoes": [...], "fiis": [...]}`` com TODOS os tickers de
    ``ativos`` por classe, ordenados. É o universo que a noturna e a
    checagem EOD devem cobrir (não só a planilha): a checagem
    (``auditar_cobertura_snapshots``) já espera este conjunto; a
    persistência EOD completa os órfãos a partir dele (ver
    ``modules/eod_snapshots``). Nunca levanta exceção: em falha devolve
    listas vazias e o chamador segue com o universo que já tinha.
    """
    try:
        linhas = _consultar_todos(
            sessao, text("SELECT ticker, tipo FROM ativos"))
    except Exception:
        return {"acoes": [], "fiis": []}
    universo = {"acoes": [], "fiis": []}
    for ticker, tipo in linhas or []:
        ticker = str(ticker or "").strip().upper()
        if not ticker:
            continue
        chave = "acoes" if str(tipo or "").strip().upper() == "ACAO" else "fiis"
        universo[chave].append(ticker)
    universo["acoes"].sort()
    universo["fiis"].sort()
    return universo


def valor_mercado_total_empresa(sessao, empresa_id):
    """Lê o valor total da empresa guardado em ``empresas`` (ou None)."""
    if not empresa_id:
        return None
    linha = _consultar(
        sessao,
        text("SELECT valor_mercado_total FROM empresas WHERE id=:id"),
        {"id": empresa_id},
    )
    if not linha or linha[0] is None:
        return None
    try:
        return float(linha[0])
    except (TypeError, ValueError):
        return None


def qtd_acoes_total_empresa(sessao, empresa_id):
    """Lê o total de ações da empresa guardado em ``empresas`` (ou None).

    É o total da companhia, igual para ON e PN (o "Nro. Ações" do
    Fundamentus) — nunca a quantidade por classe.
    """
    if not empresa_id:
        return None
    linha = _consultar(
        sessao,
        text("SELECT qtd_acoes_total FROM empresas WHERE id=:id"),
        {"id": empresa_id},
    )
    if not linha or linha[0] is None:
        return None
    try:
        return int(linha[0])
    except (TypeError, ValueError):
        return None


def _relinkar(sessao, ativo_id, empresa_id, fonte, commit=True):
    """Move o vínculo do ativo para outra empresa (merge de provisória).

    Usado quando o CNPJ chega e a empresa provisória (sem CNPJ) era só um
    placeholder da empresa real, que já existe. Devolve True se moveu.
    """
    ok = _executar(
        sessao,
        text("UPDATE empresa_ativos SET empresa_id=:empresa_id, "
             "fonte=:fonte WHERE ativo_id=:ativo_id"),
        {"empresa_id": empresa_id, "fonte": fonte, "ativo_id": ativo_id},
    )
    if not ok:
        return False
    _commit(sessao, commit)
    return True


def vincular_ticker_a_empresa(sessao, ticker, cnpj=None, nome=None,
                              fonte="AUTO", commit=True):
    """Find-or-create da empresa por CNPJ (ou pela raiz) e vincula o ticker.

    Plano A (primário): o chamador resolveu o CNPJ na hora (ver
    :func:`resolver_cnpj_ticker`) e o passa aqui; a empresa é achada ou
    criada pelo CNPJ e o ticker é vinculado a ela. Plano B (contenção):
    ``cnpj`` é ``None`` (não resolvível na hora) — o vínculo é provisório
    pela raiz de 4 letras, que está no próprio ticker; a empresa já existe
    se um irmão a criou, senão uma provisória é criada (sem CNPJ,
    ``situacao='pendente'``) e confirmada depois, quando o CNPJ chegar.

    Divergência de verdade é só quando raiz e CNPJ apontam para empresas
    com CNPJs reais diferentes: aí registra em log para revisão humana e
    vincula pelo CNPJ (chave autoritativa), sem apagar a outra empresa.
    Uma empresa provisória (sem CNPJ) apontada pela raiz não é divergência:
    ela é só o placeholder da empresa real — o ticker é vinculado à empresa
    do CNPJ (merge), e a provisória fica vazia para limpeza posterior.

    Idempotente. Nunca levanta exceção. Devolve o ``empresa_id`` ou
    ``None`` quando não foi possível vincular (ex.: tabelas ainda não
    existem, ticker fora de ``ativos``).
    """
    ticker = str(ticker or "").strip().upper()
    if not ticker:
        return None
    raiz = raiz_ticker(ticker)
    if not raiz:
        return None
    cnpj = normalizar_cnpj(cnpj)
    try:
        ativo_id = _ativo_id(sessao, ticker)
        if ativo_id is None:
            return None
        empresa_id = None
        divergencia = None
        if cnpj:
            por_cnpj = _empresa_por_cnpj(sessao, cnpj)
            por_raiz = _empresa_por_raiz(sessao, raiz)
            if por_cnpj is not None:
                empresa_id = por_cnpj[0]
                if not por_cnpj[2]:
                    # A empresa existe mas ainda não tem raiz (ex.: criada
                    # pelo cadastro sem ticker): preenche com a do ticker.
                    _executar(
                        sessao,
                        text("UPDATE empresas SET raiz=:raiz, atualizado_em=:agora "
                             "WHERE id=:id AND raiz IS NULL"),
                        {"raiz": raiz, "agora": _agora(), "id": por_cnpj[0]},
                    )
                    _commit(sessao, commit)
                if (por_raiz is not None and por_raiz[0] != empresa_id
                        and por_raiz[1]):
                    # Raiz e CNPJ apontam para empresas com CNPJs reais
                    # diferentes: divergência de verdade.
                    divergencia = (
                        f"raiz {raiz} aponta para empresa {por_raiz[0]} "
                        f"(CNPJ {por_raiz[1]}) e CNPJ {cnpj} para empresa "
                        f"{empresa_id}"
                    )
                elif por_raiz is not None and por_raiz[0] != empresa_id:
                    # A raiz apontava só para uma provisória sem CNPJ:
                    # merge — a provisória era o placeholder desta empresa.
                    logger.info(
                        "vincular_ticker_a_empresa: %s confirma provisória "
                        "da raiz %s na empresa %s (CNPJ %s).",
                        ticker, raiz, empresa_id, cnpj)
            elif por_raiz is not None and not por_raiz[1]:
                # Empresa provisória pela raiz, sem CNPJ: confirma com o CNPJ.
                _executar(
                    sessao,
                    text("UPDATE empresas SET cnpj=:cnpj, atualizado_em=:agora "
                         "WHERE id=:id AND cnpj IS NULL"),
                    {"cnpj": cnpj, "agora": _agora(), "id": por_raiz[0]},
                )
                _commit(sessao, commit)
                empresa_id = por_raiz[0]
            elif por_raiz is not None and por_raiz[1] not in (None, cnpj):
                # A raiz tem empresa com CNPJ diferente: divergência.
                divergencia = (
                    f"raiz {raiz} aponta para empresa {por_raiz[0]} "
                    f"(CNPJ {por_raiz[1]}) e o ticker {ticker} trouxe "
                    f"CNPJ {cnpj}"
                )
                empresa_id = _criar_empresa(
                    sessao, cnpj, nome or raiz, raiz, fonte, "pendente",
                    commit=commit)
            else:
                empresa_id = _criar_empresa(
                    sessao, cnpj, nome or raiz, raiz, fonte,
                    "confirmada" if nome else "pendente", commit=commit)
        else:
            por_raiz = _empresa_por_raiz(sessao, raiz)
            if por_raiz is not None:
                empresa_id = por_raiz[0]
            else:
                empresa_id = _criar_empresa(
                    sessao, None, nome or raiz, raiz,
                    FONTE_VINCULO_RAIZ, "pendente", commit=commit)
        if empresa_id is None:
            return None
        if divergencia:
            logger.warning(
                "vincular_ticker_a_empresa: divergência raiz×CNPJ para "
                "%s (%s); vínculo feito pelo CNPJ, revisar manualmente.",
                ticker, divergencia)
        if not _vincular(sessao, empresa_id, ativo_id, fonte, commit=commit):
            return None
        return empresa_id
    except Exception:
        logger.warning("vincular_ticker_a_empresa falhou para %s",
                       ticker, exc_info=True)
        return None


def confirmar_empresa_por_cnpj(sessao, ticker, cnpj, commit=True):
    """Confirma o vínculo do ticker quando o CNPJ chega depois.

    Chamado pelo sync CVM semanal / backfill de CNPJ, depois de preencher
    ``ativos.cnpj``. Devolve ``(status, empresa_id)`` onde status é
    ``confirmado`` (a empresa provisória recebeu o CNPJ, ou o ticker foi
    relinkado da provisória para a empresa real), ``ja_vinculado`` (já
    estava certo), ``vinculado`` (vinculou agora), ``divergencia`` (raiz e
    CNPJ apontam para empresas com CNPJs reais diferentes — registrado em
    log, nada foi alterado) ou ``None`` (falha). Nunca levanta exceção.
    """
    ticker = str(ticker or "").strip().upper()
    cnpj = normalizar_cnpj(cnpj)
    if not ticker or not cnpj:
        return (None, None)
    try:
        ativo_id = _ativo_id(sessao, ticker)
        if ativo_id is None:
            return (None, None)
        vinculada = _empresa_vinculada(sessao, ativo_id)
        por_cnpj = _empresa_por_cnpj(sessao, cnpj)
        if vinculada is not None and por_cnpj is not None:
            if vinculada[0] == por_cnpj[0]:
                return ("ja_vinculado", vinculada[0])
            if not vinculada[1]:
                # O vínculo atual é uma provisória sem CNPJ e a empresa
                # real (com o CNPJ) já existe: merge — relinka o ticker.
                if _relinkar(sessao, ativo_id, por_cnpj[0],
                             FONTE_VINCULO_CADASTRO, commit=commit):
                    logger.info(
                        "confirmar_empresa_por_cnpj: %s sai da provisória "
                        "empresa %s e confirma na empresa %s (CNPJ %s).",
                        ticker, vinculada[0], por_cnpj[0], cnpj)
                    return ("confirmado", por_cnpj[0])
                return (None, None)
            logger.warning(
                "confirmar_empresa_por_cnpj: divergência para %s — "
                "vínculo atual é empresa %s (CNPJ %s) e o CNPJ %s é da "
                "empresa %s; revisar manualmente, sem alterar.",
                ticker, vinculada[0], vinculada[1], cnpj, por_cnpj[0])
            return ("divergencia", vinculada[0])
        if vinculada is not None and not vinculada[1]:
            # Provisória sem CNPJ e nenhuma empresa tem o CNPJ ainda:
            # confirma a provisória com o CNPJ.
            ok = _executar(
                sessao,
                text("UPDATE empresas SET cnpj=:cnpj, atualizado_em=:agora "
                     "WHERE id=:id AND cnpj IS NULL"),
                {"cnpj": cnpj, "agora": _agora(), "id": vinculada[0]},
            )
            if not ok:
                return (None, None)
            _commit(sessao, commit)
            return ("confirmado", vinculada[0])
        if vinculada is not None and vinculada[1] not in (None, cnpj):
            logger.warning(
                "confirmar_empresa_por_cnpj: divergência para %s — "
                "vínculo atual é empresa %s (CNPJ %s) e o CNPJ resolvido "
                "é %s; revisar manualmente, sem alterar.",
                ticker, vinculada[0], vinculada[1], cnpj)
            return ("divergencia", vinculada[0])
        empresa_id = vincular_ticker_a_empresa(
            sessao, ticker, cnpj=cnpj, fonte=FONTE_VINCULO_CADASTRO,
            commit=commit)
        if empresa_id is None:
            return (None, None)
        return ("vinculado", empresa_id)
    except Exception:
        logger.warning("confirmar_empresa_por_cnpj falhou para %s",
                       ticker, exc_info=True)
        return (None, None)


def empresa_id_do_ativo(sessao, ativo_id):
    """O ``empresa_id`` vinculado ao ativo, ou ``None``."""
    linha = _consultar(
        sessao,
        text("SELECT empresa_id FROM empresa_ativos "
             "WHERE ativo_id=:ativo_id"),
        {"ativo_id": ativo_id},
    )
    return linha[0] if linha else None


def ids_ativos_da_empresa(sessao, ativo_id):
    """Os ids de ``ativos`` da mesma empresa que o ativo (inclui ele).

    Resolve pela empresa vinculada; sem vínculo, tenta pelo CNPJ do ativo
    e pela raiz; sem nada, devolve só o próprio ativo. É o que a exibição
    de documentos usa: todos os tickers da empresa mostram os documentos
    dela, mesmo os gravados antes da empresa existir.
    """
    try:
        empresa_id = empresa_id_do_ativo(sessao, ativo_id)
        if empresa_id is not None:
            linhas = _consultar_todos(
                sessao,
                text("SELECT ativo_id FROM empresa_ativos "
                     "WHERE empresa_id=:empresa_id"),
                {"empresa_id": empresa_id},
            )
            ids = sorted({int(r[0]) for r in linhas} | {int(ativo_id)})
            return ids
        linha = _consultar(
            sessao,
            text("SELECT ticker, cnpj FROM ativos WHERE id=:ativo_id"),
            {"ativo_id": ativo_id},
        )
        if not linha:
            return [int(ativo_id)]
        ticker, cnpj = str(linha[0] or "").strip().upper(), normalizar_cnpj(linha[1])
        raiz = raiz_ticker(ticker)
        # Fallback sem depender do vínculo: compara em Python (o CNPJ pode
        # estar formatado; normalizar em SQL é específico de dialeto).
        todos = _consultar_todos(
            sessao, text("SELECT id, ticker, cnpj FROM ativos"))
        ids = {int(ativo_id)}
        for outro_id, outro_ticker, outro_cnpj in todos:
            outro_cnpj = normalizar_cnpj(outro_cnpj)
            outro_raiz = raiz_ticker(outro_ticker)
            if (cnpj and outro_cnpj == cnpj) or (raiz and outro_raiz == raiz):
                ids.add(int(outro_id))
        return sorted(ids)
    except Exception:
        return [int(ativo_id)]


def documentos_da_empresa(sessao, ticker):
    """Os documentos da empresa do ticker (linhas como dicts).

    Busca por ``empresa_id`` (documentos já associados à empresa) e por
    ``ativo_id`` de qualquer ticker da empresa (documentos antigos, ainda
    associados a um só ticker). Ordena por data decrescente. Nunca levanta
    exceção: em falha devolve lista vazia.
    """
    try:
        ticker = str(ticker or "").strip().upper()
        if not ticker:
            return []
        linha = _consultar(
            sessao,
            text("SELECT id FROM ativos WHERE ticker=:ticker"),
            {"ticker": ticker},
        )
        if not linha:
            return []
        ativo_id = int(linha[0])
        ids = ids_ativos_da_empresa(sessao, ativo_id)
        empresa_id = empresa_id_do_ativo(sessao, ativo_id)
        # Os ids vêm do banco (ints); montar o IN na string é seguro e
        # funciona em Postgres e SQLite (bind de tupla em text() não expande).
        lista_ids = ", ".join(str(int(i)) for i in ids) or "NULL"
        if empresa_id is not None:
            linhas = _consultar_todos(
                sessao,
                text(
                    "SELECT id, ativo_id, empresa_id, data_publicacao, "
                    "tipo_documento, url_pdf, assunto, status_processamento "
                    "FROM documentos_qualitativos "
                    f"WHERE empresa_id={int(empresa_id)} OR ativo_id IN ({lista_ids}) "
                    "ORDER BY data_publicacao DESC"
                ),
            )
        else:
            linhas = _consultar_todos(
                sessao,
                text(
                    "SELECT id, ativo_id, empresa_id, data_publicacao, "
                    "tipo_documento, url_pdf, assunto, status_processamento "
                    "FROM documentos_qualitativos "
                    f"WHERE ativo_id IN ({lista_ids}) ORDER BY data_publicacao DESC"
                ),
            )
        colunas = ("id", "ativo_id", "empresa_id", "data_publicacao",
                   "tipo_documento", "url_pdf", "assunto",
                   "status_processamento")
        return [dict(zip(colunas, r)) for r in linhas]
    except Exception:
        logger.warning("documentos_da_empresa falhou para %s",
                       ticker, exc_info=True)
        return []
