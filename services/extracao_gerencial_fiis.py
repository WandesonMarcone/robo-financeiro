"""Extração de dados de relatório gerencial de FII por IA (dupla checagem).

Cobre os dados que só existem no relatório gerencial e que o ciclo diário
de mercado não coleta: WALT (prazo médio dos contratos de locação),
alavancagem (%), lista de inquilinos com % da receita e vacância
física/financeira. Segue o mesmo padrão do espelhamento do capital
emissor (``services/capital_emissor.py``): extrair um número de documento
oficial -> validar -> persistir em Sheets e Neon, sempre com fonte.

Regras anti-invenção (duras, sem exceção):

* A IA responde em JSON estruturado e cada número precisa vir com um
  trecho literal do relatório que o comprove. Trecho que não existe no
  texto-fonte invalida o campo: ele vira ``null``.
* Campo ausente no documento é ``null`` e a planilha recebe
  "Não informado no gerencial" (ou "N/A — fundo de papel" para
  WALT/inquilinos de fundo de papel). Nunca se estima, nunca se calcula
  por conta própria sem declarar, nunca se copia de outro fundo e nunca
  se usa valor derivado do informe mensal como se fosse declarado.
* WALT de locação não é prazo médio da carteira de CRIs: se o fundo é
  de papel, o prazo da carteira vai para o campo próprio
  ``prazo_medio_carteira_cri_anos`` e ``walt_anos`` fica ``null``.
* Dupla checagem (mesmo padrão da classificação de documentos de FIIs):
  duas IAs independentes extraem o mesmo relatório. Se divergirem além
  da tolerância, NADA é gravado e o caso vai para revisão. Os nomes de
  inquilinos são comparados pela forma normalizada (``Grupo Carrefour``
  = "carrefour" = "CARREFOUR S.A."): só a variação de escrita não
  diverge, e o nome gravado é a forma canônica ("Carrefour"). A
  divergência é visível sem acesso ao Neon: vai para o log da run, para
  o GITHUB_STEP_SUMMARY e para o BD_Logs (ver ``registrar_divergencia``).
* Não se apaga valor válido por ausência: campo ``null`` nunca
  sobrescreve um valor já existente na planilha ou no Neon.
* A extração só acontece quando chega um relatório gerencial NOVO
  (dedup por ``id_b3`` do documento). Não há reextração semanal.
* Trava de fundo de papel POR CAMPO (``eh_fundo_papel``): antes de
  qualquer chamada de IA, o tipo do FII (coluna B do BD_FIIs ou
  segmentos do fluxo de documentos) é verificado. Fundo de papel não
  tem imóveis nem inquilinos, então WALT, inquilinos e vacância não
  existem para ele: esses campos são pulados SEM chamada de IA
  (``null`` + "N/A — fundo de papel" em K e J, só onde ainda está
  "Pendente de IA"). A alavancagem EXISTE em fundo de papel e é
  extraída com uma única chamada de IA de prompt reduzido (só
  alavancagem), para gastar o mínimo de tokens. Tipo
  desconhecido/ilegível é fail-open (extrai tudo normalmente).
* Estabilidade da dupla checagem: o prompt guia a busca do WALT (nomes
  usuais, conversão meses -> anos, sem calcular média de tabela de
  vencimentos), só aceita inquilinos de lista textual (nunca só de
  gráfico) e dá o critério explícito de fundo de papel; as chamadas de
  extração usam temperatura 0 (determinísticas por modelo) e a validação
  aceita evidência de duração em meses ou em anos e meses.

Destinos:

* Planilha ``BD_FIIs``: K (WALT), L (alavancagem), J (inquilinos).
  O ``scraper_fiis`` não regrava essas colunas no ciclo diário, então
  a escrita persiste. H (vacância) só é escrita com o flag explícito
  ``atualizar_vacancia=True`` (valor de origem gerencial), porque o
  scraper a regrava todo dia a partir do Fundamentus.
* Neon ``snapshots_fiis`` (ver ``pipeline_dados/repositorio_snapshots.py``):
  colunas ``walt`` e ``alavancagem`` (varchar), somente na linha mais
  recente já existente do FII. Inquilinos e vacância não têm coluna
  nessa tabela e não vão para o Neon.
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation

logger = logging.getLogger("robo.extracao_gerencial")

# Limites do prompt enviado à IA (o texto RAG completo fica guardado no
# documento; a checagem de evidências usa o texto integral).
LIMITE_TEXTO_PROMPT = 12000

TOLERANCIA_WALT_ANOS = 0.10
TOLERANCIA_PCT = 0.5
TOLERANCIA_INQUILINO_PCT = 1.0

# Temperatura das chamadas de extração (0 = determinístico por modelo:
# mesma entrada, mesma saída). A dupla checagem usa dois modelos
# diferentes, então a temperatura 0 não os faz concordar sozinha — ela
# tira o ruído de amostragem e faz o reteste ser reproduzível.
TEMPERATURA_EXTRACAO = 0.0

# Faixas plausíveis; fora delas o campo é descartado, não "corrigido".
WALT_MAX_ANOS = 30.0
ALAVANCAGEM_MAX_PCT = 200.0

STATUS_CONCORDANTE = "CONCORDANTE"
STATUS_DIVERGENTE = "DIVERGENTE"
STATUS_CHECAGEM_UNICA = "CHECAGEM_UNICA"
STATUS_JA_PROCESSADO = "JA_PROCESSADO"
STATUS_FUNDO_PAPEL = "FUNDO_PAPEL"

# Tipos de FII que são de papel, após normalização (sem acento,
# minúsculas, espaços ao redor de "/" removidos). A trava é por tipo
# EXATO: "papel/tijolo" ou "misto" NÃO é papel (fundo misto tem
# inquilinos) e cai no fail-open, extraindo normalmente.
TIPOS_FUNDO_PAPEL = frozenset({
    "papel",
    "papel/cri",
    "cri",
    "titulos e valores mobiliarios",
    "fundo de papel",
    "papel cri",
})

AVISO_SEM_DADO = "Não informado no gerencial"
AVISO_PAPEL = "N/A — fundo de papel"

# Campos que não se aplicam a fundo de papel: pulados sem chamada de IA.
# A alavancagem NÃO está aqui — ela existe em fundo de papel e é
# extraída com prompt reduzido (ver montar_prompt_alavancagem).
CAMPOS_NAO_APLICAVEIS_PAPEL = (
    "walt_anos",
    "inquilinos",
    "vacancia_fisica_pct",
    "vacancia_financeira_pct",
)

SYSTEM_PROMPT = (
    "Você é um analista financeiro sênior especializado em Fundos "
    "Imobiliários (FIIs) brasileiros. Você extrai dados SOMENTE do texto "
    "do relatório gerencial fornecido e responde EXCLUSIVAMENTE com JSON "
    "válido, sem markdown e sem texto fora do JSON."
)

CAMPOS_NUMERICOS = (
    "walt_anos",
    "alavancagem_pct",
    "vacancia_fisica_pct",
    "vacancia_financeira_pct",
    "prazo_medio_carteira_cri_anos",
)


def montar_prompt_extracao(ticker: str, texto: str) -> str:
    """Prompt de extração estruturada com as regras anti-invenção."""
    return f"""Analise o relatório gerencial do FII {ticker} abaixo e extraia os dados
