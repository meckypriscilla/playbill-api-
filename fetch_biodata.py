import os
import time
import requests
import psycopg2

TMDB_KEY = os.environ.get("TMDB_API_KEY", "MASUKKAN_API_KEY_TMDB_KAMU")
DB_CONFIG = {
    "dbname": "db_film_service",
    "user": "postgres",
    "password": "55555",
    "host": "localhost",
    "port": 5432
}

def fetch_and_store(limit=200, sleep=0.08):
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()

    cur.execute("""
        SELECT a.id_tmdb FROM aktor a
        LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
        WHERE b.id_tmdb IS NULL
        ORDER BY a.id_aktor ASC
        LIMIT %s
    """, (limit,))
    ids = [r[0] for r in cur.fetchall()]
    print(f"Akan mengambil biodata untuk {len(ids)} aktor...")

    saved = 0
    for i, id_tmdb in enumerate(ids, 1):
        try:
            url = f"https://api.themoviedb.org/3/person/{id_tmdb}?api_key={TMDB_KEY}&language=en-US"
            r = requests.get(url, timeout=8)
            if r.status_code != 200:
                continue
            d = r.json()
            bio = d.get("biography") or ""
            if not bio:
                # coba bahasa Indonesia
                r2 = requests.get(f"https://api.themoviedb.org/3/person/{id_tmdb}?api_key={TMDB_KEY}&language=id-ID", timeout=8)
                if r2.status_code == 200:
                    bio = r2.json().get("biography") or ""
            if not bio and not d.get("birthday") and not d.get("place_of_birth"):
                continue

            cur.execute("""
                INSERT INTO biodata_aktor (id_tmdb, nama_lengkap, tanggal_lahir, tempat_lahir, biografi, kutipan)
                VALUES (%s, %s, %s, %s, %s, NULL)
                ON CONFLICT (id_tmdb) DO UPDATE SET
                    nama_lengkap = EXCLUDED.nama_lengkap,
                    tanggal_lahir = EXCLUDED.tanggal_lahir,
                    tempat_lahir = EXCLUDED.tempat_lahir,
                    biografi = EXCLUDED.biografi
            """, (
                id_tmdb,
                d.get("name") or d.get("also_known_as", [None])[0],
                d.get("birthday") or None,
                d.get("place_of_birth") or None,
                bio[:2000] if bio else None
            ))
            conn.commit()
            saved += 1
            if i % 20 == 0:
                print(f"[{i}/{len(ids)}] tersimpan: {saved}")
        except Exception as e:
            conn.rollback()
            print(f"Gagal id_tmdb={id_tmdb}: {e}")
        time.sleep(sleep)

    cur.close()
    conn.close()
    print(f"Selesai. Total biodata tersimpan: {saved}")

if __name__ == "__main__":
    fetch_and_store(limit=200)