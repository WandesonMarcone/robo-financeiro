import logging
import os
import json
import time

from modules.privacidade import redigir_dados_pessoais

logger = logging.getLogger("robo.ia")


class IAIndisponivelError(RuntimeError):
    """Erro controlado quando nenhum provedor/modelo de IA está disponível."""


_CACHE_MODELOS = {}
_CACHE_TTL_SEGUNDOS = 300

_MODELOS_GROQ = ("openai/gpt-oss-120b", "openai/gpt-oss-20b")
_MODELOS_OPENROUTER = (
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "meta-llama/llama-3.3-70b-instruct",
)
_MODELOS_OPENAI = ("gpt-4o-mini", "gpt-4.1-mini")


def _ids_modelos(resposta):
    itens = getattr(resposta, "data", None) or []
    ids = []
    for item in itens:
        identificador = getattr(item, "id", None)
        if identificador:
            ids.append(str(identificador))
    return set(ids)


def _listar_modelos(provedor, cliente):
    agora = time.monotonic()
    cache = _CACHE_MODELOS.get(provedor)
    if cache and agora - cache["instante"] < _CACHE_TTL_SEGUNDOS:
        return cache["ids"]
    ids = _ids_modelos(cliente.models.list())
    _CACHE_MODELOS[provedor] = {"instante": agora, "ids": ids}
    return ids


def _modelo_configurado(nome_env):
    valor = os.environ.get(nome_env)
    return str(valor).strip() if valor and str(valor).strip() else None


def _escolher_modelo(ids, configurado, preferidos):
    candidatos = []
    if configurado:
        candidatos.append(configurado)
    candidatos.extend(preferidos)
    for candidato in candidatos:
        if candidato in ids:
            return candidato
    # Fallback controlado: só usa modelos de chat conhecidos, nunca embeddings,
    # áudio ou moderação. A ordenação fica a cargo da lista de candidatos acima.
    prefixos = ("gpt-", "openai/gpt-", "meta-llama/", "qwen/")
    proibidos = ("embedding", "moderation", "whisper", "tts", "dall-e")
    elegiveis = sorted(
        modelo for modelo in ids
        if modelo.startswith(prefixos) and not any(x in modelo.lower() for x in proibidos)
    )
    return elegiveis[0] if elegiveis else None


# Teto por provedor (auditoria 15/12/2026, item f): a cadeia ja tenta o
# proximo provedor em caso de falha, entao retry interno do SDK so somava
# espera. Com timeout de 30s e sem retry, o pior caso da cadeia de 3
# provedores fica limitado (~90s) em vez de travar indefinidamente.
_TIMEOUT_PROVEDOR_SEGUNDOS = 30.0


def _clientes_configurados():
    clientes = {}
    groq_key = os.environ.get("GROQ_API_KEY")
    openai_key = os.environ.get("OPENAI_API_KEY")
    openrouter_key = os.environ.get("OPENROUTER_API_KEY")

    if groq_key:
        try:
            from groq import Groq
            clientes["groq"] = Groq(
                api_key=groq_key,
                timeout=_TIMEOUT_PROVEDOR_SEGUNDOS,
                max_retries=0,
            )
        except Exception:
            pass

    try:
        from openai import OpenAI
    except Exception:
        OpenAI = None

    if OpenAI and openrouter_key:
        try:
            clientes["openrouter"] = OpenAI(
                api_key=openrouter_key,
                base_url="https://openrouter.ai/api/v1",
                timeout=_TIMEOUT_PROVEDOR_SEGUNDOS,
                max_retries=0,
            )
        except Exception:
            pass
    if OpenAI and openai_key:
        try:
            clientes["openai"] = OpenAI(
                api_key=openai_key,
                timeout=_TIMEOUT_PROVEDOR_SEGUNDOS,
                max_retries=0,
            )
        except Exception:
            pass
    return clientes


