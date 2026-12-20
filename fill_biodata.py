import os
import sys
import time
import datetime
import requests
import psycopg2

# Default ke Neon (Railway). Bisa dioverride via env var DATABASE_URL.
NEON_URL = "postgresql://neondb_owner:npg_8otCuifR3SvN@ep-sparkling-thunder-bid8wcdg-pooler.c-5.ap-southeast-1.aws.neon.tech/neondb?sslmode=require"
DATABASE_URL = os.environ.get("DATABASE_URL", NEON_URL)

DB_CONFIG = {
    "dbname": "db_film_service",
    "user": "postgres",
    "password": "55555",
    "host": "localhost",
    "port": 5432
}

WIKI_HEADERS = {
    "User-Agent": "PlaybillStudentProject/1.0 (academic project; contact: student@example.com)"
}

def get_conn():
    if DATABASE_URL:
        return psycopg2.connect(DATABASE_URL)
    return psycopg2.connect(**DB_CONFIG)

def sanitize_date(bd):
    """Ubah 1980-00-00 menjadi 1980-01-01; jika tidak valid -> None."""
    if not bd:
        return None
    parts = str(bd).split("-")
    if len(parts) != 3:
        return None
    y, m, d = parts
    if not y.isdigit() or y == "0000":
        return None
    if m == "00":
        m = "01"
    if d == "00":
        d = "01"
    try:
        datetime.date(int(y), int(m), int(d))
        return f"{y}-{m}-{d}"
    except Exception:
        return None

def wikidata_birth_info(name):
    if not name:
        return None, None
    try:
        r = requests.get(
            "https://www.wikidata.org/w/api.php",
            params={
                "action": "wbsearchentities",
                "search": name, "language": "en", "uselang": "en",
                "type": "item", "limit": 3, "format": "json",
            },
            headers=WIKI_HEADERS, timeout=6,
        )
        results = r.json().get("search", [])
    except Exception:
        return None, None

    if not results:
        return None, None

    for res in results[:3]:
        qid = res.get("id")
        if not qid:
            continue
        try:
            r2 = requests.get(
                "https://www.wikidata.org/w/api.php",
                params={"action": "wbgetentities", "ids": qid, "props": "claims", "format": "json"},
                headers=WIKI_HEADERS, timeout=6,
            )
            claims = r2.json().get("entities", {}).get(qid, {}).get("claims", {})
            birth_date = None
            place_name = None

            if "P569" in claims:
                for claim in claims["P569"]:
                    tv = claim.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("time")
                    if tv:
                        bd = sanitize_date(tv[1:11])
                        if bd:
                            birth_date = bd
                            break

            if birth_date and "P19" in claims:
                for pclaim in claims["P19"]:
                    pq = pclaim.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id")
                    if pq:
                        try:
                            r3 = requests.get(
                                "https://www.wikidata.org/w/api.php",
                                params={"action": "wbgetentities", "ids": pq, "props": "labels",
                                        "languages": "id|en", "format": "json"},
                                headers=WIKI_HEADERS, timeout=6,
                            )
                            labels = r3.json().get("entities", {}).get(pq, {}).get("labels", {})
                            place_name = labels.get("id", {}).get("value") or labels.get("en", {}).get("value")
                            break
                        except Exception:
                            pass

            if birth_date:
                return birth_date, place_name
        except Exception:
            continue

    return None, None

def wikipedia_summary(name):
    if not name:
        return None
    for lang in ("en", "id"):
        try:
            r = requests.get(
                f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{requests.utils.quote(name)}",
                headers=WIKI_HEADERS, timeout=5,
            )
            if r.status_code == 200:
                ext = r.json().get("extract")
                if ext:
                    return ext.strip()
        except Exception:
            pass
    return None

def fill_biodata(limit=100):
    print("Menghubungkan ke database...", flush=True)
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("""
        SELECT a.id_tmdb, a.nama_aktor
        FROM aktor a
        JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
        WHERE b.tanggal_lahir IS NULL OR b.tempat_lahir IS NULL OR b.biografi IS NULL
        ORDER BY a.nama_aktor ASC
        LIMIT %s
    """, (limit,))
    bio_rows = cur.fetchall()

    remaining = max(0, limit - len(bio_rows))
    prod_rows = []
    if remaining > 0:
        cur.execute("""
            SELECT fa.id_tmdb, a.nama_aktor
            FROM film_aktor fa
            JOIN aktor a ON a.id_tmdb = fa.id_tmdb
            LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
            WHERE b.id_tmdb IS NULL
            GROUP BY fa.id_tmdb, a.nama_aktor
            ORDER BY COUNT(*) DESC
            LIMIT %s
        """, (remaining,))
        prod_rows = [(r[0], r[1]) for r in cur.fetchall()]

    rows = list(dict.fromkeys([(r[0], r[1]) for r in bio_rows] + prod_rows))
    print(f"Memproses biodata untuk {len(rows)} aktor...", flush=True)

    saved = 0
    for i, (id_tmdb, nama) in enumerate(rows, 1):
        try:
            bd, bp = wikidata_birth_info(nama)
            bio = wikipedia_summary(nama)
            if bd or bp or bio:
                cur.execute("""
                    INSERT INTO biodata_aktor (id_tmdb, tanggal_lahir, tempat_lahir, biografi)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (id_tmdb) DO UPDATE SET
                        tanggal_lahir = COALESCE(EXCLUDED.tanggal_lahir, biodata_aktor.tanggal_lahir),
                        tempat_lahir = COALESCE(EXCLUDED.tempat_lahir, biodata_aktor.tempat_lahir),
                        biografi = COALESCE(EXCLUDED.biografi, biodata_aktor.biografi)
                """, (id_tmdb, bd, bp, bio))
                conn.commit()
                saved += 1
                print(f"[{i}/{len(rows)}] {nama} -> {bd} · {bp}", flush=True)
            else:
                print(f"[{i}/{len(rows)}] {nama} -> tidak ditemukan", flush=True)
        except Exception as e:
            conn.rollback()
            print(f"[{i}/{len(rows)}] {nama} -> error: {e}", flush=True)
        time.sleep(0.25)

    cur.close()
    conn.close()
    print(f"Selesai. Biodata tersimpan: {saved}", flush=True)

if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    fill_biodata(limit=n)