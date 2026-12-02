import os
import re
import sys
import json
import hashlib
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

# ---------------------------------------------------------------
# CONFIGURAZIONE
# ---------------------------------------------------------------

# I siti da controllare. Se un indirizzo non esiste, viene saltato
# senza problemi (l'errore resta scritto nel log di GitHub).
SITI = [
    "https://vividigital.it",
    "https://percorso.vividigital.it",
    "https://matchedbetting.vividigital.it",
    "https://matchbetting.vividigital.it",
]

# Lo script segue solo link che finiscono con questo dominio,
# quindi trova da solo anche eventuali altri sottodomini.
DOMINIO = "vividigital.it"

# Dopo aver letto la sitemap, segue anche i link trovati nelle pagine
# (1 = un giro in piu). Serve a trovare pagine che non sono in sitemap.
LIVELLI_LINK = 1

# Massimo di pagine controllate a ogni giro (tutti i siti insieme)
MAX_PAGINE = 500

# Parole che, se compaiono nuove nel codice di una pagina, fanno scattare
# l'avviso "possibile Babbo Natale"
PAROLE = [
    "babbo", "natale", "santa", "billy", "hai trovato", "regalo",
    "xmas", "christmas", "cappello", "epifania", "giorni gratis",
]

# Se il NOME di una immagine nuova contiene una di queste parole,
# scatta lo stesso avviso urgente
NOMI_SOSPETTI = [
    "babbo", "natale", "santa", "billy", "xmas", "christmas",
    "cappello", "epifania",
]

ESTENSIONI_NO = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif", ".ico",
    ".pdf", ".zip", ".mp4", ".mp3", ".css", ".js", ".xml", ".json",
    ".woff", ".woff2", ".ttf", ".doc", ".docx", ".xls", ".xlsx",
)
PERCORSI_NO = ("/feed", "/wp-json", "/wp-admin", "/wp-login", "/xmlrpc", "/wp-content/")

TOKEN = os.environ.get("TG_TOKEN", "")
CHAT = os.environ.get("TG_CHAT", "")
STATO = "stato.json"

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept-Language": "it-IT,it;q=0.9",
}

RE_IMG = re.compile(
    r'[^\s"\'()<>,=\\]+?\.(?:png|jpe?g|gif|webp|svg|avif)(?=[\s"\'()<>,?#\\&;]|$)',
    re.I,
)
RE_DATA_IMG = re.compile(r'data:image/[a-z+.\-]+;base64,[A-Za-z0-9+/=]{200,}')


# ---------------------------------------------------------------
# FUNZIONI DI SERVIZIO
# ---------------------------------------------------------------

def scarica(url):
    """Scarica una pagina. Restituisce (url_finale, tipo, testo) oppure None."""
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            tipo = r.headers.get("Content-Type", "")
            dati = r.read(3000000)
            return r.geturl(), tipo, dati.decode("utf-8", errors="ignore")
    except Exception as e:
        print("errore", url, e)
        return None


def normalizza(url):
    """Pulisce l'indirizzo. Restituisce None se non e' una pagina da controllare."""
    try:
        p = urllib.parse.urlsplit(url.strip())
    except Exception:
        return None
    if p.scheme not in ("http", "https"):
        return None
    host = p.netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    if not (host == DOMINIO or host.endswith("." + DOMINIO)):
        return None
    path = p.path or "/"
    low = path.lower()
    if low.endswith(ESTENSIONI_NO):
        return None
    if any(x in low for x in PERCORSI_NO):
        return None
    return "https://" + host + path


def estrai_link(html, base):
    trovati = set()
    for h in re.findall(r'href\s*=\s*["\']([^"\'#]+)', html, flags=re.I):
        u = normalizza(urllib.parse.urljoin(base, h.strip()))
        if u:
            trovati.add(u)
    return trovati


def estrai_immagini(html, base):
    testo = html.replace("\\/", "/")
    out = set()
    for m in RE_IMG.findall(testo):
        if m.startswith("data:"):
            continue
        u = urllib.parse.urljoin(base, m)
        u = u.split("?")[0].split("#")[0]  # tolgo ?ver=123 ecc.
        out.add(u)
    for m in RE_DATA_IMG.findall(testo):
        out.add("data:" + hashlib.sha1(m.encode()).hexdigest()[:12])
    return out


def trova_parole(html):
    t = html.lower()
    return {p for p in PAROLE if p in t}


def nome_img(u):
    return u.rsplit("/", 1)[-1]


def sospetta(u):
    n = nome_img(u).lower()
    return any(k in n for k in NOMI_SOSPETTI)


def url_sitemap(sito):
    """Legge le sitemap di un sito e restituisce le pagine elencate."""
    base = sito.rstrip("/")
    candidati = []
    r = scarica(base + "/robots.txt")
    if r:
        for riga in r[2].splitlines():
            if riga.lower().startswith("sitemap:"):
                candidati.append(riga.split(":", 1)[1].strip())
    candidati += [
        base + "/wp-sitemap.xml",
        base + "/sitemap_index.xml",
        base + "/sitemap.xml",
    ]
    visti = set()
    pagine = set()

    def leggi(url, livello=0):
        if url in visti or livello > 3 or len(pagine) > MAX_PAGINE:
            return
        visti.add(url)
        r = scarica(url)
        if not r:
            return
        try:
            root = ET.fromstring(r[2].encode("utf-8"))
        except Exception:
            return
        locs = [
            e.text.strip() for e in root.iter()
            if e.tag.split("}")[-1] == "loc" and e.text
        ]
        if root.tag.split("}")[-1] == "sitemapindex":
            for l in locs:
                leggi(l, livello + 1)
        else:
            for l in locs:
                u = normalizza(l)
                if u:
                    pagine.add(u)

    for c in candidati:
        leggi(c)
    return pagine


