import pdfplumber
import anthropic
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout  # PlaywrightTimeout used in BNE
import json
import os
import time
import random
import sys
from typing import Dict, List, Optional
import dotenv

dotenv.load_dotenv()

client = anthropic.Anthropic(api_key=os.getenv('ANTHROPIC_API_KEY'))

CACHE_FILE = "jobs_cache.json"
PROFILE_CACHE = "profile_cache.json"
CACHE_TTL = 6 * 3600  # 6 horas

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]

def get_headers() -> Dict[str, str]:
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "es-CL,es;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }

def polite_get(session: requests.Session, url: str, delay: float = None) -> Optional[requests.Response]:
    if delay is None:
        delay = random.uniform(1.5, 3.5)
    time.sleep(delay)
    try:
        response = session.get(url, headers=get_headers(), timeout=10)
        response.raise_for_status()
        return response
    except requests.RequestException as e:
        print(f"  [!] Error al acceder {url}: {e}")
        return None

# --- Cache ---

def load_jobs_cache() -> Optional[List[Dict]]:
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if time.time() - data["timestamp"] < CACHE_TTL:
            age_min = int((time.time() - data["timestamp"]) / 60)
            print(f"[Cache] Usando resultados guardados ({age_min} min de antigüedad).")
            return data["jobs"]
    return None

def save_jobs_cache(jobs: List[Dict]):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump({"timestamp": time.time(), "jobs": jobs}, f, ensure_ascii=False, indent=2)

def load_profile_cache() -> Optional[Dict]:
    if os.path.exists(PROFILE_CACHE):
        with open(PROFILE_CACHE, encoding="utf-8") as f:
            return json.load(f)
    return None

def save_profile_cache(profile: Dict):
    with open(PROFILE_CACHE, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)

# --- PDF & IA ---

def extract_resume_text(pdf_path: str) -> str:
    if not os.path.exists(pdf_path):
        print(f"[!] Archivo no encontrado: {pdf_path}")
        sys.exit(1)
    with pdfplumber.open(pdf_path) as pdf:
        text = ""
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n"
    return text

def analyze_profile_with_ai(resume_text: str) -> Dict[str, str]:
    cached = load_profile_cache()
    if cached:
        print("[Cache] Usando perfil guardado.")
        return cached

    prompt = f"""
    Analiza el siguiente texto de currículum y extrae:
    - job_title: El cargo principal o más reciente.
    - skills: Lista de habilidades clave separadas por comas.
    - experience: Breve resumen de experiencia.

    Texto del currículum:
    {resume_text}

    Responde SOLO con JSON válido, sin texto adicional:
    {{
        "job_title": "string",
        "skills": "string",
        "experience": "string"
    }}
    """
    message = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=400,
        messages=[{"role": "user", "content": prompt}]
    )
    result = message.content[0].text.strip()
    if result.startswith("```"):
        result = result.split("```")[1]
        if result.startswith("json"):
            result = result[4:]
    try:
        profile = json.loads(result)
        save_profile_cache(profile)
        return profile
    except json.JSONDecodeError:
        return {"job_title": "", "skills": "", "experience": ""}

# --- Fuentes de trabajo ---

def query_getonbrd_jobs(session: requests.Session, query: str) -> List[Dict]:
    """GetOnBoard — API pública de búsqueda."""
    url = f"https://www.getonbrd.com/api/v0/search/jobs?query={requests.utils.quote(query)}&per_page=50"
    response = polite_get(session, url, delay=1.0)
    if not response:
        return []
    data = response.json()
    jobs_raw = data.get("data", [])
    normalized = []
    for j in jobs_raw:
        attrs = j.get("attributes", {})
        # La ubicación viene en countries[] o en location_cities
        countries = attrs.get("countries", [])
        location = ", ".join(countries) if countries else "Chile"
        normalized.append({
            "source": "GetOnBoard",
            "title": attrs.get("title", ""),
            "company": "",  # La API de búsqueda no incluye nombre de empresa directamente
            "location": location,
            "url": j.get("links", {}).get("public_url", ""),
            "description": attrs.get("description", ""),
        })
    print(f"  GetOnBoard: {len(normalized)} ofertas encontradas.")
    return normalized