def _modelos_disponiveis(clientes):
    configuracoes = {
        "groq": ("GROQ_MODEL", _MODELOS_GROQ),
        "openrouter": ("OPENROUTER_MODEL", _MODELOS_OPENROUTER),
        "openai": ("OPENAI_MODEL", _MODELOS_OPENAI),
    }
    resultados = {}
    for provedor, cliente in clientes.items():
        nome_env, preferidos = configuracoes[provedor]
        try:
            ids = _listar_modelos(provedor, cliente)
            modelo = _escolher_modelo(
                ids, _modelo_configurado(nome_env), preferidos
            )
            resultados[provedor] = {"modelo": modelo, "ids": ids}
        except Exception as erro:
            resultados[provedor] = {
                "modelo": None,
                "ids": set(),
                "erro": type(erro).__name__,
            }
    return resultados


def status_provedores_ia():
    """Retorna status seguro dos provedores, sem expor chaves ou mensagens sensíveis."""
    clientes = _clientes_configurados()
    configuracoes = {
        "groq": ("Groq", "GROQ_API_KEY"),
        "openrouter": ("OpenRouter", "OPENROUTER_API_KEY"),
        "openai": ("OpenAI", "OPENAI_API_KEY"),
    }
    modelos = _modelos_disponiveis(clientes)
    resultado = []
    for provedor, (rotulo, chave_env) in configuracoes.items():
        if provedor not in clientes:
            resultado.append({
                "provedor": rotulo,
                "status": "NAO_CONFIGURADO",
                "modelo": _modelo_configurado(
                    {"groq": "GROQ_MODEL", "openrouter": "OPENROUTER_MODEL", "openai": "OPENAI_MODEL"}[provedor]
                ),
                "variavel": chave_env,
            })
            continue
        dados = modelos.get(provedor) or {}
        if dados.get("modelo"):
            resultado.append({
                "provedor": rotulo,
                "status": "ACESSO_VALIDADO",
                "modelo": dados["modelo"],
                "variavel": chave_env,
            })
        else:
            resultado.append({
                "provedor": rotulo,
                "status": "MODELO_INDISPONIVEL",
                "modelo": _modelo_configurado(
                    {"groq": "GROQ_MODEL", "openrouter": "OPENROUTER_MODEL", "openai": "OPENAI_MODEL"}[provedor]
                ),
                "variavel": chave_env,
                "erro": dados.get("erro"),
            })
    return resultado


def analisar_fatos_com_ia(
    prompt: str,
    system_prompt: str = "Você é um analista financeiro institucional sênior.",
    response_format=None,
    falhar_se_indisponivel=False,
    provedores_excluidos=None,
    retornar_metadados=False,
    temperature=0.1,
) -> str:
    """Executa a cadeia de provedores usando apenas modelos ativos."""
    clientes = _clientes_configurados()
    modelos = _modelos_disponiveis(clientes)
    excluidos = {str(x).lower() for x in (provedores_excluidos or ())}
    fila_modelos = [
        ("groq", modelos.get("groq", {}).get("modelo")),
        ("openrouter", modelos.get("openrouter", {}).get("modelo")),
        ("openai", modelos.get("openai", {}).get("modelo")),
    ]
    ultimo_erro = None

    for provedor, modelo in fila_modelos:
        cliente = clientes.get(provedor)
        if provedor in excluidos or not cliente or not modelo:
            continue
        try:
            argumentos = {
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                "model": modelo,
                "temperature": temperature,
            }
            if response_format is not None:
                argumentos["response_format"] = response_format
            response = cliente.chat.completions.create(**argumentos)
            conteudo = response.choices[0].message.content
            if retornar_metadados:
                return conteudo, provedor, modelo
            return conteudo
        except Exception as erro:
            ultimo_erro = f"{provedor}:{modelo}:{type(erro).__name__}"
            continue

    if falhar_se_indisponivel:
        raise IAIndisponivelError(
            "Nenhum provedor/modelo de IA disponível para esta operação."
        )
    return f"❌ Erro crítico na IA. Último erro: {ultimo_erro or 'nenhum provedor configurado'}"