def scansiona():
    """Trova tutte le pagine e restituisce {url: (parole, immagini)}."""
    iniziali = set()
    for sito in SITI:
        s = url_sitemap(sito)
        print("sitemap", sito, len(s), "pagine")
        iniziali |= s
        h = normalizza(sito)
        if h:
            iniziali.add(h)

    risultati = {}
    da_fare = set(iniziali)
    for _ in range(LIVELLI_LINK + 1):
        lista = sorted(u for u in da_fare if u not in risultati)
        lista = lista[: max(0, MAX_PAGINE - len(risultati))]
        if not lista:
            break
        with ThreadPoolExecutor(max_workers=8) as ex:
            scaricate = list(ex.map(scarica, lista))
        nuovi = set()
        for url, r in zip(lista, scaricate):
            if not r:
                continue
            finale, tipo, html = r
            if "html" not in tipo.lower() and "<html" not in html[:2000].lower():
                continue
            chiave = normalizza(finale) or url
            if chiave in risultati:
                continue
            risultati[chiave] = (trova_parole(html), estrai_immagini(html, finale))
            nuovi |= estrai_link(html, finale)
        da_fare = nuovi
    return risultati


def telegram(testo):
    for i in range(0, len(testo), 3900):
        dati = json.dumps({
            "chat_id": CHAT,
            "text": testo[i:i + 3900],
            "disable_web_page_preview": True,
        }).encode()
        req = urllib.request.Request(
            "https://api.telegram.org/bot" + TOKEN + "/sendMessage",
            dati,
            {"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=20).read()


def carica_stato():
    if os.path.exists(STATO):
        with open(STATO) as f:
            return json.load(f)
    return {}


def salva_stato(s):
    with open(STATO, "w") as f:
        json.dump(s, f, sort_keys=True, separators=(",", ":"))


def elenco_img(lista, quante=4):
    lista = sorted(lista)
    nomi = [nome_img(x) for x in lista[:quante]]
    extra = " (+" + str(len(lista) - quante) + ")" if len(lista) > quante else ""
    return ", ".join(nomi) + extra


# ---------------------------------------------------------------
# PROGRAMMA PRINCIPALE
# ---------------------------------------------------------------

def main():
    stato = carica_stato()
    vecchie = stato.get("pagine", {})
    primo = not vecchie

    trovate = scansiona()
    if not trovate:
        print("Nessuna pagina scaricata: esco senza cambiare nulla.")
        sys.exit(1)

    nuovo = dict(vecchie)  # le pagine non viste in questo giro restano in memoria
    urgenti, immagini, pagine_nuove = [], [], []

    for url, (parole, img) in sorted(trovate.items()):
        prima = vecchie.get(url)
        nuovo[url] = {"parole": sorted(parole), "img": sorted(img)}
        if primo:
            continue

        if prima is None:
            sosp = [i for i in img if sospetta(i)]
            if parole or sosp:
                urgenti.append(
                    url + "\n(pagina nuova)\nParole: " + (", ".join(sorted(parole)) or "-")
                    + "\nImmagini: " + (elenco_img(sosp) if sosp else "-")
                )
            else:
                pagine_nuove.append(url)
            continue

        parole_nuove = parole - set(prima["parole"])
        img_nuove = img - set(prima["img"])
        sosp = [i for i in img_nuove if sospetta(i)]

        if parole_nuove or sosp:
            urgenti.append(
                url + "\nParole nuove: " + (", ".join(sorted(parole_nuove)) or "-")
                + "\nImmagini nuove: " + (elenco_img(img_nuove) if img_nuove else "-")
            )
        elif img_nuove:
            immagini.append(url + "\n" + elenco_img(img_nuove))

    if primo:
        per_sito = {}
        for u in trovate:
            host = u.split("/")[2]
            per_sito[host] = per_sito.get(host, 0) + 1
        righe = [h + ": " + str(n) + " pagine" for h, n in sorted(per_sito.items())]
        telegram(
            "Monitor Babbo Natale attivo.\nPagine controllate a ogni giro: "
            + str(len(trovate)) + "\n" + "\n".join(righe)
        )
    else:
        messaggi = []
        if urgenti:
            messaggi.append("POSSIBILE BABBO NATALE!\n\n" + "\n\n".join(urgenti[:10]))
        if pagine_nuove:
            messaggi.append("Pagine nuove:\n" + "\n".join(pagine_nuove[:20]))
        if immagini:
            testo = "Immagini cambiate:\n\n" + "\n\n".join(immagini[:15])
            if len(immagini) > 15:
                testo += "\n\n... e altre " + str(len(immagini) - 15) + " pagine"
            messaggi.append(testo)
        for m in messaggi:
            telegram(m)

    # Salvo lo stato SOLO dopo aver mandato i messaggi: se Telegram
    # non risponde, al giro dopo riprova ad avvisarti.
    salva_stato({"pagine": nuovo})


if __name__ == "__main__":
    main()