def query_computrabajo_jobs(session: requests.Session, query: str, location: str = "antofagasta") -> List[Dict]:
    """Computrabajo.cl — scraping con requests + BeautifulSoup."""
    slug = query.lower().replace(" ", "-")
    loc_slug = location.lower().replace(" ", "-")
    # URL con location en el path para filtrar por ciudad correctamente
    url = f"https://www.computrabajo.cl/trabajo-de-{slug}-en-{loc_slug}"
    print(f"  Computrabajo: consultando {url}")
    response = polite_get(session, url)
    if not response:
        return []

    soup = BeautifulSoup(response.text, "html.parser")
    articles = soup.find_all("article", class_=lambda c: c and "box_offer" in c)

    jobs = []
    for art in articles[:20]:
        title_tag = art.find("a", class_=lambda c: c and "js-o-link" in c)
        if not title_tag:
            title_tag = art.find(["h2", "h3"])
        title = title_tag.get_text(strip=True) if title_tag else ""

        link_tag = art.find("a", class_=lambda c: c and "js-o-link" in c)
        link = link_tag["href"] if link_tag else ""
        if link and not link.startswith("http"):
            link = "https://cl.computrabajo.com" + link

        company_tag = art.find("a", class_=lambda c: c and "t_ellipsis" in c)
        company = company_tag.get_text(strip=True) if company_tag else ""

        loc_tag = art.find("span", class_=lambda c: c and "mr10" in c)
        loc = loc_tag.get_text(strip=True) if loc_tag else location

        # Filtrar solo ofertas de la ciudad buscada
        if location.lower() not in loc.lower():
            continue

        if title:
            jobs.append({
                "source": "Computrabajo",
                "title": title,
                "company": company,
                "location": loc,
                "url": link,
                "description": "",
            })

    print(f"  Computrabajo: {len(jobs)} ofertas encontradas.")
    return jobs

def query_trabajando_jobs_playwright() -> List[Dict]:
    """Trabajando.cl — bloqueado por Cloudflare Bot Management, omitido."""
    print("  Trabajando.com: omitido (protegido por Cloudflare, requiere browser real).")
    return []

def query_bne_jobs_playwright(query: str, location: str = "Antofagasta") -> List[Dict]:
    """BNE (bne.cl) — Playwright para scraping JS (Underscore.js templates)."""
    url = (
        f"https://www.bne.cl/ofertas?mostrar=empleo"
        f"&numPaginaRecuperar=1&numResultadosPorPagina=20"
        f"&clasificarYPaginar=true&q={requests.utils.quote(query)}"
        f"&region={requests.utils.quote(location)}"
    )
    print(f"  BNE: consultando con Playwright...")
    jobs = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=random.choice(USER_AGENTS),
                locale="es-CL",
            )
            page = context.new_page()
            page.goto(url, timeout=20000, wait_until="domcontentloaded")

            # Esperar que los artículos de oferta aparezcan
            try:
                page.wait_for_selector("article.resultadoOfertas", timeout=10000)
            except PlaywrightTimeout:
                print("  [!] BNE: timeout esperando resultados.")

            time.sleep(2)
            html = page.content()
            browser.close()

        soup = BeautifulSoup(html, "html.parser")
        articles = soup.find_all("article", class_=lambda c: c and "resultadoOfertas" in c)

        for art in articles:
            title_div = art.find(class_="tituloOferta")
            title = title_div.get_text(strip=True) if title_div else ""

            link_tag = art.find("a", href=True)
            link = link_tag["href"] if link_tag else ""
            if link and not link.startswith("http"):
                link = "https://www.bne.cl" + link

            datos = art.find(class_="datosEmpresaOferta")
            company = ""
            loc = location
            if datos:
                divs = datos.find_all("div")
                if len(divs) >= 1:
                    company = divs[0].get_text(strip=True)
                if len(divs) >= 2:
                    loc = divs[1].get_text(strip=True)

            if title:
                jobs.append({
                    "source": "BNE",
                    "title": title,
                    "company": company,
                    "location": loc,
                    "url": link,
                    "description": "",
                })

    except Exception as e:
        print(f"  [!] BNE error: {e}")

    print(f"  BNE: {len(jobs)} ofertas encontradas.")
    return jobs

# --- Filtrado ---

