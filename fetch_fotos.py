import time
import requests
import psycopg2

DB_CONFIG = {
    "dbname": "db_film_service",
    "user": "postgres",
    "password": "55555",
    "host": "localhost",
    "port": 5432
}

FRIEND_API_BASE = "https://move-green-nebulizer.ngrok-free.dev"
FRIEND_HEADERS = {"ngrok-skip-browser-warning": "true"}

HEADERS = {
    "User-Agent": "PlaybillStudentProject/1.0 (academic project; contact: student@example.com)"
}

def wiki_thumb(query, kind="person"):
    if not query:
        return None

    # 1) Judul langsung EN / ID
    for lang in ("en", "id"):
        try:
            r = requests.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "titles": query,
                    "prop": "pageimages",
                    "piprop": "thumbnail",
                    "pithumbsize": 500,
                    "pilicense": "any",   # <-- WAJIB: izinkan poster fair-use
                    "redirects": 1,
                    "format": "json",
                },
                headers=HEADERS,
                timeout=6,
            )
            pages = r.json().get("query", {}).get("pages", {})
            for _, p in pages.items():
                thumb = p.get("thumbnail", {}).get("source")
                if thumb:
                    return thumb
        except Exception:
            pass

    # 2) Fallback search
    try:
        suffix = "actor" if kind == "person" else "film"
        r = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{query} {suffix}",
                "gsrlimit": 1,
                "prop": "pageimages",
                "piprop": "thumbnail",
                "pithumbsize": 500,
                "pilicense": "any",   # <-- WAJIB
                "format": "json",
            },
            headers=HEADERS,
            timeout=6,
        )
        pages = r.json().get("query", {}).get("pages", {})
        for _, p in pages.items():
            thumb = p.get("thumbnail", {}).get("source")
            if thumb:
                return thumb
    except Exception:
        pass

    return None

def ensure_schema(conn):
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS biodata_aktor (
            id_tmdb INT PRIMARY KEY REFERENCES aktor(id_tmdb) ON DELETE CASCADE,
            nama_lengkap TEXT,
            tanggal_lahir DATE,
            tempat_lahir TEXT,
            biografi TEXT,
            kutipan TEXT,
            foto_url TEXT
        )
    """)
    cur.execute("ALTER TABLE biodata_aktor ADD COLUMN IF NOT EXISTS foto_url TEXT")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS film_cache (
            id_film INT PRIMARY KEY,
            judul TEXT,
            tahun_rilis TEXT,
            rating TEXT,
            poster_url TEXT,
            updated_at TIMESTAMP DEFAULT NOW()
        )
    """)
    conn.commit()
    cur.close()

def fill_actor_photos(limit=60):
    print("Menghubungkan ke database...", flush=True)
    conn = psycopg2.connect(**DB_CONFIG)
    ensure_schema(conn)
    cur = conn.cursor()

    cur.execute("""
        SELECT a.id_tmdb, a.nama_aktor
        FROM aktor a
        JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
        WHERE b.foto_url IS NULL
           OR b.foto_url = ''
           OR b.foto_url LIKE '%%Special:FilePath%%'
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
            WHERE b.foto_url IS NULL OR b.foto_url = ''
            GROUP BY fa.id_tmdb, a.nama_aktor
            ORDER BY COUNT(*) DESC
            LIMIT %s
        """, (remaining,))
        prod_rows = [(r[0], r[1]) for r in cur.fetchall()]

    rows = list(dict.fromkeys([(r[0], r[1]) for r in bio_rows] + prod_rows))
    print(f"Mencari foto untuk {len(rows)} aktor...", flush=True)

    saved = 0
    for i, (id_tmdb, nama) in enumerate(rows, 1):
        url = wiki_thumb(nama, kind="person")
        if url:
            cur.execute("""
                INSERT INTO biodata_aktor (id_tmdb, foto_url)
                VALUES (%s, %s)
                ON CONFLICT (id_tmdb) DO UPDATE SET foto_url = EXCLUDED.foto_url
            """, (id_tmdb, url))
            conn.commit()
            saved += 1
            print(f"[{i}/{len(rows)}] {nama} -> OK", flush=True)
        else:
            print(f"[{i}/{len(rows)}] {nama} -> tidak ada foto", flush=True)
        time.sleep(0.12)

    cur.close()
    conn.close()
    print(f"Selesai aktor. Foto tersimpan: {saved}", flush=True)

def fill_film_posters(limit=40):
    print("\nMenghubungkan ke database (poster film)...", flush=True)
    conn = psycopg2.connect(**DB_CONFIG)
    ensure_schema(conn)
    cur = conn.cursor()

    cur.execute("""
        SELECT id_film, COUNT(*) AS cnt
        FROM film_aktor
        GROUP BY id_film
        ORDER BY cnt DESC
        LIMIT %s
    """, (limit,))
    film_ids = [r[0] for r in cur.fetchall()]
    print(f"Mencari poster untuk {len(film_ids)} film populer...", flush=True)

    saved = 0
    for i, fid in enumerate(film_ids, 1):
        try:
            r = requests.get(f"{FRIEND_API_BASE}/api/film/{fid}",
                             headers=FRIEND_HEADERS, timeout=6)
            d = r.json().get("data", {}) if r.status_code == 200 else {}
        except Exception:
            d = {}

        judul = d.get("judul") or f"Film {fid}"
        tahun = str(d.get("tahun_rilis") or "")[:4]
        rating = str(d.get("rating") or "")

        query = f"{judul} ({tahun})" if tahun else judul
        poster = wiki_thumb(query, kind="film")

        cur.execute("""
            INSERT INTO film_cache (id_film, judul, tahun_rilis, rating, poster_url)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (id_film) DO UPDATE SET
                judul = EXCLUDED.judul,
                tahun_rilis = EXCLUDED.tahun_rilis,
                rating = EXCLUDED.rating,
                poster_url = COALESCE(EXCLUDED.poster_url, film_cache.poster_url),
                updated_at = NOW()
        """, (fid, judul, tahun, rating, poster))
        conn.commit()
        if poster:
            saved += 1
        print(f"[{i}/{len(film_ids)}] #{fid} {judul} -> {'OK' if poster else 'no poster'}", flush=True)
        time.sleep(0.15)

    cur.close()
    conn.close()
    print(f"Selesai poster film. Tersimpan: {saved}", flush=True)

if __name__ == "__main__":
    fill_actor_photos(limit=40)   # lanjut isi aktor lain yang belum
    fill_film_posters(limit=40)   # poster 40 film terpopuler