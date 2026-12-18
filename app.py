from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
import psycopg2
from psycopg2.extras import RealDictCursor
import requests
import time
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter

app = FastAPI(title="Playbill — Lembar Program, Biodata & Kredit Bintang Layar", version="5.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DATABASE_URL = os.environ.get("DATABASE_URL")

DB_CONFIG = {
    "dbname": "db_film_service",
    "user": "postgres",
    "password": "55555",
    "host": "localhost",
    "port": 5432
}

FRIEND_API_BASE = os.environ.get("FRIEND_API_BASE", "https://cinemi-film-production.up.railway.app").rstrip("/")
FRIEND_HEADERS = {}
WIKI_HEADERS = {
    "User-Agent": "PlaybillStudentProject/1.0 (academic project; contact: student@example.com)"
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def get_conn():
    if DATABASE_URL:
        url = DATABASE_URL
        if "sslmode=" not in url and ("render.com" in url or "neon.tech" in url):
            url += ("&" if "?" in url else "?") + "sslmode=require"
        return psycopg2.connect(url)
    return psycopg2.connect(**DB_CONFIG)

# ---------- WIKIPEDIA HELPERS ----------
def wiki_thumb(query: str, kind: str = "person"):
    if not query:
        return None
    for lang in ("en", "id"):
        try:
            r = requests.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={
                    "action": "query", "titles": query, "prop": "pageimages",
                    "piprop": "thumbnail", "pithumbsize": 500, "pilicense": "any",
                    "redirects": 1, "format": "json",
                },
                headers=WIKI_HEADERS, timeout=4,
            )
            pages = r.json().get("query", {}).get("pages", {})
            for _, p in pages.items():
                thumb = p.get("thumbnail", {}).get("source")
                if thumb:
                    return thumb
        except Exception:
            pass
    try:
        suffix = "actor" if kind == "person" else "film"
        r = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query", "generator": "search",
                "gsrsearch": f"{query} {suffix}", "gsrlimit": 1,
                "prop": "pageimages", "piprop": "thumbnail", "pithumbsize": 500,
                "pilicense": "any", "format": "json",
            },
            headers=WIKI_HEADERS, timeout=4,
        )
        pages = r.json().get("query", {}).get("pages", {})
        for _, p in pages.items():
            thumb = p.get("thumbnail", {}).get("source")
            if thumb:
                return thumb
    except Exception:
        pass
    return None

def _is_broken_url(url):
    return (not url) or ("Special:FilePath" in str(url))

# ---------- CACHE FILM HELPERS ----------
def _cache_get(id_film: int):
    conn = None
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT * FROM film_cache WHERE id_film = %s", (id_film,))
        row = cur.fetchone()
        cur.close(); conn.close()
        return row or {}
    except Exception:
        if conn:
            try: conn.close()
            except Exception: pass
        return {}

def _save_film_cache(id_film: int, judul=None, tahun=None, rating=None,
                     jumlah_rating=None, sinopsis=None, genres=None, poster_url=None):
    conn = None
    try:
        conn = get_conn(); cur = conn.cursor()
        cur.execute("""
            INSERT INTO film_cache
                (id_film, judul, tahun_rilis, rating, jumlah_rating, sinopsis, genres, poster_url, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (id_film) DO UPDATE SET
                judul = COALESCE(EXCLUDED.judul, film_cache.judul),
                tahun_rilis = COALESCE(EXCLUDED.tahun_rilis, film_cache.tahun_rilis),
                rating = COALESCE(EXCLUDED.rating, film_cache.rating),
                jumlah_rating = COALESCE(EXCLUDED.jumlah_rating, film_cache.jumlah_rating),
                sinopsis = COALESCE(EXCLUDED.sinopsis, film_cache.sinopsis),
                genres = COALESCE(EXCLUDED.genres, film_cache.genres),
                poster_url = COALESCE(EXCLUDED.poster_url, film_cache.poster_url),
                updated_at = NOW()
        """, (id_film, judul, tahun, rating, jumlah_rating, sinopsis, genres, poster_url))
        conn.commit(); cur.close(); conn.close()
    except Exception:
        if conn:
            try: conn.rollback(); conn.close()
            except Exception: pass

