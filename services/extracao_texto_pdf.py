"""Extração de texto de PDFs de gerenciais com OCR híbrido (item 75).

Problema (verificado no Neon em 09/12/2026, doc GARE11 id_b3 1397612):
o gerencial de out/2026 TEM os dados — WALT 8,77 anos, vacância 0,0%,
11 inquilinos numa tabela e alavancagem — mas o ``texto_extraido``
guardado tem só 14.129 caracteres. A página de visão geral saiu como
sopa de números sem rótulo (o 8,77 está lá, sem nada dizendo que é o
WAULT) e as páginas da tabela de inquilinos não vieram (CARREFOUR e
AIR LIQUIDE não aparecem no texto). A IA, corretamente, se recusou a
adivinhar — o nulo foi honesto, mas o dado existe no PDF.

Causa: a extração atual lê só a camada de texto do PDF (PyPDF2/fitz).
Páginas que são imagem não têm camada de texto e são ignoradas; e a
compactação antiga guardava só início + fim + janela de rendimento,
cortando o meio do documento — justo onde ficam portfólio/inquilinos.

Solução híbrida, sem mudar os prompts da extração nem a regra de não
inventar dados:
1. Camada de texto primeiro (PyMuPDF), página por página.
2. Páginas com pouco ou nenhum texto vão para OCR (Tesseract, ``por``).
   Sem o binário do Tesseract, o caminho degrada para só a camada de
   texto — nunca derruba o processamento do documento.
3. Compactação com janelas ancoradas em palavras-chave (WAULT, vacância,
   inquilinos, alavancagem, rendimento) dentro do mesmo teto de
   caracteres, para o meio do documento não ser cortado.

Este módulo não importa nada do robô (só stdlib + PyMuPDF/PyPDF2/
pytesseract/Pillow, com import preguiçoso) para ser testável isolado.
"""

import re
import shutil

# Página com menos que isso de texto na camada vai para OCR: é página de
# imagem (tabela/foto) ou página quase vazia.
LIMIAR_TEXTO_PAGINA_OCR = 120
DPI_OCR = 200
IDIOMA_OCR = "por"

# Grupos de termos que ancoram as janelas da compactação. A ordem é a
# ordem de prioridade quando o orçamento de caracteres aperta.
GRUPOS_TERMOS_GERENCIAL = (
    ("wault", ("wault", "walt", "prazo médio", "prazo dos contratos")),
    ("vacancia", ("vacância", "vacancia")),
    ("inquilinos", ("inquilino", "locatário", "locatario")),
    ("alavancagem", ("alavancagem", "obrigações financeiras", "endividamento")),
    ("rendimento", ("dividend", "rendimento", "dividend yield")),
)

# Marcadores usados para decidir se um texto novo é "mais rico" que o
# antigo na re-extração de documentos já guardados.
MARCADORES_GERENCIAL = (
    "wault",
    "walt",
    "vacância",
    "vacancia",
    "inquilino",
    "locatário",
    "locatario",
    "alavancagem",
)

# Tamanho mínimo (em caracteres, após normalizar espaços) para um texto
# novo MAIS CURTO que o antigo valer a substituição: abaixo disso, mesmo
# com marcador novo, o texto pode ser só um fragmento de OCR ou uma
# página solta — não vale trocar o guardado por ele.
TAMANHO_MINIMO_TEXTO_RICO = 1000

# Janela (em caracteres) depois de um marcador dentro da qual um número
# conta como "valor do marcador": "WAULT 8,77 anos", "vacância 0,0%",
# "Carrefour 41%". Palavra presente não é dado presente: no GARE11 o
# texto antigo já tinha "wault" (só na definição do rodapé), "inquilino"
# (só numa linha de menu) e "carrefour" (só num parágrafo descritivo),
# sem nenhum valor junto — por isso o teste de palavra sozinha não
# distinguia o texto novo (com a tabela) do antigo e a prova 3 manteve
# o texto antigo mesmo com OCR em 7 páginas (run 48313303895).
JANELA_MARCADOR_VALOR = 40

# Um "valor" depois do marcador: número brasileiro com ou sem casas
# decimais, com ou sem % ("8,77", "0,0%", "41%", "11"). Basta a presença
# do número na janela — o valor exato é problema da extração, não daqui.
_PADRAO_VALOR = re.compile(r"\d[\d.,]*\s*%?")

JANELA_TERMOS = 600

_cache_ocr_disponivel = None