def analisar_fatos_com_dupla_ia(
    prompt: str,
    system_prompt: str = "Você é um analista financeiro institucional sênior.",
    response_format=None,
    temperature=0.1,
):
    """Executa duas opiniões independentes e informa os provedores usados.

    A segunda tentativa exclui o provedor da primeira. Se só houver um
    provedor/modelo configurado, a resposta fica explicitamente incompleta;
    nenhum consenso é fabricado.
    """
    primeira = analisar_fatos_com_ia(
        prompt,
        system_prompt=system_prompt,
        response_format=response_format,
        falhar_se_indisponivel=True,
        retornar_metadados=True,
        temperature=temperature,
    )
    _, provedor_1, _modelo_1 = primeira
    segunda = analisar_fatos_com_ia(
        prompt,
        system_prompt=system_prompt,
        response_format=response_format,
        falhar_se_indisponivel=True,
        provedores_excluidos={provedor_1},
        retornar_metadados=True,
        temperature=temperature,
    )
    return primeira, segunda


_TERMOS_RENDIMENTO = (
    "dividend yield",
    "dividend",
    "rendiment",
    "yield",
    " dy",
    "provento",
    "distribuicao",
    "distribuição",
    "r$/cota",
    "por cota",
)


def _data_doc_ia(doc):
    return getattr(doc, "data_publicacao", None) or getattr(doc, "id", 0) or 0


def _eh_tipo_fii(tipo):
    valor = getattr(tipo, "value", tipo)
    texto = str(valor or "").strip().lower()
    return texto.startswith("fii") or texto.endswith("fii")


def selecionar_docs_ia(docs, tipo=""):
    """Prioriza o ultimo Relatorio Gerencial do FII; senao os 5 mais recentes."""
    lista = list(docs or [])
    if not lista:
        return []
    lista = sorted(lista, key=_data_doc_ia, reverse=True)
    if _eh_tipo_fii(tipo):
        gerenciais = [
            d
            for d in lista
            if "gerencial" in str(getattr(d, "tipo_documento", "") or "").lower()
        ]
        escolhidos = []
        if gerenciais:
            escolhidos.append(gerenciais[0])
        for doc in lista:
            tipo_doc = str(getattr(doc, "tipo_documento", "") or "").lower()
            if "rendiment" in tipo_doc and doc not in escolhidos:
                escolhidos.append(doc)
                break
        if escolhidos:
            return escolhidos
    return lista[:5]


def _trecho_rendimento(texto, janela=500):
    """Recorte do gerencial em torno de DY/dividendo (tabelas costumam vir no fim)."""
    bruto = str(texto or "")
    if not bruto:
        return ""
    lower = bruto.lower()
    melhor = -1
    for termo in _TERMOS_RENDIMENTO:
        idx = lower.find(termo)
        if idx >= 0 and (melhor < 0 or idx < melhor):
            melhor = idx
    if melhor < 0:
        return ""
    ini = max(0, melhor - 80)
    fim = min(len(bruto), melhor + janela)
    return " ".join(bruto[ini:fim].split())


