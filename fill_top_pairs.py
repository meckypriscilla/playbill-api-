import json
from collections import Counter
import psycopg2

DB_CONFIG = {
    "dbname": "db_film_service",
    "user": "postgres",
    "password": "55555",
    "host": "localhost",
    "port": 5432
}

conn = psycopg2.connect(**DB_CONFIG)
cur = conn.cursor()

cur.execute("SELECT id_film, id_tmdb FROM film_aktor")
by_film = {}
for id_film, id_tmdb in cur.fetchall():
    by_film.setdefault(id_film, []).append(id_tmdb)

pair_counter = Counter()
for film_id, actors in by_film.items():
    actors = list(set(actors))
    if len(actors) > 60:
        actors = actors[:60]
    actors.sort()
    for i in range(len(actors)):
        for j in range(i + 1, len(actors)):
            pair_counter[(actors[i], actors[j])] += 1

top = pair_counter.most_common(100)
ids = set()
for (a, b), _ in top:
    ids.add(a); ids.add(b)

nama_map = {}
if ids:
    cur.execute("SELECT id_tmdb, nama_aktor FROM aktor WHERE id_tmdb = ANY(%s)", (list(ids),))
    nama_map = {r[0]: r[1] for r in cur.fetchall()}

cur.execute("TRUNCATE TABLE top_pairs")
for (a, b), cnt in top:
    cur.execute("""
        INSERT INTO top_pairs (id_a, id_b, nama_a, nama_b, jumlah_film)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (id_a, id_b) DO NOTHING
    """, (a, b, nama_map.get(a, str(a)), nama_map.get(b, str(b)), cnt))

conn.commit()
cur.close(); conn.close()
print(f"Selesai. {len(top)} pasangan tersimpan ke top_pairs.")