def ocr_disponivel():
    """True quando o Tesseract está instalado e o pytesseract importa."""
    global _cache_ocr_disponivel
    if _cache_ocr_disponivel is None:
        tem_binario = shutil.which("tesseract") is not None
        try:
            import pytesseract  # noqa: F401

            tem_biblioteca = True
        except Exception:
            tem_biblioteca = False
        _cache_ocr_disponivel = bool(tem_binario and tem_biblioteca)
    return _cache_ocr_disponivel


def extrair_texto_pagina_ocr(documento, indice, dpi=DPI_OCR, idioma=IDIOMA_OCR):
    """OCR de uma página (PyMuPDF -> imagem -> Tesseract). Nunca levanta."""
    try:
        import io

        import pytesseract
        from PIL import Image

        pagina = documento.load_page(indice)
        pixmap = pagina.get_pixmap(dpi=int(dpi))
        imagem = Image.open(io.BytesIO(pixmap.tobytes("png")))
        return (pytesseract.image_to_string(imagem, lang=idioma) or "").strip()
    except Exception:
        return ""


def _extrair_com_fitz(pdf_bytes, max_paginas, limite_chars, usar_ocr, ocr_por_pagina):
    import fitz

    documento = fitz.open(stream=pdf_bytes, filetype="pdf")
    # Com o gancho de teste informado, o OCR é considerado disponível:
    # o fake FAZ o papel do Tesseract (no CI não há o binário instalado).
    ocr_ok = True if ocr_por_pagina is not None else (ocr_disponivel() if usar_ocr else False)
    estatisticas = {
        "paginas": len(documento),
        "paginas_com_texto": 0,
        "paginas_ocr": 0,
        "ocr_disponivel": ocr_ok,
    }
    try:
        partes = []
        tamanho = 0
        teto = min(len(documento), max(1, int(max_paginas or 1)))
        for indice in range(teto):
            trecho = (documento.load_page(indice).get_text("text") or "").strip()
            if len(trecho) < LIMIAR_TEXTO_PAGINA_OCR and usar_ocr and ocr_ok:
                # Página de imagem (ou quase vazia): a camada de texto não
                # basta; o OCR lê o que está desenhado na página.
                if ocr_por_pagina is not None:
                    texto_ocr = (ocr_por_pagina(documento, indice) or "").strip()
                else:
                    texto_ocr = extrair_texto_pagina_ocr(documento, indice)
                if len(texto_ocr) > len(trecho):
                    trecho = texto_ocr
                    estatisticas["paginas_ocr"] += 1
            if not trecho:
                continue
            estatisticas["paginas_com_texto"] += 1
            partes.append(trecho)
            tamanho += len(trecho)
            if tamanho >= int(limite_chars):
                break
        return "\n".join(partes), estatisticas
    finally:
        documento.close()


def _extrair_com_pypdf2(pdf_bytes, max_paginas, limite_chars):
    import io

    import PyPDF2

    reader = PyPDF2.PdfReader(io.BytesIO(pdf_bytes))
    estatisticas = {
        "paginas": len(reader.pages),
        "paginas_com_texto": 0,
        "paginas_ocr": 0,
        "ocr_disponivel": False,
    }
    partes = []
    tamanho = 0
    teto = min(len(reader.pages), max(1, int(max_paginas or 1)))
    for indice in range(teto):
        trecho = (reader.pages[indice].extract_text() or "").strip()
        if not trecho:
            continue
        estatisticas["paginas_com_texto"] += 1
        partes.append(trecho)
        tamanho += len(trecho)
        if tamanho >= int(limite_chars):
            break
    return "\n".join(partes), estatisticas


def extrair_texto_pdf_completo(
    pdf_bytes,
    max_paginas=80,
    limite_chars=400_000,
    usar_ocr=True,
    ocr_por_pagina=None,
):
    """Texto completo do PDF, com OCR nas páginas de imagem.

    Devolve ``(texto, estatisticas)``. ``ocr_por_pagina`` é um gancho de
    teste: quando informado, é chamado no lugar do Tesseract real.
    Nunca levanta exceção: PDF inválido ou falha total devolve "".
    """
    estatisticas_vazias = {
        "paginas": 0,
        "paginas_com_texto": 0,
        "paginas_ocr": 0,
        "ocr_disponivel": False,
    }
    if not pdf_bytes:
        return "", dict(estatisticas_vazias)
    try:
        return _extrair_com_fitz(
            pdf_bytes, max_paginas, limite_chars, usar_ocr, ocr_por_pagina
        )
    except Exception:
        pass
    try:
        return _extrair_com_pypdf2(pdf_bytes, max_paginas, limite_chars)
    except Exception:
        return "", dict(estatisticas_vazias)


