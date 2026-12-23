"""Fontes aprovadas por ticker. Não usar URLs recebidas de PDFs ou do bot."""
import io
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

SITES = {"GGRC11": "www.ggrc11.com.br", "TRXF11": "www.trxf11.com.br"}
GESTORAS = {"KNCR11": "kinea.com.br", "KNSC11": "kinea.com.br",
            "KNRI11": "kinea.com.br", "GARE11": "guardian-asset.com"}
LIMITE = 2 * 1024 * 1024


class Logos(HTMLParser):
    def __init__(self):
        super().__init__()
        self.imagens = []

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        src = a.get("src", "")
        if tag == "img" and src and "logo" in (src + a.get("class","") + a.get("alt","")).lower():
            self.imagens.append(src)


def _ler(url):
    with requests.get(url, stream=True, allow_redirects=False, timeout=(4, 10)) as r:
        if r.status_code != 200:
            return None
        raw = bytearray()
        for bloco in r.iter_content(32768):
            if len(raw) + len(bloco) > LIMITE:
                return None
            raw.extend(bloco)
        return bytes(raw)


def _site(ticker, ler):
    host = SITES.get(ticker)
    if not host:
        return None
    base = "https://" + host + "/"
    pagina = ler(base)
    if not pagina:
        return None
    parser = Logos()
    parser.feed(pagina.decode("utf-8", "ignore"))
    for src in parser.imagens[:6]:
        url = urljoin(base, src)
        partes = urlsplit(url)
        if partes.scheme == "https" and partes.netloc == host and ticker.lower() in partes.path.lower():
            raw = ler(url)
            if raw:
                return raw
    return None


def validar(raw, gestora=False):
    if not raw or len(raw) > LIMITE:
        return None
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG","JPEG","WEBP"]) as img:
            if min(img.size) < 32 or max(img.size) > 3000 or getattr(img, "is_animated", False):
                return None
            imagem = img.convert("RGBA")
        if not imagem.getbbox() or all(a == b for a, b in imagem.getextrema()):
            return None
        if gestora:
            selo = Image.new("RGBA", (256,256), "white")
            logo = ImageOps.contain(imagem,(228,186))
            selo.alpha_composite(logo, ((256-logo.width)//2,(208-logo.height)//2))
            draw = ImageDraw.Draw(selo)
            draw.rectangle((0,208,255,255),fill="#1B2E1C")
            draw.text((128,232),"GESTORA",font=ImageFont.load_default(size=26),fill="white",anchor="mm")
            imagem = selo
        imagem.thumbnail((512,512))
        out = io.BytesIO()
        imagem.save(out, format="PNG")
        return out.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def alternativa(ticker, token, ler=_ler):
    if not re.fullmatch("[A-Z0-9]{4,6}11", ticker):
        return None, None
    try:
        logo = validar(_site(ticker, ler))
        if logo:
            return logo, "site_fundo"
    except (requests.RequestException, ValueError):
        pass
    dominio = GESTORAS.get(ticker)
    if dominio and token:
        try:
            raw = ler(f"https://img.logo.dev/{dominio}?token={token}&size=256&format=png&fallback=404")
            logo = validar(raw, gestora=True)
            if logo:
                return logo, "gestora"
        except (requests.RequestException, ValueError):
            pass
    return None, None