estritamente no JSON da estrutura obrigatória. Responda SOMENTE o JSON.

TEXTO DO RELATÓRIO:
{texto}

ESTRUTURA OBRIGATÓRIA:
{{
  "walt_anos": null,
  "alavancagem_pct": null,
  "inquilinos": [{{"nome": "Empresa X", "pct_receita": 25.0}}],
  "vacancia_fisica_pct": null,
  "vacancia_financeira_pct": null,
  "prazo_medio_carteira_cri_anos": null,
  "fundo_papel": false,
  "data_referencia": "2026-10-31",
  "evidencias": [{{"campo": "walt_anos", "trecho": "trecho literal curto do relatório"}}],
  "campos_nao_informados": ["alavancagem_pct"],
  "observacao": ""
}}

REGRAS (o descumprimento invalida a extração):
1. NUNCA invente, estime ou arredonde para "fechar" um número. Se o relatório
   não informar o dado, use null (ou lista vazia) e inclua o campo em
   campos_nao_informados. Ausência não é zero.
2. WALT é o prazo médio dos CONTRATOS DE LOCAÇÃO. Procure por estes
   nomes: "prazo médio (ponderado) dos contratos (de locação)", "WAULT",
   "WALE", "vencimento médio (ponderado) dos contratos" ou "prazo médio
   de vencimento dos contratos". O WALT pode estar em MESES (ex.:
   "53 meses"): nesse caso divida por 12 e informe em anos (53 meses =
   4,42 anos). Pode estar como anos e meses ("4 anos e 6 meses" =
   4,5 anos). Informe SEMPRE em anos, com até 2 decimais. Se o relatório
   trouxer apenas a tabela de vencimentos por ano, sem declarar o prazo
   médio, walt_anos é null: não calcule a média por conta própria. Se o
   fundo é de papel/CRI e só houver prazo médio da CARTEIRA DE CRIs,
   walt_anos fica null, fundo_papel fica true e o prazo vai para
   prazo_medio_carteira_cri_anos. Nunca use prazo de CRI como WALT.
3. alavancagem_pct é o % declarado no relatório (dívida/PL, LTV ou
   compromissadas/PL, conforme o relatório declarar). Não calcule a partir
   de balanço nem do informe mensal: se não estiver declarado, é null.
4. Inquilinos: somente % DA RECEITA imobiliária, e somente de tabela ou
   lista TEXTUAL de locatários do relatório ("principais locatários",
   "maiores inquilinos"). Nomes lidos APENAS de gráfico, imagem ou legenda
   de gráfico NÃO entram na lista: o texto extraído de gráfico não é
   confiável e é a principal fonte de inquilino espúrio. % sobre MWp, por
   imóvel, por ABL ou de gráfico NÃO valem: quando o inquilino está na
   lista textual mas o % não é da receita, liste o nome com pct_receita
   null. Não some % por imóvel.
5. Vacância física e financeira são campos separados. Não converta
   ocupação em vacância (não faça 100 - ocupação) e não misture as duas.
6. Para CADA número preenchido, inclua em evidencias um trecho LITERAL
   curto do relatório que contenha esse número. Sem trecho literal, o
   campo é tratado como não informado.
7. data_referencia é a data de referência do relatório (AAAA-MM-DD) ou
   null se não for possível determinar.
8. fundo_papel = true SOMENTE se o relatório indicar que a carteira é
   formada por CRIs, LCIs, outros títulos de dívida ou cotas de outros
   fundos E NÃO houver imóveis próprios com contratos de locação. Se o
   relatório mencionar imóveis próprios, inquilinos, contratos de locação,
   WAULT/WALE ou vacância de imóveis, fundo_papel = false. Em dúvida,
   fundo_papel = false: extrair tudo normalmente é o comportamento seguro.
"""


def montar_prompt_alavancagem(ticker: str, texto: str) -> str:
    """Prompt reduzido: SOMENTE alavancagem, para fundo de papel.

    WALT, inquilinos e vacância não existem em fundo de papel e nem são
    pedidos — a resposta é curta e gasta o mínimo de tokens.
    """
    return f"""Analise o relatório gerencial do FII {ticker} abaixo e extraia
SOMENTE a alavancagem declarada, no JSON da estrutura obrigatória.
Responda SOMENTE o JSON. NÃO extraia WALT, inquilinos ou vacância:
esses dados não se aplicam a fundo de papel.

TEXTO DO RELATÓRIO:
{texto}

ESTRUTURA OBRIGATÓRIA:
{{
  "alavancagem_pct": null,
  "data_referencia": "2026-10-31",
  "evidencias": [{{"campo": "alavancagem_pct", "trecho": "trecho literal curto do relatório"}}],
  "campos_nao_informados": ["alavancagem_pct"],
  "observacao": ""
}}

REGRAS (o descumprimento invalida a extração):
1. NUNCA invente ou estime. alavancagem_pct é o % declarado no relatório
   (dívida/PL, LTV ou compromissadas/PL, conforme o relatório declarar).
   Não calcule a partir de balanço nem do informe mensal: se não estiver
   declarado, é null e o campo vai para campos_nao_informados.
2. Para a alavancagem preenchida, inclua em evidencias um trecho LITERAL
   curto do relatório que contenha esse número. Sem trecho literal, o
   campo é tratado como não informado.
3. data_referencia é a data de referência do relatório (AAAA-MM-DD) ou
   null se não for possível determinar.