def filter_jobs_by_profile(jobs: List[Dict], profile: Dict[str, str]) -> List[Dict]:
    skills = [s.strip().lower() for s in profile.get("skills", "").split(",") if s.strip()]
    job_title_words = profile.get("job_title", "").lower().split()
    keywords = skills + job_title_words
    keywords = [kw for kw in keywords if len(kw) > 2]

    filtered = []
    for job in jobs:
        title = job.get("title", "").lower()
        description = job.get("description", "").lower()
        if any(kw in title or kw in description for kw in keywords):
            filtered.append(job)
    return filtered

def deduplicate_jobs(jobs: List[Dict]) -> List[Dict]:
    seen = set()
    unique = []
    for job in jobs:
        key = (job.get("title", "").lower().strip(), job.get("company", "").lower().strip())
        if key not in seen:
            seen.add(key)
            unique.append(job)
    return unique

# --- Telegram ---

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

def send_telegram(text: str) -> bool:
    """Envía un mensaje de texto al chat de Telegram configurado."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("  [!] Telegram: TOKEN o CHAT_ID no configurado en .env")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}
    try:
        r = requests.post(url, json=payload, timeout=10)
        r.raise_for_status()
        return True
    except requests.RequestException as e:
        print(f"  [!] Telegram error: {e}")
        return False

def build_telegram_message(matching: List[Dict], total: int) -> str:
    """Construye el mensaje resumido para Telegram."""
    lines = [f"<b>🔍 Buscador de Trabajo — {len(matching)} ofertas compatibles de {total} totales</b>\n"]
    for i, job in enumerate(matching[:15], 1):
        loc = f" · {job['location']}" if job.get("location") else ""
        company = f" · {job['company']}" if job.get("company") else ""
        url = job.get("url", "")
        lines.append(f"{i}. <b>{job['title']}</b>{company}{loc}")
        if url:
            lines.append(f"   <a href=\"{url}\">{url}</a>")
    return "\n".join(lines)

# --- Main ---

def main():
    pdf_path = sys.argv[1] if len(sys.argv) > 1 else None
    if not pdf_path:
        pdfs = [f for f in os.listdir(".") if f.lower().endswith(".pdf")]
        if not pdfs:
            print("[!] No se encontró ningún PDF. Usa: python buscador_job.py curriculum.pdf")
            sys.exit(1)
        pdf_path = pdfs[0]
    print(f"[+] CV: {pdf_path}")

    resume_text = extract_resume_text(pdf_path)
    profile = analyze_profile_with_ai(resume_text)
    print("\n[+] Perfil extraído:")
    print(json.dumps(profile, indent=2, ensure_ascii=False))

    all_jobs = load_jobs_cache()
    if all_jobs is None:
        print("\n[+] Buscando ofertas en 4 fuentes (puede tomar ~30 seg)...")
        job_title = profile.get("job_title", "")
        session = requests.Session()

        all_jobs = []
        all_jobs += query_getonbrd_jobs(session, job_title)
        all_jobs += query_computrabajo_jobs(session, job_title)
        all_jobs += query_trabajando_jobs_playwright()
        all_jobs += query_bne_jobs_playwright(job_title)

        all_jobs = deduplicate_jobs(all_jobs)
        save_jobs_cache(all_jobs)
        print(f"\n[+] Total único encontrado: {len(all_jobs)} ofertas. Guardado en cache.")

    matching = filter_jobs_by_profile(all_jobs, profile)

    print(f"\n[+] {len(matching)} ofertas compatibles (de {len(all_jobs)} totales):\n")
    for i, job in enumerate(matching[:20], 1):
        print(f"{i:2}. [{job['source']}] {job['title']}")
        if job.get("company"):
            print(f"     Empresa: {job['company']}")
        if job.get("location"):
            print(f"     Lugar:   {job['location']}")
        if job.get("url"):
            print(f"     URL:     {job['url']}")
        print()

    if matching:
        print("[+] Enviando resultados a Telegram...")
        msg = build_telegram_message(matching, len(all_jobs))
        ok = send_telegram(msg)
        if ok:
            print("[+] Mensaje enviado a Telegram correctamente.")
    else:
        print("[!] Sin ofertas compatibles — no se envía mensaje.")

if __name__ == "__main__":
    main()