def trechos_palavras_chave(texto, grupos=GRUPOS_TERMOS_GERENCIAL, janela=JANELA_TERMOS,
                           max_janelas_por_grupo=2):
    """Janelas do texto em torno das ocorrências de cada grupo.

    A âncora é a ocorrência COM valor (número por perto, ver
    ``_marcador_tem_valor``): no GARE11 a primeira ocorrência de
    "wault" é a definição do rodapé, a de "inquilino" é uma linha de
    menu e a de "vacância" é um cabeçalho sem números — janelas
    ancoradas nelas não trazem dado nenhum e ainda eram descartadas na
    deduplicação, enquanto a tabela do meio nunca ganhava janela. Quando
    nenhuma ocorrência do grupo tem valor, usa-se a primeira ocorrência.
    Até ``max_janelas_por_grupo`` janelas por grupo, sem sobrepor a
    janela já escolhida do grupo (tabelas longas, como a de inquilinos,
    podem precisar da segunda).

    Devolve ``[(rotulo, trecho), ...]`` na ordem em que as janelas
    aparecem no documento. Grupos sem ocorrência são ignorados.
    """
    bruto = str(texto or "")
    if not bruto:
        return []
    lower = bruto.lower()
    achados = []
    for rotulo, termos in grupos:
        # Todas as ocorrências do grupo, com o tamanho do termo que
        # casou (o valor tem que vir depois do termo).
        ocorrencias = []
        for termo in termos:
            termo_lower = str(termo).lower()
            inicio = 0
            while True:
                indice = lower.find(termo_lower, inicio)
                if indice < 0:
                    break
                ocorrencias.append((indice, len(termo_lower)))
                inicio = indice + len(termo_lower)
        if not ocorrencias:
            continue
        ocorrencias.sort()
        escolhidas = []  # (inicio_janela, fim_janela)
        for indice, tamanho_termo in ocorrencias:
            if len(escolhidas) >= max(1, int(max_janelas_por_grupo)):
                break
            trecho_valor = lower[
                indice + tamanho_termo:
                indice + tamanho_termo + JANELA_MARCADOR_VALOR
            ]
            if not _PADRAO_VALOR.search(trecho_valor):
                continue
            inicio_janela = max(0, indice - 80)
            fim_janela = min(len(bruto), indice + int(janela))
            if any(
                inicio_janela < fim_escolhido and fim_janela > inicio_escolhido
                for inicio_escolhido, fim_escolhido in escolhidas
            ):
                continue
            escolhidas.append((inicio_janela, fim_janela))
        if not escolhidas:
            # Nenhuma ocorrência com valor: primeira ocorrência, como antes.
            indice = ocorrencias[0][0]
            escolhidas.append(
                (max(0, indice - 80), min(len(bruto), indice + int(janela)))
            )
        for inicio_janela, fim_janela in escolhidas:
            trecho = " ".join(bruto[inicio_janela:fim_janela].split())
            if trecho:
                achados.append((inicio_janela, rotulo, trecho))
    achados.sort(key=lambda item: item[0])
    return [(rotulo, trecho) for _pos, rotulo, trecho in achados]