"""


def _normalizar_texto(texto: str) -> str:
    bruto = unicodedata.normalize("NFKC", str(texto or ""))
    return " ".join(bruto.split()).strip().lower()


def _sem_acentos(texto: str) -> str:
    decomposicao = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposicao if unicodedata.category(c) != "Mn")


def _normalizar_tipo_fundo(tipo) -> str | None:
    """Tipo normalizado para comparação exata, ou None se vazio."""
    if tipo is None:
        return None
    texto = _sem_acentos(str(tipo)).lower().strip()
    texto = re.sub(r"\s+", " ", texto)
    texto = re.sub(r"\s*/\s*", "/", texto)
    return texto or None


# Sufixo societário no fim do nome do inquilino, com ou sem pontuação
# ("S.A.", "S/A", "Ltda."). Aceita a variante espaçada ("S. A.") porque
# a pontuação só é removida depois da comparação.
_REGEX_SUFIXO_SOCIETARIO = re.compile(
    r"\s*\b(s\.?\s*a\.?|s/a|ltda\.?|eireli|me|epp)\s*$", re.IGNORECASE
)
# Conectivos que ficam minúsculos no nome canônico ("Pão de Açúcar").
_CONECTIVOS_NOME = frozenset({"de", "do", "da", "dos", "das", "e"})


def normalizar_nome_inquilino(nome) -> str:
    """Chave de comparação de um nome de inquilino.

    Minúsculas, sem acentos, sem pontuação, sem o prefixo "grupo" e sem
    sufixos societários ("S.A.", "Ltda" etc.). "Grupo Carrefour",
    "CARREFOUR" e "carrefour s.a." viram a mesma chave: "carrefour".
    Nomes realmente diferentes continuam diferentes.
    """
    texto = _sem_acentos(str(nome or "")).lower()
    texto = re.sub(r"\s+", " ", texto).strip()
    texto = re.sub(r"^grupo\s+", "", texto)
    for _ in range(3):
        novo = _REGEX_SUFIXO_SOCIETARIO.sub("", texto).strip()
        if novo == texto:
            break
        texto = novo
    texto = re.sub(r"[^a-z0-9 ]", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def nome_canonico_inquilino(nome) -> str:
    """Nome canônico para gravação (planilha/Neon): sem "grupo" nem sufixos.

    Preserva acentos e a forma do nome ("Grupo Carrefour" -> "Carrefour",
    "carrefour" -> "Carrefour"). Siglas — palavras curtas todas em
    maiúsculas no original — são preservadas ("GPA", "BAT").
    """
    texto = re.sub(r"\s+", " ", str(nome or "")).strip()
    texto = re.sub(r"^grupo\s+", "", texto, flags=re.IGNORECASE)
    for _ in range(3):
        novo = _REGEX_SUFIXO_SOCIETARIO.sub("", texto).strip()
        if novo == texto:
            break
        texto = novo
    if not texto:
        return ""
    palavras = []
    for indice, palavra in enumerate(texto.split(" ")):
        if palavra.isupper() and len(palavra) <= 4:
            palavras.append(palavra)  # sigla: GPA, BAT
        elif indice > 0 and palavra.lower() in _CONECTIVOS_NOME:
            palavras.append(palavra.lower())
        else:
            palavras.append(palavra.capitalize())
    return " ".join(palavras)


def eh_fundo_papel(tipo) -> bool:
    """True só quando o tipo identifica um fundo de papel.

    Aceita a string do tipo (coluna B do BD_FIIs) ou a lista de
    segmentos do fluxo de documentos. Lista só é papel quando TODOS
    os segmentos são de papel — fundo misto extrai normalmente.
    Tipo desconhecido/ilegível é fail-open: retorna False.
    """
    if tipo is None:
        return False
    if isinstance(tipo, (list, tuple, set)):
        normalizados = [
            item for item in (_normalizar_tipo_fundo(item) for item in tipo)
            if item
        ]
        return bool(normalizados) and all(
            item in TIPOS_FUNDO_PAPEL for item in normalizados
        )
    normalizado = _normalizar_tipo_fundo(tipo)
    return normalizado in TIPOS_FUNDO_PAPEL if normalizado else False


def tipo_fundo_da_planilha(planilha, ticker: str) -> str | None:
    """Tipo do FII na coluna B do BD_FIIs. None se ausente/ilegível."""
    ticker = str(ticker or "").strip().upper()
    try:
        aba = planilha.worksheet("BD_FIIs")
        tickers = [str(t).strip().upper() for t in aba.col_values(1)[1:]]
        if ticker not in tickers:
            return None
        linha = tickers.index(ticker) + 2
        valor = aba.cell(linha, 2).value
        return str(valor).strip() or None
    except Exception:
        logger.warning(
            "Não foi possível ler o tipo do FII %s na planilha",
            ticker, exc_info=True,
        )
        return None


def _normalizar_numero(valor):
    """Aceita número, ou string pt-BR ("4,47", "13,0%"). None se inválido."""
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        numero = Decimal(str(valor))
    else:
        texto = str(valor).strip().replace("%", "").replace(" ", "")
        if not texto:
            return None
        # "4.500,00" (milhar com ponto) -> "4500.00"; "4,47" -> "4.47".
        if "," in texto:
            texto = texto.replace(".", "").replace(",", ".")
        try:
            numero = Decimal(texto)
        except InvalidOperation:
            return None
    if not numero.is_finite():
        return None
    return float(numero)


def _limpar_json_resposta(resposta: str) -> dict:
    bruto = str(resposta or "").strip()
    bruto = bruto.replace("```json", "").replace("```", "").strip()
    inicio = bruto.find("{")
    fim = bruto.rfind("}")
    if inicio >= 0 and fim > inicio:
        bruto = bruto[inicio:fim + 1]
    dados = json.loads(bruto)
    if not isinstance(dados, dict):
        raise ValueError("resposta da IA não é um objeto JSON")
    return dados


def _normalizar_extracao(bruto: dict) -> dict:
    """Coage a resposta da IA para o esquema canônico, sem inventar nada."""
    bruto = bruto or {}
    inquilinos = []
    for item in bruto.get("inquilinos") or []:
        if not isinstance(item, dict):
            continue
        # O nome gravado é a forma canônica ("Grupo Carrefour" ->
        # "Carrefour"): a comparação da dupla checagem usa a mesma
        # forma, então variações de escrita não viram divergência.
        nome = nome_canonico_inquilino(item.get("nome"))
        if not nome:
            continue
        inquilinos.append(
            {"nome": nome, "pct_receita": _normalizar_numero(item.get("pct_receita"))}
        )
    evidencias = []
    for item in bruto.get("evidencias") or []:
        if not isinstance(item, dict):
            continue
        campo = str(item.get("campo") or "").strip()
        trecho = str(item.get("trecho") or "").strip()
        if campo and trecho:
            evidencias.append({"campo": campo, "trecho": trecho})
    nao_informados = []
    for campo in bruto.get("campos_nao_informados") or []:
        campo = str(campo or "").strip()
        if campo and campo not in nao_informados:
            nao_informados.append(campo)
    extracao = {
        "walt_anos": _normalizar_numero(bruto.get("walt_anos")),
        "alavancagem_pct": _normalizar_numero(bruto.get("alavancagem_pct")),
        "inquilinos": inquilinos,
        "vacancia_fisica_pct": _normalizar_numero(bruto.get("vacancia_fisica_pct")),
        "vacancia_financeira_pct": _normalizar_numero(
            bruto.get("vacancia_financeira_pct")
        ),
        "prazo_medio_carteira_cri_anos": _normalizar_numero(
            bruto.get("prazo_medio_carteira_cri_anos")
        ),
        "fundo_papel": bool(bruto.get("fundo_papel")),
        "data_referencia": str(bruto.get("data_referencia") or "").strip() or None,
        "evidencias": evidencias,
        "campos_nao_informados": nao_informados,
        "observacao": str(bruto.get("observacao") or "").strip(),
    }
    return extracao


def _valor_em_trecho(valor: float, trecho: str) -> bool:
    """O número (ou sua variante pt-BR) precisa constar do trecho literal."""
    variantes = {
        f"{valor:g}".replace(".", ","),
        f"{valor:.2f}".replace(".", ","),
        f"{valor:g}",
        f"{valor:.2f}",
    }
    trecho_norm = _normalizar_texto(trecho)
    return any(_normalizar_texto(v) in trecho_norm for v in variantes)


def _valor_duracao_em_trecho(valor_anos: float, trecho: str) -> bool:
    """Aceita evidência de duração expressa em meses ou em anos e meses.

    O WALT pode estar declarado como "53 meses" ou "4 anos e 6 meses";
    nesses casos o trecho literal não contém o número em anos (4,42 /
    4,5) e a checagem direta falharia, descartando um valor válido que o
    prompt manda converter. Tolerância de 0,1 ano (~1 mês) cobre o
    arredondamento da conversão.
    """
    texto = _normalizar_texto(trecho)
    # "4 anos e 6 meses" -> 4 + 6/12.
    for anos, meses in re.findall(
        r"(\d+(?:[.,]\d+)?)\s*anos?\s*e\s*(\d+(?:[.,]\d+)?)\s*mes", texto
    ):
        total = float(anos.replace(",", ".")) + float(meses.replace(",", ".")) / 12.0
        if abs(total - valor_anos) <= 0.1:
            return True
    # "53 meses" -> 53/12.
    for meses in re.findall(r"(\d+(?:[.,]\d+)?)\s*mes", texto):
        if abs(float(meses.replace(",", ".")) / 12.0 - valor_anos) <= 0.1:
            return True
    return False


def _evidencia_de(extracao: dict, campo: str):
    for item in extracao.get("evidencias") or []:
        if item.get("campo") == campo:
            return item.get("trecho") or ""
    return None


def validar_extracao(extracao: dict, texto_fonte: str) -> tuple[dict, list[str]]:
    """Valida faixas, coerência e evidências. Campo sem prova vira null.

    Retorna ``(extracao_limpa, problemas)``. Nada aqui "corrige" um valor:
    valor fora da faixa, sem evidência ou com evidência que não existe no
    texto-fonte é descartado e registrado em ``problemas``.
    """
    dados = _normalizar_extracao(extracao)
    texto_norm = _normalizar_texto(texto_fonte or "")
    problemas: list[str] = []

    def descartar(campo, motivo):
        dados[campo] = None
        if campo not in dados["campos_nao_informados"]:
            dados["campos_nao_informados"].append(campo)
        problemas.append(f"{campo}: {motivo}")

    # Fundo de papel não tem WALT de locação nem inquilinos: o prazo da
    # carteira de CRIs não pode ocupar o campo de WALT (caso
    # CVBI11/KNUQ11/KNSC11) e devedores de CRI não são inquilinos.
    if dados["fundo_papel"] and dados["inquilinos"]:
        problemas.append(
            "inquilinos: fundo de papel — devedores de CRI não são inquilinos"
        )
        dados["inquilinos"] = []
    if dados["fundo_papel"] and dados["walt_anos"] is not None:
        if dados["prazo_medio_carteira_cri_anos"] is None:
            dados["prazo_medio_carteira_cri_anos"] = dados["walt_anos"]
            # A evidência acompanha o valor para o campo correto.
            for item in dados["evidencias"]:
                if item.get("campo") == "walt_anos":
                    item["campo"] = "prazo_medio_carteira_cri_anos"
        dados["walt_anos"] = None
        problemas.append(
            "walt_anos: fundo de papel — prazo movido para "
            "prazo_medio_carteira_cri_anos"
        )

    faixas = {
        "walt_anos": (0.0, WALT_MAX_ANOS, "fora da faixa 0–30 anos"),
        "alavancagem_pct": (0.0, ALAVANCAGEM_MAX_PCT, "fora da faixa 0–200%"),
        "vacancia_fisica_pct": (0.0, 100.0, "fora da faixa 0–100%"),
        "vacancia_financeira_pct": (0.0, 100.0, "fora da faixa 0–100%"),
        "prazo_medio_carteira_cri_anos": (0.0, WALT_MAX_ANOS, "fora da faixa 0–30 anos"),
    }
    for campo, (minimo, maximo, motivo) in faixas.items():
        valor = dados[campo]
        if valor is None:
            continue
        if not (minimo < valor <= maximo or (campo.endswith("_pct") and valor == 0.0)):
            descartar(campo, motivo)
            continue
        trecho = _evidencia_de(dados, campo)
        if not trecho:
            descartar(campo, "sem trecho de evidência literal")
        elif trecho and _normalizar_texto(trecho) not in texto_norm:
            descartar(campo, "trecho de evidência não existe no texto-fonte")
        elif not _valor_em_trecho(valor, trecho) and not (
            campo in ("walt_anos", "prazo_medio_carteira_cri_anos")
            and _valor_duracao_em_trecho(valor, trecho)
        ):
            descartar(campo, "trecho de evidência não contém o número informado")

    inquilinos_validos = []
    soma_pct = 0.0
    for item in dados["inquilinos"]:
        pct = item.get("pct_receita")
        if pct is not None and not (0.0 < pct <= 100.0):
            problemas.append(
                f"inquilinos: pct de {item['nome']} fora da faixa 0–100% — pct descartado"
            )
            item = {"nome": item["nome"], "pct_receita": None}
            pct = None
        if pct is not None:
            soma_pct += pct
        inquilinos_validos.append(item)
    if soma_pct > 100.01:
        problemas.append("inquilinos: soma dos % da receita acima de 100% — % descartados")
        inquilinos_validos = [
            {"nome": item["nome"], "pct_receita": None} for item in inquilinos_validos
        ]
    dados["inquilinos"] = inquilinos_validos
    if not inquilinos_validos and "inquilinos" not in dados["campos_nao_informados"]:
        dados["campos_nao_informados"].append("inquilinos")
    return dados, problemas


def _extrair_uma_passada(texto: str, ticker: str, analisar=None) -> dict:
    """Uma extração pela IA real (``modules/module_ia.py``)."""
    if analisar is None:
        from modules.module_ia import analisar_fatos_com_ia

        analisar = analisar_fatos_com_ia
    prompt = montar_prompt_extracao(ticker, texto[:LIMITE_TEXTO_PROMPT])
    resposta = analisar(
        prompt,
        system_prompt=SYSTEM_PROMPT,
        response_format={"type": "json_object"},
        temperature=TEMPERATURA_EXTRACAO,
        falhar_se_indisponivel=True,
    )
    bruto = _limpar_json_resposta(resposta)
    dados, problemas = validar_extracao(bruto, texto)
    if problemas:
        logger.warning("Extração %s com problemas: %s", ticker, "; ".join(problemas))
    return dados


def extrair_dados_gerencial(texto: str, ticker: str, analisar=None) -> dict:
    """Extração simples (uma IA). Use a dupla checagem em produção."""
    return _extrair_uma_passada(texto, ticker, analisar=analisar)


def _numeros_iguais(a, b, tolerancia: float) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= tolerancia


def comparar_extracoes(primeira: dict, segunda: dict) -> tuple[bool, list[str]]:
    """Compara duas extrações independentes dentro das tolerâncias."""
    divergencias: list[str] = []
    for campo, tolerancia in (
        ("walt_anos", TOLERANCIA_WALT_ANOS),
        ("alavancagem_pct", TOLERANCIA_PCT),
        ("vacancia_fisica_pct", TOLERANCIA_PCT),
        ("vacancia_financeira_pct", TOLERANCIA_PCT),
        ("prazo_medio_carteira_cri_anos", TOLERANCIA_WALT_ANOS),
    ):
        if not _numeros_iguais(
            primeira.get(campo), segunda.get(campo), tolerancia
        ):
            divergencias.append(
                f"{campo}: {primeira.get(campo)} vs {segunda.get(campo)}"
            )
    if bool(primeira.get("fundo_papel")) != bool(segunda.get("fundo_papel")):
        divergencias.append(
            f"fundo_papel: {primeira.get('fundo_papel')} vs {segunda.get('fundo_papel')}"
        )
    # Inquilinos são comparados pela chave normalizada: "Grupo Carrefour",
    # "CARREFOUR" e "carrefour s.a." são o mesmo inquilino. O % da receita
    # é comparado por essa mesma chave.
    nomes_1 = {normalizar_nome_inquilino(i.get("nome")) for i in primeira.get("inquilinos") or []}
    nomes_2 = {normalizar_nome_inquilino(i.get("nome")) for i in segunda.get("inquilinos") or []}
    nomes_1.discard("")
    nomes_2.discard("")
    if nomes_1 != nomes_2:
        divergencias.append(f"inquilinos: {sorted(nomes_1)} vs {sorted(nomes_2)}")
    else:
        mapa_2 = {
            normalizar_nome_inquilino(i.get("nome")): i.get("pct_receita")
            for i in segunda.get("inquilinos") or []
        }
        for item in primeira.get("inquilinos") or []:
            chave = normalizar_nome_inquilino(item.get("nome"))
            if not chave:
                continue
            if not _numeros_iguais(
                item.get("pct_receita"), mapa_2.get(chave), TOLERANCIA_INQUILINO_PCT
            ):
                divergencias.append(
                    f"inquilinos[{nome_canonico_inquilino(item.get('nome'))}]: "
                    f"{item.get('pct_receita')} vs {mapa_2.get(chave)}"
                )
    data_1 = str(primeira.get("data_referencia") or "")[:7]
    data_2 = str(segunda.get("data_referencia") or "")[:7]
    if data_1 and data_2 and data_1 != data_2:
        divergencias.append(f"data_referencia: {data_1} vs {data_2}")
    return (not divergencias), divergencias


def extrair_dados_gerencial_dupla(
    texto: str, ticker: str, analisar_dupla=None
) -> tuple[dict, dict]:
    """Duas extrações independentes. Retorna ``(extracao, metadados)``.

    ``metadados`` traz ``status`` (CONCORDANTE/DIVERGENTE), as divergências
    e os provedores/modelos usados. Em divergência, a extração devolvida é
    a primeira, mas NÃO deve ser gravada — o chamador decide.
    """
    if analisar_dupla is None:
        from modules.module_ia import analisar_fatos_com_dupla_ia

        analisar_dupla = analisar_fatos_com_dupla_ia
    prompt = montar_prompt_extracao(ticker, texto[:LIMITE_TEXTO_PROMPT])
    primeira, segunda = analisar_dupla(
        prompt,
        system_prompt=SYSTEM_PROMPT,
        response_format={"type": "json_object"},
        temperature=TEMPERATURA_EXTRACAO,
    )
    dados_1, _ = validar_extracao(
        _limpar_json_resposta(primeira[0]), texto
    )
    dados_2, _ = validar_extracao(
        _limpar_json_resposta(segunda[0]), texto
    )
    acordo, divergencias = comparar_extracoes(dados_1, dados_2)
    metadados = {
        "status": STATUS_CONCORDANTE if acordo else STATUS_DIVERGENTE,
        "divergencias": divergencias,
        "provedor_1": primeira[1],
        "modelo_1": primeira[2],
        "provedor_2": segunda[1],
        "modelo_2": segunda[2],
    }
    return dados_1, metadados


def _validar_alavancagem(bruto: dict, texto_fonte: str) -> tuple[dict, list[str]]:
    """Valida a extração reduzida (só alavancagem). Campo sem prova vira null."""
    bruto = bruto or {}
    dados = {
        "alavancagem_pct": _normalizar_numero(bruto.get("alavancagem_pct")),
        "data_referencia": str(bruto.get("data_referencia") or "").strip() or None,
        "evidencias": [],
        "campos_nao_informados": [],
        "observacao": str(bruto.get("observacao") or "").strip(),
    }
    for item in bruto.get("evidencias") or []:
        if not isinstance(item, dict):
            continue
        campo = str(item.get("campo") or "").strip()
        trecho = str(item.get("trecho") or "").strip()
        if campo and trecho:
            dados["evidencias"].append({"campo": campo, "trecho": trecho})
    for campo in bruto.get("campos_nao_informados") or []:
        campo = str(campo or "").strip()
        if campo and campo not in dados["campos_nao_informados"]:
            dados["campos_nao_informados"].append(campo)
    problemas: list[str] = []
    valor = dados["alavancagem_pct"]
    if valor is None:
        if "alavancagem_pct" not in dados["campos_nao_informados"]:
            dados["campos_nao_informados"].append("alavancagem_pct")
    elif not (0.0 <= valor <= ALAVANCAGEM_MAX_PCT):
        dados["alavancagem_pct"] = None
        if "alavancagem_pct" not in dados["campos_nao_informados"]:
            dados["campos_nao_informados"].append("alavancagem_pct")
        problemas.append("alavancagem_pct: fora da faixa 0–200%")
    else:
        trecho = _evidencia_de(dados, "alavancagem_pct")
        texto_norm = _normalizar_texto(texto_fonte or "")
        if not trecho:
            dados["alavancagem_pct"] = None
            dados["campos_nao_informados"].append("alavancagem_pct")
            problemas.append("alavancagem_pct: sem trecho de evidência literal")
        elif _normalizar_texto(trecho) not in texto_norm:
            dados["alavancagem_pct"] = None
            dados["campos_nao_informados"].append("alavancagem_pct")
            problemas.append(
                "alavancagem_pct: trecho de evidência não existe no texto-fonte"
            )
        elif not _valor_em_trecho(valor, trecho):
            dados["alavancagem_pct"] = None
            dados["campos_nao_informados"].append("alavancagem_pct")
            problemas.append(
                "alavancagem_pct: trecho de evidência não contém o número informado"
            )
    return dados, problemas


def _extrair_alavancagem_uma_passada(texto: str, ticker: str, analisar=None) -> dict:
    """Uma extração reduzida (só alavancagem) pela IA real."""
    if analisar is None:
        from modules.module_ia import analisar_fatos_com_ia

        analisar = analisar_fatos_com_ia
    prompt = montar_prompt_alavancagem(ticker, texto[:LIMITE_TEXTO_PROMPT])
    resposta = analisar(
        prompt,
        system_prompt=SYSTEM_PROMPT,
        response_format={"type": "json_object"},
        temperature=TEMPERATURA_EXTRACAO,
        falhar_se_indisponivel=True,
    )
    bruto = _limpar_json_resposta(resposta)
    dados, problemas = _validar_alavancagem(bruto, texto)
    if problemas:
        logger.warning(
            "Extração de alavancagem %s com problemas: %s",
            ticker, "; ".join(problemas),
        )
    return dados


def comparar_alavancagem(primeira: dict, segunda: dict) -> tuple[bool, list[str]]:
    """Compara duas extrações reduzidas de alavancagem."""
    divergencias: list[str] = []
    if not _numeros_iguais(
        primeira.get("alavancagem_pct"), segunda.get("alavancagem_pct"),
        TOLERANCIA_PCT,
    ):
        divergencias.append(
            f"alavancagem_pct: {primeira.get('alavancagem_pct')} vs {segunda.get('alavancagem_pct')}"
        )
    data_1 = str(primeira.get("data_referencia") or "")[:7]
    data_2 = str(segunda.get("data_referencia") or "")[:7]
    if data_1 and data_2 and data_1 != data_2:
        divergencias.append(f"data_referencia: {data_1} vs {data_2}")
    return (not divergencias), divergencias


def extrair_alavancagem_dupla(
    texto: str, ticker: str, analisar_dupla=None
) -> tuple[dict, dict]:
    """Duas extrações reduzidas independentes (só alavancagem).

    Retorna ``(extracao_reduzida, metadados)`` com o mesmo formato de
    ``extrair_dados_gerencial_dupla``. Em divergência, a extração
    devolvida é a primeira, mas NÃO deve ser gravada — o chamador decide.
    """
    if analisar_dupla is None:
        from modules.module_ia import analisar_fatos_com_dupla_ia

        analisar_dupla = analisar_fatos_com_dupla_ia
    prompt = montar_prompt_alavancagem(ticker, texto[:LIMITE_TEXTO_PROMPT])
    primeira, segunda = analisar_dupla(
        prompt,
        system_prompt=SYSTEM_PROMPT,
        response_format={"type": "json_object"},
        temperature=TEMPERATURA_EXTRACAO,
    )
    dados_1, _ = _validar_alavancagem(
        _limpar_json_resposta(primeira[0]), texto
    )
    dados_2, _ = _validar_alavancagem(
        _limpar_json_resposta(segunda[0]), texto
    )
    acordo, divergencias = comparar_alavancagem(dados_1, dados_2)
    metadados = {
        "status": STATUS_CONCORDANTE if acordo else STATUS_DIVERGENTE,
        "divergencias": divergencias,
        "provedor_1": primeira[1],
        "modelo_1": primeira[2],
        "provedor_2": segunda[1],
        "modelo_2": segunda[2],
    }
    return dados_1, metadados


def _montar_extracao_papel(reduzida: dict, tipo_fundo=None) -> dict:
    """Extração canônica de fundo de papel: só a alavancagem vem da IA.

    WALT, inquilinos e vacância são null — nunca passam pela IA.
    ``fundo_papel`` True faz K/J virarem o aviso na planilha e impede
    qualquer escrita de WALT no Neon.
    """
    return {
        "walt_anos": None,
        "alavancagem_pct": reduzida.get("alavancagem_pct"),
        "inquilinos": [],
        "vacancia_fisica_pct": None,
        "vacancia_financeira_pct": None,
        "prazo_medio_carteira_cri_anos": None,
        "fundo_papel": True,
        "data_referencia": reduzida.get("data_referencia"),
        "evidencias": reduzida.get("evidencias") or [],
        "campos_nao_informados": list(reduzida.get("campos_nao_informados") or []),
        "campos_pulados_papel": list(CAMPOS_NAO_APLICAVEIS_PAPEL),
        "observacao": reduzida.get("observacao") or "",
        "extracao_parcial_papel": True,
        "tipo_fundo": tipo_fundo,
    }


def _fmt_numero(valor: float) -> str:
    """pt-BR com até 2 decimais, sem zeros à direita ("4", "4,47", "19,19")."""
    texto = f"{round(float(valor), 2):.2f}".replace(".", ",")
    if texto.endswith(",00"):
        texto = texto[:-3]
    elif texto.endswith("0"):
        texto = texto[:-1]
    return texto


def formatar_para_planilha(extracao: dict) -> dict:
    """Valores prontos para BD_FIIs (K, L, J, H) ou avisos curtos."""
    dados = _normalizar_extracao(extracao)
    if dados["fundo_papel"]:
        k = AVISO_PAPEL
        j = AVISO_PAPEL
    else:
        k = f"{_fmt_numero(dados['walt_anos'])} anos" if dados["walt_anos"] is not None else AVISO_SEM_DADO
        j = AVISO_SEM_DADO
    if dados["inquilinos"]:
        partes = []
        for item in dados["inquilinos"]:
            if item.get("pct_receita") is not None:
                partes.append(f"{item['nome']} {_fmt_numero(item['pct_receita'])}%")
            else:
                partes.append(item["nome"])
        j = "; ".join(partes)
        if any(item.get("pct_receita") is None for item in dados["inquilinos"]):
            j += " (sem % no gerencial)"
    elif dados["fundo_papel"]:
        j = AVISO_PAPEL
    l = f"{_fmt_numero(dados['alavancagem_pct'])}%" if dados["alavancagem_pct"] is not None else AVISO_SEM_DADO
    h = (
        f"{_fmt_numero(dados['vacancia_fisica_pct'])}%"
        if dados["vacancia_fisica_pct"] is not None
        else None
    )
    return {"K": k, "L": l, "J": j, "H": h}


def _celula_tem_valor(valor) -> bool:
    texto = str(valor or "").strip()
    return bool(texto) and texto not in (
        "Pendente de IA",
        "Não informado / Não aplicável",
        AVISO_SEM_DADO,
        AVISO_PAPEL,
        "",
    )


def _registrar_log(planilha, ticker: str, mensagem: str) -> None:
    try:
        aba_logs = planilha.worksheet("BD_Logs")
        aba_logs.append_row(
            [datetime.now().strftime("%d/%m/%Y %H:%M"), f"FII {ticker} — extração gerencial", mensagem]
        )
    except Exception:
        logger.warning("Não foi possível gravar BD_Logs para %s", ticker, exc_info=True)


def registrar_divergencia(ticker: str, divergencias, planilha=None, abrir_planilha=None) -> str:
    """Deixa a divergência da dupla checagem visível fora do Neon.

    (a) imprime no log da run e no logger; (b) anexa ao
    GITHUB_STEP_SUMMARY quando a variável existe (só há resumo em run
    de GitHub Actions); (c) registra no BD_Logs, reaproveitando
    ``_registrar_log``. Nenhum canal derruba o chamador: falha de um
    deles só gera aviso no log. Retorna o texto registrado.
    """
    linhas = [f"Divergência na dupla checagem — {ticker} (nada foi gravado):"]
    for item in divergencias or []:
        linhas.append(f"  - {item}")
    if not divergencias:
        linhas.append("  - (sem detalhes)")
    texto = "\n".join(linhas)
    logger.warning("%s", texto)
    print(texto)
    resumo_github = os.environ.get("GITHUB_STEP_SUMMARY")
    if resumo_github:
        try:
            with open(resumo_github, "a", encoding="utf-8") as arquivo:
                arquivo.write(f"### ⚠️ Divergência na dupla checagem — {ticker}\n\n")
                for item in divergencias or []:
                    arquivo.write(f"- `{item}`\n")
                arquivo.write("\nNada foi gravado.\n")
        except Exception:
            logger.warning(
                "Não foi possível escrever GITHUB_STEP_SUMMARY para %s",
                ticker, exc_info=True,
            )
    planilha_para_log = planilha
    if planilha_para_log is None and abrir_planilha is not None:
        try:
            planilha_para_log = abrir_planilha()
        except Exception:
            logger.warning(
                "Não foi possível abrir a planilha para registrar a divergência de %s",
                ticker, exc_info=True,
            )
            planilha_para_log = None
    if planilha_para_log is not None:
        _registrar_log(
            planilha_para_log,
            ticker,
            "Divergência na dupla checagem (nada gravado): "
            + "; ".join(str(d) for d in (divergencias or [])),
        )
    return texto


def aplicar_extracao_planilha(
    planilha, ticker: str, extracao: dict, atualizar_vacancia: bool = False
) -> dict:
    """Grava a extração em BD_FIIs sem apagar valor válido por ausência.

    Avisos ("Não informado no gerencial" / "N/A — fundo de papel") só são
    escritos quando a célula ainda não tem valor válido. H (vacância)
    só é escrita com ``atualizar_vacancia=True`` explícito.
    """
    ticker = str(ticker or "").strip().upper()
    valores = formatar_para_planilha(extracao)
    aba = planilha.worksheet("BD_FIIs")
    tickers = [str(t).strip().upper() for t in aba.col_values(1)[1:]]
    if ticker not in tickers:
        return {"ticker": ticker, "gravados": {}, "motivo": "ticker ausente em BD_FIIs"}
    linha = tickers.index(ticker) + 2
    atuais = {}
    for coluna in ("K", "L", "J", "H"):
        try:
            atuais[coluna] = aba.cell(linha, {"K": 11, "L": 12, "J": 10, "H": 8}[coluna]).value
        except Exception:
            atuais[coluna] = None
    atualizacoes = []
    gravados = {}
    for coluna in ("K", "L", "J"):
        novo = valores[coluna]
        if novo in (AVISO_SEM_DADO, AVISO_PAPEL):
            if _celula_tem_valor(atuais.get(coluna)):
                continue  # preserva o valor válido anterior
        atualizacoes.append({"range": f"{coluna}{linha}", "values": [[novo]]})
        gravados[coluna] = novo
    if atualizar_vacancia and valores["H"] is not None:
        atualizacoes.append({"range": f"H{linha}", "values": [[valores["H"]]]})
        gravados["H"] = valores["H"]
    if atualizacoes:
        aba.batch_update(atualizacoes)
    _registrar_log(
        planilha,
        ticker,
        "Extração gerencial aplicada: "
        + ", ".join(f"{c}={v}" for c, v in gravados.items()),
    )
    return {"ticker": ticker, "linha": linha, "gravados": gravados}


def aplicar_aviso_fundo_papel(planilha, ticker: str) -> dict:
    """Escreve "N/A — fundo de papel" em K e J, só onde está "Pendente de IA".

    Não toca em célula com valor válido nem em célula vazia: o aviso só
    limpa a pendência. Não escreve em L (alavancagem) nem em H.
    """
    ticker = str(ticker or "").strip().upper()
    aba = planilha.worksheet("BD_FIIs")
    tickers = [str(t).strip().upper() for t in aba.col_values(1)[1:]]
    if ticker not in tickers:
        return {"ticker": ticker, "gravados": {}, "motivo": "ticker ausente em BD_FIIs"}
    linha = tickers.index(ticker) + 2
    atualizacoes = []
    gravados = {}
    for coluna in ("K", "J"):
        try:
            atual = aba.cell(linha, {"K": 11, "J": 10}[coluna]).value
        except Exception:
            atual = None
        if str(atual or "").strip() == "Pendente de IA":
            atualizacoes.append({"range": f"{coluna}{linha}", "values": [[AVISO_PAPEL]]})
            gravados[coluna] = AVISO_PAPEL
    if atualizacoes:
        aba.batch_update(atualizacoes)
    _registrar_log(
        planilha,
        ticker,
        "Fundo de papel: "
        + (", ".join(f"{c}={v}" for c, v in gravados.items()) if gravados else "nada a atualizar"),
    )
    return {"ticker": ticker, "linha": linha, "gravados": gravados}


def _aplicar_alavancagem_planilha(planilha, ticker: str, alavancagem_pct) -> dict:
    """Grava só a coluna L (alavancagem), sem apagar valor válido.

    Valor presente grava o %; ausente grava "Não informado no gerencial".
    Só escreve quando a célula ainda não tem valor válido.
    """
    ticker = str(ticker or "").strip().upper()
    aba = planilha.worksheet("BD_FIIs")
    tickers = [str(t).strip().upper() for t in aba.col_values(1)[1:]]
    if ticker not in tickers:
        return {"ticker": ticker, "gravados": {}, "motivo": "ticker ausente em BD_FIIs"}
    linha = tickers.index(ticker) + 2
    try:
        atual = aba.cell(linha, 12).value
    except Exception:
        atual = None
    if _celula_tem_valor(atual):
        return {"ticker": ticker, "linha": linha, "gravados": {}}
    novo = (
        f"{_fmt_numero(alavancagem_pct)}%"
        if alavancagem_pct is not None
        else AVISO_SEM_DADO
    )
    aba.batch_update([{"range": f"L{linha}", "values": [[novo]]}])
    return {"ticker": ticker, "linha": linha, "gravados": {"L": novo}}


def _aplicar_extracao_papel_planilha(planilha, ticker: str, extracao: dict) -> dict:
    """Persistência do caminho parcial de fundo de papel em BD_FIIs.

    K e J recebem "N/A — fundo de papel" só onde ainda está "Pendente
    de IA" (``aplicar_aviso_fundo_papel``); L recebe a alavancagem
    extraída (ou o aviso de ausência). H nunca é tocada: vacância não
    se aplica a fundo de papel.
    """
    aviso = aplicar_aviso_fundo_papel(planilha, ticker)
    alavancagem = _aplicar_alavancagem_planilha(
        planilha, ticker, (extracao or {}).get("alavancagem_pct")
    )
    gravados = {**aviso.get("gravados", {}), **alavancagem.get("gravados", {})}
    linha = aviso.get("linha", alavancagem.get("linha"))
    if gravados:
        _registrar_log(
            planilha,
            ticker,
            "Extração gerencial (fundo de papel, só alavancagem): "
            + ", ".join(f"{c}={v}" for c, v in gravados.items()),
        )
    return {"ticker": ticker, "linha": linha, "gravados": gravados}


def ja_tem_extracao(resumo_ia, documento_id_b3: str) -> bool:
    """Dedup: o documento já teve extração concordante registrada?"""
    if isinstance(resumo_ia, str):
        try:
            resumo_ia = json.loads(resumo_ia or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            return False
    if not isinstance(resumo_ia, dict):
        return False
    anterior = resumo_ia.get("extracao_gerencial_dados") or {}
    return (
        str(anterior.get("documento_id_b3") or "") == str(documento_id_b3 or "")
        and anterior.get("status") in (STATUS_CONCORDANTE, STATUS_FUNDO_PAPEL)
    )


def processar_extracao_gerencial(
    ticker: str,
    texto: str,
    documento_id_b3: str,
    nome_documento: str,
    url_pdf: str | None = None,
    planilha=None,
    abrir_planilha=None,
    session_factory=None,
    atualizar_vacancia: bool = True,
    resumo_ia_existente=None,
    analisar_dupla=None,
    analisar=None,
    tipo_fundo=None,
) -> dict:
    """Orquestra extração dupla -> validação -> persistência (Sheets/Neon).

    Não levanta exceção por falha de IA divergente ou de persistência:
    registra o problema no resultado e o chamador decide. A extração
    resultante (com status) deve ser mesclada em ``resumo_ia`` do documento
    pelo chamador, sob a chave ``extracao_gerencial_dados``.

    Trava de fundo de papel POR CAMPO: se ``tipo_fundo`` (ou a coluna B
    do BD_FIIs, quando a planilha está disponível) identifica um fundo
    de papel, WALT, inquilinos e vacância são pulados SEM chamada de IA
    (status ``FUNDO_PAPEL``) e só a alavancagem é extraída, com prompt
    reduzido e dupla checagem; K e J recebem "N/A — fundo de papel" só
    onde ainda está "Pendente de IA" e L recebe a alavancagem. Tipo
    desconhecido é fail-open e extrai tudo normalmente.
    """
    from modules.module_ia import IAIndisponivelError

    ticker = str(ticker or "").strip().upper()
    resultado: dict = {
        "ticker": ticker,
        "documento_id_b3": str(documento_id_b3 or ""),
        "status": None,
        "extracao": None,
        "divergencias": [],
        "problemas": [],
        "planilha": None,
        "neon": None,
    }
    if ja_tem_extracao(resumo_ia_existente, documento_id_b3):
        resultado["status"] = STATUS_JA_PROCESSADO
        return resultado
    if tipo_fundo is None and (planilha is not None or abrir_planilha is not None):
        try:
            planilha_para_tipo = planilha if planilha is not None else abrir_planilha()
            tipo_fundo = tipo_fundo_da_planilha(planilha_para_tipo, ticker)
            if planilha is None:
                planilha = planilha_para_tipo
        except Exception as erro:
            logger.warning(
                "Não foi possível resolver o tipo do FII %s: %s", ticker, erro
            )
            tipo_fundo = None
    eh_papel = eh_fundo_papel(tipo_fundo)
    if not (texto or "").strip():
        resultado["status"] = STATUS_CHECAGEM_UNICA
        resultado["problemas"] = ["texto do relatório vazio — nada extraído"]
        return resultado

    if eh_papel:
        # Caminho parcial: WALT, inquilinos e vacância não se aplicam a
        # fundo de papel e são pulados SEM chamada de IA. Só a
        # alavancagem é extraída, com prompt reduzido e dupla checagem.
        try:
            reduzida, metadados = extrair_alavancagem_dupla(
                texto, ticker, analisar_dupla=analisar_dupla
            )
        except IAIndisponivelError:
            # Só um provedor disponível: extrai uma vez, mas NÃO grava —
            # vai para revisão humana em vez de virar dado oficial.
            logger.warning(
                "Dupla IA indisponível para %s; extração única de alavancagem sem gravação",
                ticker,
            )
            try:
                reduzida = _extrair_alavancagem_uma_passada(
                    texto, ticker, analisar=analisar
                )
            except Exception as erro:
                resultado["status"] = STATUS_CHECAGEM_UNICA
                resultado["problemas"] = [f"IA indisponível: {type(erro).__name__}"]
                return resultado
            resultado.update(
                status=STATUS_CHECAGEM_UNICA,
                extracao=_montar_extracao_papel(reduzida, tipo_fundo),
                problemas=["segunda checagem de IA indisponível — aguardar revisão"],
            )
            resultado["extracao"].update(
                documento_id_b3=str(documento_id_b3 or ""),
                fonte_documento=nome_documento,
                url_pdf=url_pdf,
            )
            return resultado
        except Exception as erro:
            resultado["status"] = STATUS_CHECAGEM_UNICA
            resultado["problemas"] = [f"falha na extração: {type(erro).__name__}: {erro}"]
            return resultado
        extracao = _montar_extracao_papel(reduzida, tipo_fundo)
    else:
        try:
            extracao, metadados = extrair_dados_gerencial_dupla(
                texto, ticker, analisar_dupla=analisar_dupla
            )
        except IAIndisponivelError:
            # Só um provedor disponível: extrai uma vez, mas NÃO grava —
            # vai para revisão humana em vez de virar dado oficial.
            logger.warning("Dupla IA indisponível para %s; extração única sem gravação", ticker)
            try:
                extracao = _extrair_uma_passada(texto, ticker, analisar=analisar)
            except Exception as erro:
                resultado["status"] = STATUS_CHECAGEM_UNICA
                resultado["problemas"] = [f"IA indisponível: {type(erro).__name__}"]
                return resultado
            resultado.update(
                status=STATUS_CHECAGEM_UNICA,
                extracao={**extracao, "documento_id_b3": str(documento_id_b3 or ""),
                          "fonte_documento": nome_documento, "url_pdf": url_pdf},
                problemas=["segunda checagem de IA indisponível — aguardar revisão"],
            )
            return resultado
        except Exception as erro:
            resultado["status"] = STATUS_CHECAGEM_UNICA
            resultado["problemas"] = [f"falha na extração: {type(erro).__name__}: {erro}"]
            return resultado

    extracao = {
        **extracao,
        "documento_id_b3": str(documento_id_b3 or ""),
        "fonte_documento": nome_documento,
        "url_pdf": url_pdf,
    }
    resultado["extracao"] = extracao
    resultado["divergencias"] = metadados.get("divergencias") or []
    if metadados.get("status") == STATUS_DIVERGENTE:
        resultado["status"] = STATUS_DIVERGENTE
        # A divergência precisa ser visível sem acesso ao Neon: log da
        # run, GITHUB_STEP_SUMMARY e BD_Logs (ver registrar_divergencia).
        registrar_divergencia(
            ticker, resultado["divergencias"],
            planilha=planilha, abrir_planilha=abrir_planilha,
        )
        return resultado
    resultado["status"] = STATUS_FUNDO_PAPEL if eh_papel else STATUS_CONCORDANTE

    if planilha is None and abrir_planilha is not None:
        try:
            planilha = abrir_planilha()
        except Exception as erro:
            logger.warning("Não foi possível abrir a planilha para %s: %s", ticker, erro)
            planilha = None
    if planilha is not None:
        try:
            if eh_papel:
                resultado["planilha"] = _aplicar_extracao_papel_planilha(
                    planilha, ticker, extracao
                )
            else:
                resultado["planilha"] = aplicar_extracao_planilha(
                    planilha, ticker, extracao, atualizar_vacancia=atualizar_vacancia
                )
        except Exception as erro:
            logger.warning("Falha ao gravar %s na planilha: %s", ticker, erro, exc_info=True)
            resultado["problemas"].append(f"planilha: {type(erro).__name__}")

    try:
        from pipeline_dados.repositorio_snapshots import (
            persistir_extracao_gerencial_fii,
        )

        valores = formatar_para_planilha(extracao)
        walt = valores["K"] if valores["K"] not in (AVISO_SEM_DADO, AVISO_PAPEL) else None
        alavancagem = valores["L"] if valores["L"] != AVISO_SEM_DADO else None
        if walt is not None or alavancagem is not None:
            resultado["neon"] = persistir_extracao_gerencial_fii(
                ticker,
                walt=walt,
                alavancagem=alavancagem,
                fonte=f"Relatório gerencial {nome_documento}",
                url_origem=url_pdf,
                session_factory=session_factory,
            )
    except Exception as erro:
        logger.warning("Falha ao gravar %s no Neon: %s", ticker, erro, exc_info=True)
        resultado["problemas"].append(f"neon: {type(erro).__name__}")
    return resultado