def montar_resumo_docs_ia(docs):
    """Trechos de relatório para a IA interativa, com redação básica.

    E-mails/CPFs/telefones formatados são removidos antes do envio ao
    provedor externo (auditoria 15/12/2026, item e). Não é anonimização
    total: nomes e outros dados em texto livre podem permanecer — os
    relatórios são documentos públicos da B3/CVM.
    """
    partes = []
    for doc in docs or []:
        data = getattr(doc, "data_publicacao", None)
        data_str = data.strftime("%d/%m/%Y") if data else "Sem Data"
        texto = redigir_dados_pessoais(
            str(getattr(doc, "texto_extraido", None) or "")
        )
        if texto:
            conteudo = texto[:3000] + ("..." if len(texto) > 3000 else "")
            trecho = _trecho_rendimento(texto)
            if trecho and trecho not in conteudo:
                conteudo = (
                    "Trecho de rendimento/dividendo:\n"
                    + trecho
                    + "\n\n"
                    + conteudo
                )
        else:
            conteudo = redigir_dados_pessoais(
                str(getattr(doc, "assunto", None) or "Sem informacoes detalhadas.")
            )
        tipo_doc = getattr(doc, "tipo_documento", None) or "Documento"
        partes.append(f"--- {tipo_doc} ({data_str}) ---\n{conteudo}")
    return "\n\n".join(partes) if partes else "Nenhum documento detalhado no banco de dados para este ativo."


def construir_prompt_interativo(ticker: str, tipo: str, topico: str, resumo_docs: str, fatos=None) -> str:
    especie = "FII" if _eh_tipo_fii(tipo) else "acao"
    # Redação também aqui: quem chama pode montar o resumo por outro caminho.
    resumo_docs = redigir_dados_pessoais(resumo_docs)
    linhas_fatos = [
        redigir_dados_pessoais(str(item).strip())
        for item in (fatos or [])
        if str(item).strip()
    ]
    bloco_fatos = "\n".join(f"- {item}" for item in linhas_fatos) or "- nenhum indicador estruturado"
    tarefas = {
        "resumo": (
            "Resumo objetivo. Se for FII, o primeiro bullet DEVE ser o rendimento "
            "(Dividend Yield e/ou dividendo por cota). Extraia do relatorio gerencial "
            "ou dos FATOS; nao invente."
        ),
        "proventos": (
            "Foque em rendimentos. Cite DY e valor por cota extraidos dos FATOS ou do "
            "relatorio gerencial. Se nao houver, diga que a distribuicao nao consta nas fontes."
        ),
        "dividendos": (
            "Foque na politica de dividendos. Cite DY se estiver nos FATOS ou nos docs. "
            "Nao invente valor."
        ),
        "visao": "Descreva o que o fundo faz e os ativos citados nos docs, sem inventar setor.",
        "riscos": "Liste riscos citados nas fontes. Sem inventar.",
        "negocios": "Descreva o modelo de negocios com base nas fontes.",
        "saude": "Resuma a saude financeira so com numeros presentes nas fontes.",
        "parecer": "Parecer curto com base nas fontes. Sem inventar numero.",
    }
    tarefa = tarefas.get(str(topico or "resumo"), tarefas["resumo"])
    regras = (
        "Nao invente numero, setor, inquilino ou imovel. "
        "Se DY/dividendo nao estiver nos FATOS nem nos docs, diga que nao consta. "
        "Maximo 4 bullets. Seja direto."
    )
    return (
        f"Ativo: {ticker} ({especie})\n"
        f"FATOS (planilha; so use se presentes):\n{bloco_fatos}\n\n"
        f"Docs:\n{resumo_docs}\n\n"
        f"Tarefa: {tarefa}\n{regras}"
    )


def _limpar_resumo_painel(texto):
    bruto = str(texto or "").strip()
    if not bruto or bruto.startswith("❌"):
        return ""
    bruto = bruto.replace("```", "").strip().strip('"').strip("'")
    linhas = [ln.strip() for ln in bruto.splitlines() if ln.strip()]
    bruto = " ".join(linhas)
    if not bruto:
        return ""
    partes = []
    atual = []
    for ch in bruto:
        atual.append(ch)
        if ch in ".!?":
            frase = "".join(atual).strip()
            if frase:
                partes.append(frase)
            atual = []
            if len(partes) >= 2:
                break
    if not partes:
        partes = [bruto]
    texto = " ".join(partes).strip()
    if len(texto) > 280:
        texto = texto[:277].rsplit(" ", 1)[0].strip() + "..."
    return texto