def _normalize_genres(raw):
    out = []
    def add_item(g):
        if isinstance(g, str):
            g = g.strip()
            if g: out.append(g)
        elif isinstance(g, dict):
            n = g.get("nama") or g.get("name") or g.get("genre")
            if isinstance(n, str) and n.strip():
                out.append(n.strip())
    if isinstance(raw, list):
        for g in raw: add_item(g)
    elif isinstance(raw, dict):
        arr = raw.get("genres") or raw.get("genre") or raw.get("data")
        if isinstance(arr, list):
            for g in arr: add_item(g)
        elif isinstance(arr, str):
            add_item(arr)
        elif raw.get("nama") or raw.get("name"):
            add_item(raw)
    elif isinstance(raw, str):
        try:
            return _normalize_genres(json.loads(raw))
        except Exception:
            return [x.strip() for x in raw.split(",") if x.strip()]
    seen = set(); res = []
    for x in out:
        if x.lower() not in seen:
            seen.add(x.lower()); res.append(x)
    return res

def _parse_cached_genres(text):
    if not text:
        return []
    try:
        return _normalize_genres(json.loads(text))
    except Exception:
        return _normalize_genres(text)

def _get_cached_poster(id_film: int, judul: str = "", tahun: str = ""):
    cached = _cache_get(id_film)
    poster = cached.get("poster_url")
    if poster and not _is_broken_url(poster):
        return poster
    query = f"{judul} ({tahun})" if judul and tahun else (judul or "")
    if not query:
        return None
    poster = wiki_thumb(query, kind="film")
    if poster:
        _save_film_cache(id_film, judul=judul or None, tahun=tahun or None, poster_url=poster)
    return poster

# ---------- HEALTH & STATS ----------
@app.get("/health")
def health():
    try:
        conn = get_conn(); cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.close(); conn.close()
        return {"status": "ok", "database": "connected"}
    except Exception as e:
        return {"status": "degraded", "database": "error", "detail": str(e)}