def compactar_texto_gerencial(texto, limite=15000):
    """Compacta o texto do gerencial no teto, sem cortar o meio.

    Guarda início (35%) + fim (35%) + janelas ancoradas em palavras-chave
    (30%): WAULT, vacância, inquilinos, alavancagem, rendimento. Texto
    curto passa intacto; texto cortado carrega o marcador "[...]".
    """
    bruto = " ".join(str(texto or "").split())
    if not bruto:
        return ""
    if len(bruto) <= int(limite):
        return bruto
    teto = int(limite)
    cabeca_chars = int(teto * 0.35)
    cauda_chars = int(teto * 0.35)
    inicio = bruto[:cabeca_chars].rstrip()
    fim = bruto[-cauda_chars:].lstrip()
    janelas = []
    for _rotulo, trecho in trechos_palavras_chave(bruto):
        # Deduplicação por conteúdo inteiro, não pelo prefixo: o defeito
        # do GARE11 era o núcleo (primeiros 60 caracteres) da janela
        # ancorada no sumário/menu aparecer no início/fim, o que
        # descartava a janela — e a tabela do meio nunca ganhava outra.
        # Só descarta quando a janela inteira já está no início, no fim
        # ou numa janela já mantida.
        if trecho in inicio or trecho in fim:
            continue
        if any(trecho in existente for existente in janelas):
            continue
        janelas.append(trecho)
    separador = "\n\n[...]\n\n"
    orcamento_janelas = max(0, teto - len(inicio) - len(fim) - len(separador) * 2)
    if janelas:
        teto_janela = max(200, orcamento_janelas // len(janelas))
        janelas = [trecho[:teto_janela].rstrip() for trecho in janelas]
        partes = [inicio] + janelas + [fim]
    else:
        partes = [inicio, fim]
    return separador.join(partes)[:teto]


def _indice_ocorrencia_com_valor(texto_lower, marcador, janela=JANELA_MARCADOR_VALOR):
    """Índice da primeira ocorrência do marcador seguida de um número.

    -1 quando nenhuma ocorrência tem valor por perto. É o mesmo critério
    de ``_marcador_tem_valor``, mas devolvendo a posição — é ele que
    ancora as janelas de ``trechos_palavras_chave`` na ocorrência COM
    valor (item 75, GARE11).
    """
    inicio = 0
    while True:
        indice = texto_lower.find(marcador, inicio)
        if indice < 0:
            return -1
        trecho = texto_lower[
            indice + len(marcador) : indice + len(marcador) + int(janela)
        ]
        if _PADRAO_VALOR.search(trecho):
            return indice
        inicio = indice + len(marcador)


def _marcador_tem_valor(texto_lower, marcador, janela=JANELA_MARCADOR_VALOR):
    """True quando o marcador aparece seguido de um número na janela.

    Procura todas as ocorrências do marcador e verifica se alguma tem um
    número (ver ``_PADRAO_VALOR``) nos próximos ``janela`` caracteres.
    """
    return _indice_ocorrencia_com_valor(texto_lower, marcador, janela) >= 0


def _marcador_com_valor_novo(novo_lower, antigo_lower):
    """True quando algum marcador ganha valor no texto novo.

    Um marcador conta quando aparece com número por perto no texto novo
    e não aparece assim em nenhuma ocorrência no texto antigo.
    """
    return any(
        _marcador_tem_valor(novo_lower, marcador)
        and not _marcador_tem_valor(antigo_lower, marcador)
        for marcador in MARCADORES_GERENCIAL
    )


def texto_mais_rico(novo, antigo, margem=1.2):
    """True quando o texto novo vale substituir o antigo guardado.

    Vale quando é ao menos ``margem`` vezes maior, ou quando traz um
    marcador gerencial (WAULT, vacância, inquilino, alavancagem) que o
    antigo não tinha — mesmo sendo mais curto que o antigo, desde que
    tenha o tamanho mínimo. "Ter o marcador" aqui vale em dois sentidos:
    a palavra aparece no novo e não no antigo, ou a palavra já existia
    no antigo mas só no novo vem acompanhada de um valor por perto
    ("WAULT 8,77 anos", "vacância 0,0%"). Caso do GARE11: o texto
    antigo já tinha "wault" (só na definição do rodapé), "inquilino"
    (só numa linha de menu) e "carrefour" (só num parágrafo descritivo),
    sem nenhum valor junto — o texto novo com OCR saiu mais curto
    (10.507 contra 14.129 caracteres) mas com a tabela de inquilinos, e
    o teste de palavra sozinha não via diferença nenhuma. Texto novo
    minúsculo nunca substitui o guardado, mesmo com marcador: pode ser
    um fragmento de OCR.
    """
    novo_limpo = " ".join(str(novo or "").split())
    antigo_limpo = " ".join(str(antigo or "").split())
    if not novo_limpo:
        return False
    if not antigo_limpo:
        return True
    if len(novo_limpo) >= len(antigo_limpo) * float(margem):
        return True
    novo_lower = novo_limpo.lower()
    antigo_lower = antigo_limpo.lower()
    marcador_novo = any(
        marcador in novo_lower and marcador not in antigo_lower
        for marcador in MARCADORES_GERENCIAL
    ) or _marcador_com_valor_novo(novo_lower, antigo_lower)
    if len(novo_limpo) > len(antigo_limpo):
        return marcador_novo
    return marcador_novo and len(novo_limpo) >= TAMANHO_MINIMO_TEXTO_RICO