def gerar_resumo_painel(ticker: str, tipo: str, fatos) -> str:
    """1-2 frases so com os fatos recebidos. Vazio se nao houver fonte."""
    lista = [str(item).strip() for item in (fatos or []) if str(item).strip()]
    if not lista:
        return ""
    especie = "FII" if _eh_tipo_fii(tipo) else "acao"
    system_prompt = (
        "Voce resume ativos da B3 com base apenas nos fatos fornecidos. "
        "Nao invente setor, segmento, inquilino, imovel, numero ou opiniao. "
        "Se os fatos forem insuficientes, responda exatamente VAZIO."
    )
    prompt = (
        f"Ativo: {ticker} ({especie})\n"
        "Fatos:\n- "
        + "\n- ".join(lista)
        + "\n\nEscreva 1 ou 2 frases corridas, em portugues, descrevendo o que o ativo faz. "
        "Sem markdown, sem titulo, sem repetir o ticker, sem dizer que e um FII/acao de um setor "
        "a menos que isso esteja nos fatos. Nao use a palavra VAZIO se houver fato util."
    )
    bruto = analisar_fatos_com_ia(prompt, system_prompt=system_prompt)
    if str(bruto or "").strip().upper() == "VAZIO":
        return ""
    return _limpar_resumo_painel(bruto)

# --- NOVA FUNÇÃO PARA GERAR O JSON DA IMAGEM ---
def gerar_resumo_fii_para_imagem(ticker: str, texto_pdf: str):
    """Lê o relatório e devolve um JSON puro pronto para virar imagem."""
    texto_pdf = redigir_dados_pessoais(texto_pdf)

    prompt = f"""
    Analise o Relatório do fundo {ticker}. Extraia os dados e retorne EXCLUSIVAMENTE um JSON.
    NÃO use formatação markdown (como ```json).

    TEXTO:
    {texto_pdf}

    ESTRUTURA OBRIGATÓRIA (use null quando o relatório não informar; nunca estime):
    {{
        "manchete": "Resumo principal em até 6 palavras",
        "dividendos": "Resumo do DY ou centavos por cota",
        "vacancia": "Vacância física atual ou null",
        "inadimplencia": "Inadimplência atual ou null",
        "numero_imoveis": 0,
        "segmentos": [],
        "imoveis": ["Imóvel 1", "Imóvel 2"],
        "evidencias": [
            {{"campo": "numero_imoveis", "trecho": "trecho literal curto do relatório"}}
        ],
        "campos_nao_informados": [],
        "vies": "POSITIVO" // POSITIVO, NEGATIVO ou NEUTRO
    }}
    Regras: conte somente imóveis explicitamente informados como pertencentes ao fundo. 
    Não conte imóveis apenas citados como exemplo ou como garantia. Os segmentos devem
    refletir a carteira/objetivo do fundo. Para cada número preenchido, inclua um trecho
    literal curto em evidencias. Se não houver prova, use null ou lista vazia e inclua o
    campo em campos_nao_informados.
    """
    
    # Obrigamos a IA a agir como uma API
    sistema_json = "Você é um servidor de dados. Retorne apenas JSON válido."
    resposta_bruta = analisar_fatos_com_ia(prompt, system_prompt=sistema_json)

    try:
        # Limpa possível sujeira da IA antes de converter para dicionário Python
        limpo = resposta_bruta.replace("```json", "").replace("```", "").strip()
        dados_json = json.loads(limpo)
        return dados_json
    except (json.JSONDecodeError, AttributeError) as e:
        # Nunca imprimir a resposta bruta: ela pode repetir trechos do
        # relatório (e dados pessoais) nos logs do Render.
        logger.warning(
            "IA: falha ao decodificar JSON do resumo de %s (%s, resposta_len=%d)",
            ticker,
            type(e).__name__,
            len(str(resposta_bruta or "")),
        )
        return None