@app.get("/api/stats")
def stats():
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT COUNT(*) AS total FROM aktor")
        total_aktor = cur.fetchone()["total"]
        cur.execute("SELECT COUNT(*) AS total FROM film_aktor")
        total_kredit = cur.fetchone()["total"]
        cur.execute("SELECT COUNT(DISTINCT id_film) AS total FROM film_aktor")
        total_film = cur.fetchone()["total"]
        cur.execute("SELECT gender, COUNT(*) AS jumlah FROM aktor GROUP BY gender ORDER BY gender")
        distribusi = cur.fetchall()
        cur.execute("""
            SELECT
                COUNT(*) FILTER (WHERE urutan IS NOT NULL AND urutan <= 2) AS utama,
                COUNT(*) FILTER (WHERE urutan IS NOT NULL AND urutan > 2) AS pendukung,
                COUNT(*) FILTER (WHERE urutan IS NULL) AS tanpa_urutan
            FROM film_aktor
        """)
        b = cur.fetchone()
        cur.close(); conn.close()
        return {
            "total_aktor": total_aktor,
            "total_film": total_film,
            "total_kredit": total_kredit,
            "distribusi_gender": distribusi,
            "peran_utama": b["utama"],
            "peran_pendukung": b["pendukung"],
            "tanpa_urutan": b["tanpa_urutan"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/stats/top-aktor")
def top_aktor(limit: int = 10):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT a.id_tmdb, a.nama_aktor, COUNT(DISTINCT fa.id_film) AS jumlah_film
            FROM aktor a
            JOIN film_aktor fa ON fa.id_tmdb = a.id_tmdb
            GROUP BY a.id_tmdb, a.nama_aktor
            ORDER BY jumlah_film DESC, a.nama_aktor ASC
            LIMIT %s
        """, (limit,))
        rows = cur.fetchall()
        cur.close(); conn.close()
        return {"top_aktor": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/stats/top-pairs")
def top_pairs(limit: int = 10):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT to_regclass('public.top_pairs') AS tbl")
        if not cur.fetchone()["tbl"]:
            cur.close(); conn.close()
            return {"pairs": []}
        cur.execute("""
            SELECT id_a, nama_a, id_b, nama_b, jumlah_film
            FROM top_pairs
            ORDER BY jumlah_film DESC, nama_a ASC
            LIMIT %s
        """, (limit,))
        rows = cur.fetchall()
        cur.close(); conn.close()
        return {"pairs": rows}
    except Exception as e:
        return {"pairs": [], "error": str(e)}

# ---------- FRIEND API ----------
def _friend_get(path: str, timeout: int = 8, retries: int = 2):
    last_err = None
    for attempt in range(retries + 1):
        try:
            r = requests.get(f"{FRIEND_API_BASE}{path}", headers=FRIEND_HEADERS, timeout=timeout)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict) and "data" in data:
                return data["data"]
            return data
        except Exception as e:
            last_err = str(e)
            if attempt < retries:
                time.sleep(1)
                continue
    return {"error": f"Gagal mengambil dari API katalog: {last_err}"}

def _normalize_film_list(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("data", "films", "results", "items"):
            val = data.get(key)
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                for sub in ("data", "films", "results", "items"):
                    if isinstance(val.get(sub), list):
                        return val[sub]
    return []

def _enrich_with_cast_local(film_list):
    if not film_list:
        return film_list
    ids = []
    for f in film_list:
        if isinstance(f, dict):
            fid = f.get("id_film") or f.get("id")
            try:
                if fid is not None:
                    ids.append(int(fid))
            except Exception:
                pass
    if not ids:
        return film_list
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT id_film, COUNT(*) AS jumlah_cast FROM film_aktor WHERE id_film = ANY(%s) GROUP BY id_film",
            (ids,)
        )
        counts = {r["id_film"]: r["jumlah_cast"] for r in cur.fetchall()}
        cur.close(); conn.close()
    except Exception:
        counts = {}
    for f in film_list:
        if isinstance(f, dict):
            fid = f.get("id_film") or f.get("id")
            try:
                if fid is not None and int(fid) in counts:
                    f["jumlah_cast"] = counts[int(fid)]
            except Exception:
                pass
    return film_list

# ---------- ACTOR FILTERS ----------
def _aktor_where(q=None, gender=None, with_biodata=False):
    clauses = []
    params = []
    if q:
        clauses.append("a.nama_aktor ILIKE %s")
        params.append(f"%{q}%")
    if gender is not None:
        clauses.append("a.gender = %s")
        params.append(gender)
    if with_biodata:
        clauses.append("b.id_tmdb IS NOT NULL")
    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where_sql, params

# ---------- AKTOR ----------
@app.get("/api/aktor")
def list_aktor(limit: int = 50, offset: int = 0, sort: str = "id",
               gender: int | None = None, with_biodata: bool = False):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        where_sql, params = _aktor_where(gender=gender, with_biodata=with_biodata)

        cur.execute(f"""
            SELECT COUNT(DISTINCT a.id_aktor) AS total
            FROM aktor a
            LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
            {where_sql}
        """, tuple(params))
        total = cur.fetchone()["total"]

        if sort == "name":
            sql = f"""
                SELECT a.id_aktor, a.nama_aktor, a.gender, a.id_tmdb,
                       (b.id_tmdb IS NOT NULL) AS punya_biodata, b.foto_url
                FROM aktor a
                LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
                {where_sql}
                ORDER BY a.nama_aktor ASC
                LIMIT %s OFFSET %s
            """
            qparams = params + [limit, offset]
        elif sort == "produktif":
            sql = f"""
                SELECT a.id_aktor, a.nama_aktor, a.gender, a.id_tmdb,
                       COUNT(DISTINCT fa.id_film) AS jumlah_film,
                       (b.id_tmdb IS NOT NULL) AS punya_biodata, b.foto_url
                FROM aktor a
                LEFT JOIN film_aktor fa ON fa.id_tmdb = a.id_tmdb
                LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
                {where_sql}
                GROUP BY a.id_aktor, a.nama_aktor, a.gender, a.id_tmdb, b.id_tmdb, b.foto_url
                ORDER BY jumlah_film DESC, a.nama_aktor ASC
                LIMIT %s OFFSET %s
            """
            qparams = params + [limit, offset]
        else:
            sql = f"""
                SELECT a.id_aktor, a.nama_aktor, a.gender, a.id_tmdb,
                       (b.id_tmdb IS NOT NULL) AS punya_biodata, b.foto_url
                FROM aktor a
                LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
                {where_sql}
                ORDER BY a.id_aktor ASC
                LIMIT %s OFFSET %s
            """
            qparams = params + [limit, offset]

        cur.execute(sql, tuple(qparams))
        rows = cur.fetchall()
        cur.close(); conn.close()
        return {"total": total, "limit": limit, "offset": offset,
                "sort": sort, "gender": gender, "with_biodata": with_biodata, "data": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/aktor/search")
def search_aktor(q: str = Query(..., min_length=1), limit: int = 50, offset: int = 0,
                 gender: int | None = None, with_biodata: bool = False):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        where_sql, params = _aktor_where(q=q, gender=gender, with_biodata=with_biodata)

        cur.execute(f"""
            SELECT COUNT(DISTINCT a.id_aktor) AS total
            FROM aktor a
            LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
            {where_sql}
        """, tuple(params))
        total = cur.fetchone()["total"]

        cur.execute(f"""
            SELECT a.id_aktor, a.nama_aktor, a.gender, a.id_tmdb,
                   (b.id_tmdb IS NOT NULL) AS punya_biodata, b.foto_url
            FROM aktor a
            LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
            {where_sql}
            ORDER BY a.nama_aktor ASC
            LIMIT %s OFFSET %s
        """, tuple(params + [limit, offset]))
        rows = cur.fetchall()
        cur.close(); conn.close()
        return {"query": q, "total": total, "limit": limit, "offset": offset,
                "total_returned": len(rows), "data": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/peran/search")
def search_peran(q: str = Query(..., min_length=1), limit: int = 50, offset: int = 0):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT COUNT(*) AS total
            FROM film_aktor fa
            JOIN aktor a ON a.id_tmdb = fa.id_tmdb
            WHERE fa.peran ILIKE %s
        """, (f"%{q}%",))
        total = cur.fetchone()["total"]

        cur.execute("""
            SELECT fa.id_film, fa.peran, fa.urutan,
                   a.id_tmdb, a.nama_aktor, a.gender,
                   b.foto_url
            FROM film_aktor fa
            JOIN aktor a ON a.id_tmdb = fa.id_tmdb
            LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
            WHERE fa.peran ILIKE %s
            ORDER BY fa.id_film ASC, fa.urutan ASC
            LIMIT %s OFFSET %s
        """, (f"%{q}%", limit, offset))
        rows = cur.fetchall()

        ids = sorted({r["id_film"] for r in rows})
        cache_map = {}
        if ids:
            try:
                cur.execute(
                    "SELECT id_film, judul, tahun_rilis FROM film_cache WHERE id_film = ANY(%s)",
                    (ids,)
                )
                for c in cur.fetchall():
                    cache_map[c["id_film"]] = c
            except Exception:
                pass

        for r in rows:
            c = cache_map.get(r["id_film"], {})
            r["judul"] = c.get("judul")
            r["tahun_rilis"] = c.get("tahun_rilis")

        cur.close(); conn.close()
        return {"query": q, "total": total, "limit": limit, "offset": offset, "data": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/aktor/featured")
def featured_aktor(limit: int = 6):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT to_regclass('public.biodata_aktor') AS tbl")
        has_table = cur.fetchone()["tbl"] is not None
        rows = []
        if has_table:
            cur.execute("""
                SELECT a.id_aktor, a.id_tmdb, a.nama_aktor, a.gender,
                       b.nama_lengkap, b.tanggal_lahir, b.tempat_lahir,
                       b.biografi, b.kutipan, b.foto_url,
                       COUNT(DISTINCT fa.id_film) AS jumlah_film
                FROM biodata_aktor b
                JOIN aktor a ON a.id_tmdb = b.id_tmdb
                LEFT JOIN film_aktor fa ON fa.id_tmdb = a.id_tmdb
                GROUP BY a.id_aktor, a.id_tmdb, a.nama_aktor, a.gender,
                         b.nama_lengkap, b.tanggal_lahir, b.tempat_lahir,
                         b.biografi, b.kutipan, b.foto_url
                ORDER BY jumlah_film DESC, a.nama_aktor ASC
                LIMIT %s
            """, (limit,))
            rows = cur.fetchall()
        if not rows:
            cur.execute("""
                SELECT a.id_aktor, a.id_tmdb, a.nama_aktor, a.gender,
                       NULL AS nama_lengkap, NULL AS tanggal_lahir, NULL AS tempat_lahir,
                       NULL AS biografi, NULL AS kutipan, NULL::text AS foto_url,
                       COUNT(DISTINCT fa.id_film) AS jumlah_film
                FROM aktor a
                JOIN film_aktor fa ON fa.id_tmdb = a.id_tmdb
                GROUP BY a.id_aktor, a.id_tmdb, a.nama_aktor, a.gender
                ORDER BY jumlah_film DESC, a.nama_aktor ASC
                LIMIT %s
            """, (limit,))
            rows = cur.fetchall()

        need = [r for r in rows if _is_broken_url(r.get("foto_url"))]
        if need:
            def fetch_one(actor_name):
                return actor_name, wiki_thumb(actor_name, kind="person")
            with ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(fetch_one, r["nama_aktor"]) for r in need]
                found = {}
                for fut in as_completed(futs):
                    nama, url = fut.result()
                    if url:
                        found[nama] = url
            updated = False
            for r in need:
                url = found.get(r["nama_aktor"])
                if url:
                    r["foto_url"] = url
                    cur.execute("""
                        INSERT INTO biodata_aktor (id_tmdb, foto_url)
                        VALUES (%s, %s)
                        ON CONFLICT (id_tmdb) DO UPDATE SET foto_url = EXCLUDED.foto_url
                    """, (r["id_tmdb"], url))
                    updated = True
            if updated:
                conn.commit()
        cur.close(); conn.close()
        return {"featured": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/aktor/{id_tmdb}")
def detail_aktor(id_tmdb: int):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT id_aktor, nama_aktor, gender, id_tmdb FROM aktor WHERE id_tmdb = %s", (id_tmdb,))
        row = cur.fetchone()
        cur.close(); conn.close()
        if not row:
            raise HTTPException(status_code=404, detail="Aktor tidak ditemukan")
        return row
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/aktor/{id_tmdb}/films")
def films_by_aktor(id_tmdb: int):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT id_film, peran, urutan FROM film_aktor WHERE id_tmdb = %s ORDER BY id_film",
            (id_tmdb,)
        )
        rows = cur.fetchall()
        cur.close(); conn.close()
        return {"id_tmdb": id_tmdb, "total_film": len(rows), "films": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/aktor/{id_tmdb}/costars")
def costars(id_tmdb: int, limit: int = 10):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT a2.id_tmdb, a2.nama_aktor, COUNT(DISTINCT fa1.id_film) AS jumlah_film_bareng
            FROM film_aktor fa1
            JOIN film_aktor fa2 ON fa1.id_film = fa2.id_film AND fa1.id_tmdb <> fa2.id_tmdb
            JOIN aktor a2 ON a2.id_tmdb = fa2.id_tmdb
            WHERE fa1.id_tmdb = %s
            GROUP BY a2.id_tmdb, a2.nama_aktor
            ORDER BY jumlah_film_bareng DESC, a2.nama_aktor ASC
            LIMIT %s
        """, (id_tmdb, limit))
        rows = cur.fetchall()
        cur.close(); conn.close()
        return {"id_tmdb": id_tmdb, "sering_main_bareng": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

# ---------- DOSSIER ----------
@app.get("/api/aktor/{id_tmdb}/dossier")
def aktor_dossier(id_tmdb: int):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)

        cur.execute("SELECT id_aktor, nama_aktor, gender, id_tmdb FROM aktor WHERE id_tmdb = %s", (id_tmdb,))
        actor = cur.fetchone()
        if not actor:
            cur.close(); conn.close()
            raise HTTPException(status_code=404, detail="Aktor tidak ditemukan")

        cur.execute("SELECT to_regclass('public.biodata_aktor') AS tbl")
        has_bio_table = cur.fetchone()["tbl"] is not None
        biodata = None
        if has_bio_table:
            cur.execute("""
                SELECT nama_lengkap, tanggal_lahir, tempat_lahir, biografi, kutipan, foto_url
                FROM biodata_aktor WHERE id_tmdb = %s
            """, (id_tmdb,))
            biodata = cur.fetchone()

        foto_url = biodata.get("foto_url") if biodata else None
        if _is_broken_url(foto_url):
            fetched = wiki_thumb(actor["nama_aktor"], kind="person")
            if fetched:
                foto_url = fetched
                try:
                    cur.execute("""
                        INSERT INTO biodata_aktor (id_tmdb, foto_url)
                        VALUES (%s, %s)
                        ON CONFLICT (id_tmdb) DO UPDATE SET foto_url = EXCLUDED.foto_url
                    """, (id_tmdb, foto_url))
                    conn.commit()
                    if biodata is None:
                        biodata = {"foto_url": foto_url}
                    else:
                        biodata["foto_url"] = foto_url
                except Exception:
                    conn.rollback()

        cur.execute("""
            SELECT id_film, peran, urutan
            FROM film_aktor
            WHERE id_tmdb = %s
            ORDER BY COALESCE(urutan, 9999) ASC, id_film ASC
        """, (id_tmdb,))
        all_films = cur.fetchall()

        cur.execute("""
            SELECT COUNT(*) AS total,
                   AVG(urutan)::numeric(5,2) AS avg_urutan,
                   COUNT(*) FILTER (WHERE urutan <= 2) AS utama,
                   COUNT(*) FILTER (WHERE urutan > 2) AS pendukung
            FROM film_aktor WHERE id_tmdb = %s
        """, (id_tmdb,))
        billing = cur.fetchone()

        cur.execute("""
            SELECT a2.id_tmdb, a2.nama_aktor, COUNT(DISTINCT fa1.id_film) AS jumlah_film_bareng
            FROM film_aktor fa1
            JOIN film_aktor fa2 ON fa1.id_film = fa2.id_film AND fa1.id_tmdb <> fa2.id_tmdb
            JOIN aktor a2 ON a2.id_tmdb = fa2.id_tmdb
            WHERE fa1.id_tmdb = %s
            GROUP BY a2.id_tmdb, a2.nama_aktor
            ORDER BY jumlah_film_bareng DESC, a2.nama_aktor ASC
            LIMIT 8
        """, (id_tmdb,))
        top_costars = cur.fetchall()

        cur.close(); conn.close()

        top_films_raw = all_films[:12]
        film_ids = [f["id_film"] for f in top_films_raw]

        poster_map = {}
        if film_ids:
            try:
                conn_p = get_conn(); cur_p = conn_p.cursor(cursor_factory=RealDictCursor)
                cur_p.execute("SELECT id_film, poster_url FROM film_cache WHERE id_film = ANY(%s)", (film_ids,))
                for r in cur_p.fetchall():
                    if r.get("poster_url") and not _is_broken_url(r["poster_url"]):
                        poster_map[r["id_film"]] = r["poster_url"]
                cur_p.close(); conn_p.close()
            except Exception:
                poster_map = {}

        enriched_films = []

        def fetch_film_meta(fid):
            cached = _cache_get(fid)
            meta = {}
            genres_list = _parse_cached_genres(cached.get("genres"))
            if cached.get("judul"):
                meta = {
                    "judul": cached.get("judul"),
                    "tahun_rilis": cached.get("tahun_rilis"),
                    "rating": cached.get("rating"),
                    "jumlah_rating": cached.get("jumlah_rating"),
                    "sinopsis": cached.get("sinopsis"),
                }
            else:
                raw = _friend_get(f"/api/film/{fid}", timeout=5, retries=1)
                if isinstance(raw, dict) and not raw.get("error") and (raw.get("judul") or raw.get("title")):
                    meta = raw
                    g_raw = _friend_get(f"/api/film/{fid}/genre", timeout=4, retries=1)
                    genres_list = _normalize_genres(g_raw)
                    judul = raw.get("judul") or raw.get("title")
                    tahun = str(raw.get("tahun_rilis") or raw.get("tahun") or "")[:4]
                    _save_film_cache(
                        fid,
                        judul=judul,
                        tahun=tahun or None,
                        rating=str(raw.get("rating")) if raw.get("rating") is not None else None,
                        jumlah_rating=str(raw.get("jumlah_rating")) if raw.get("jumlah_rating") is not None else None,
                        sinopsis=raw.get("sinopsis") or raw.get("overview"),
                        genres=json.dumps(genres_list) if genres_list else None,
                    )
            return fid, meta, genres_list

        genre_counter = Counter()
        ratings = []

        if top_films_raw:
            with ThreadPoolExecutor(max_workers=8) as ex:
                futures = [ex.submit(fetch_film_meta, f["id_film"]) for f in top_films_raw]
                meta_map = {}
                for fut in as_completed(futures):
                    fid, meta, glist = fut.result()
                    meta_map[fid] = meta
                    for g in glist:
                        genre_counter[g] += 1
                    if meta and meta.get("rating") is not None:
                        try:
                            ratings.append(float(meta["rating"]))
                        except Exception:
                            pass

            for f in top_films_raw:
                m = meta_map.get(f["id_film"], {})
                judul = m.get("judul") or m.get("title") or f"Film #{f['id_film']}"
                tahun = str(m.get("tahun_rilis") or m.get("tahun") or "")[:4]
                enriched_films.append({
                    "id_film": f["id_film"],
                    "peran": f["peran"],
                    "urutan": f["urutan"],
                    "judul": judul,
                    "tahun_rilis": m.get("tahun_rilis") or m.get("tahun"),
                    "rating": m.get("rating"),
                    "jumlah_rating": m.get("jumlah_rating"),
                    "poster_url": poster_map.get(f["id_film"]),
                })

        avg_rating = round(sum(ratings) / len(ratings), 2) if ratings else None
        top_genres = [g for g, _ in genre_counter.most_common(4)]

        avg_u = float(billing["avg_urutan"]) if billing and billing["avg_urutan"] is not None else None
        if avg_u is not None and avg_u <= 3:
            kecenderungan = "Pemeran Utama"
        elif avg_u is not None and avg_u <= 8:
            kecenderungan = "Pemain Pendukung Utama"
        else:
            kecenderungan = "Pemain Karakter / Pendukung"

        if biodata and (biodata.get("biografi") or biodata.get("nama_lengkap")):
            biografi = biodata.get("biografi") or ""
            sumber_bio = "arsip"
        else:
            partner_text = ""
            if top_costars:
                partner_text = f" Ia paling sering berbagi layar dengan {top_costars[0]['nama_aktor']} ({top_costars[0]['jumlah_film_bareng']} film)."
            genre_text = f" Genre yang paling sering ia masuki: {', '.join(top_genres)}." if top_genres else ""
            rating_text = f" Rata-rata rating film terpilihnya mencapai ★ {avg_rating}." if avg_rating else ""
            biografi = (
                f"{actor['nama_aktor']} tercatat dalam arsip Playbill dengan "
                f"{billing['total']} judul film. Kecenderungan perannya: {kecenderungan.lower()}."
                f"{genre_text}{rating_text}{partner_text}"
            )
            sumber_bio = "otomatis"

        bio_out = dict(biodata) if biodata else {}
        bio_out["foto_url"] = foto_url

        return {
            "actor": actor,
            "biodata": bio_out,
            "biografi": biografi,
            "sumber_bio": sumber_bio,
            "karier": {
                "total_film": billing["total"],
                "avg_urutan": float(billing["avg_urutan"]) if billing["avg_urutan"] is not None else None,
                "peran_utama": billing["utama"],
                "peran_pendukung": billing["pendukung"],
                "kecenderungan": kecenderungan,
                "avg_rating": avg_rating,
                "genre_favorit": top_genres,
            },
            "filmografi": enriched_films,
            "total_filmografi": len(all_films),
            "costars": top_costars,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

# ---------- FILM ----------
@app.get("/api/film/{id_film}/cast")
def cast_by_film(id_film: int):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT fa.id_film, a.id_tmdb, a.nama_aktor, a.gender, fa.peran, fa.urutan,
                   b.foto_url
            FROM film_aktor fa
            JOIN aktor a ON a.id_tmdb = fa.id_tmdb
            LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
            WHERE fa.id_film = %s
            ORDER BY fa.urutan ASC
        """, (id_film,))
        rows = cur.fetchall()
        cur.close(); conn.close()
        return {"id_film": id_film, "total_cast": len(rows), "cast": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")

@app.get("/api/film/search")
def search_film(q: str = "", limit: int = 24, page: int = 1):
    try:
        params = {"page": page}
        if q.strip():
            params["q"] = q.strip()
        res = requests.get(
            f"{FRIEND_API_BASE}/api/film",
            params=params,
            headers=FRIEND_HEADERS,
            timeout=10
        )
        res.raise_for_status()
        data = res.json()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Gagal mengambil data dari API film: {e}")

    results = _normalize_film_list(data)
    results = _enrich_with_cast_local(results)
    return {"query": q, "page": page, "total_returned": len(results), "data": results[:limit]}

@app.get("/api/film/{id_film}/detail")
def film_detail(id_film: int):
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT fa.id_film, a.id_tmdb, a.nama_aktor, a.gender, fa.peran, fa.urutan,
                   b.foto_url
            FROM film_aktor fa
            JOIN aktor a ON a.id_tmdb = fa.id_tmdb
            LEFT JOIN biodata_aktor b ON b.id_tmdb = a.id_tmdb
            WHERE fa.id_film = %s
            ORDER BY fa.urutan ASC
        """, (id_film,))
        cast_rows = cur.fetchall()
        cur.close(); conn.close()
    except Exception as e:
        cast_rows = []
        cast_error = str(e)
    else:
        cast_error = None

    cached = _cache_get(id_film)
    film_meta = {}
    genres = _parse_cached_genres(cached.get("genres"))

    if cached.get("judul"):
        film_meta = {
            "id_film": str(id_film),
            "judul": cached.get("judul"),
            "tahun_rilis": cached.get("tahun_rilis"),
            "rating": cached.get("rating"),
            "jumlah_rating": cached.get("jumlah_rating"),
            "sinopsis": cached.get("sinopsis"),
            "cached": True,
        }
    else:
        raw_meta = _friend_get(f"/api/film/{id_film}", timeout=8, retries=2)
        if isinstance(raw_meta, dict) and not raw_meta.get("error"):
            film_meta = raw_meta
            g_raw = _friend_get(f"/api/film/{id_film}/genre", timeout=6, retries=1)
            if not isinstance(g_raw, dict) or not g_raw.get("error"):
                genres = _normalize_genres(g_raw)
            judul = film_meta.get("judul") or film_meta.get("title")
            tahun = str(film_meta.get("tahun_rilis") or film_meta.get("tahun") or "")[:4]
            _save_film_cache(
                id_film,
                judul=judul,
                tahun=tahun or None,
                rating=str(film_meta.get("rating")) if film_meta.get("rating") is not None else None,
                jumlah_rating=str(film_meta.get("jumlah_rating")) if film_meta.get("jumlah_rating") is not None else None,
                sinopsis=film_meta.get("sinopsis") or film_meta.get("overview"),
                genres=json.dumps(genres) if genres else None,
            )
        else:
            film_meta = raw_meta if isinstance(raw_meta, dict) else {"error": "Format respons API katalog tidak valid"}

    judul = film_meta.get("judul") or film_meta.get("title") or ""
    tahun = str(film_meta.get("tahun_rilis") or "")[:4]
    poster_url = cached.get("poster_url") if (cached.get("poster_url") and not _is_broken_url(cached.get("poster_url"))) else _get_cached_poster(id_film, judul, tahun)

    return {
        "id_film": id_film,
        "metadata": film_meta,
        "genres": genres,
        "poster_url": poster_url,
        "cast": cast_rows,
        "cast_error": cast_error
    }

# ---------- ABOUT / ROOT ----------
@app.get("/api/about")
def about():
    return {
        "service": "Playbill — Lembar Program, Biodata & Kredit Bintang Layar",
        "version": "5.0.0",
        "concept": "Majalah/arsip profil bintang layar berbasis database relasional PostgreSQL + integrasi REST API.",
        "data_sources": [
            {"nama": "PostgreSQL lokal (db_film_service)", "isi": "aktor (54.588), film_aktor (106.084 kredit), biodata_aktor, film_cache, top_pairs"},
            {"nama": "Dataset TMDB (CSV hasil split_credits.py)", "isi": "id_tmdb, nama_aktor, gender (0=belum diisi, 1=perempuan, 2=laki-laki), id_film, peran, urutan billing"},
            {"nama": "API Katalog Hiburan CineMi", "url": FRIEND_API_BASE, "isi": "judul, tahun_rilis, rating, jumlah_rating, sinopsis, genre (di-cache ke film_cache)"},
            {"nama": "Wikimedia/Wikipedia API", "isi": "foto aktor & poster film (lisensi bebas/fair-use via pageimages)"},
        ],
        "integrasi": [
            "Playbill menarik metadata film dari API CineMi (/api/film, /api/film/{id}, /api/film/{id}/genre) dan menyimpannya ke tabel film_cache agar tahan saat koneksi lambat/mati.",
            "CineMi dapat menarik kredit pemain dari Playbill melalui endpoint GET /api/film/{id_film}/cast.",
        ],
        "endpoints": {
            "health": "GET /health",
            "stats": "GET /api/stats",
            "top_aktor": "GET /api/stats/top-aktor?limit=10",
            "top_pairs": "GET /api/stats/top-pairs?limit=10",
            "featured": "GET /api/aktor/featured?limit=6",
            "list_aktor": "GET /api/aktor?limit=50&offset=0&sort=id|name|produktif&gender=0|1|2&with_biodata=true",
            "search_aktor": "GET /api/aktor/search?q=zoe",
            "search_peran": "GET /api/peran/search?q=hellboy",
            "dossier": "GET /api/aktor/{id_tmdb}/dossier",
            "detail_aktor": "GET /api/aktor/{id_tmdb}",
            "films_by_aktor": "GET /api/aktor/{id_tmdb}/films",
            "costars": "GET /api/aktor/{id_tmdb}/costars?limit=10",
            "cast_by_film": "GET /api/film/{id_film}/cast",
            "search_film": "GET /api/film/search?q=star",
            "film_detail": "GET /api/film/{id_film}/detail"
        },
        "external": {"friend_api": FRIEND_API_BASE}
    }

@app.get("/api/aktor/{id_tmdb}/photo")
def get_actor_photo(id_tmdb: int):
    """Ambil foto aktor: cek DB dulu; kalau kosong cari Wikipedia lalu simpan."""
    try:
        conn = get_conn(); cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT nama_aktor FROM aktor WHERE id_tmdb = %s", (id_tmdb,))
        row = cur.fetchone()
        if not row:
            cur.close(); conn.close()
            raise HTTPException(status_code=404, detail="Aktor tidak ditemukan")

        cur.execute("SELECT foto_url FROM biodata_aktor WHERE id_tmdb = %s", (id_tmdb,))
        b = cur.fetchone()
        foto = b.get("foto_url") if b else None

        if _is_broken_url(foto):
            foto = wiki_thumb(row["nama_aktor"], kind="person")
            if foto:
                cur.execute("""
                    INSERT INTO biodata_aktor (id_tmdb, foto_url)
                    VALUES (%s, %s)
                    ON CONFLICT (id_tmdb) DO UPDATE SET foto_url = EXCLUDED.foto_url
                """, (id_tmdb, foto))
                conn.commit()

        cur.close(); conn.close()
        return {"id_tmdb": id_tmdb, "foto_url": foto}
    except HTTPException:
        raise
    except Exception as e:
        return {"id_tmdb": id_tmdb, "foto_url": None, "error": str(e)}

@app.get("/")
def root():
    return FileResponse(os.path.join(BASE_DIR, "dashboard.html"))

@app.get("/dashboard")
def dashboard():
    return FileResponse(os.path.join(BASE_DIR, "dashboard.html"))
