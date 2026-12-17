from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional
import psycopg2
from psycopg2.extras import RealDictCursor
import json
import os

DATABASE_URL = os.environ.get("DATABASE_URL")

app = FastAPI(title="WebGIS Shark Geofencing USA – Multi-Shark")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_db_connection():
    return psycopg2.connect(DATABASE_URL)

class SharkLocation(BaseModel):
    shark_name: str
    lon: float
    lat: float

@app.get("/")
def read_index():
    return FileResponse("index.html")

@app.get("/api/zones")
def get_geofence_zones(
    min_lon: Optional[float] = Query(None),
    min_lat: Optional[float] = Query(None),
    max_lon: Optional[float] = Query(None),
    max_lat: Optional[float] = Query(None)
):
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)

    if None not in (min_lon, min_lat, max_lon, max_lat):
        cur.execute("""
            SELECT id, beach_name, region, zone_type, radius_m, ST_AsGeoJSON(geom) AS geojson
            FROM geofence_zones_usa
            WHERE geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            LIMIT 1500;
        """, (min_lon, min_lat, max_lon, max_lat))
    else:
        cur.execute("""
            SELECT id, beach_name, region, zone_type, radius_m, ST_AsGeoJSON(geom) AS geojson
            FROM geofence_zones_usa
            LIMIT 500;
        """)

    rows = cur.fetchall()
    cur.close()
    conn.close()

    features = [{
        "type": "Feature",
        "properties": {
            "id": r["id"],
            "beach_name": r["beach_name"],
            "region": r["region"],
            "zone_type": r["zone_type"],
            "radius_m": r["radius_m"]
        },
        "geometry": json.loads(r["geojson"])
    } for r in rows]

    return {"type": "FeatureCollection", "features": features}

# Endpoint zwracający WSZYSTKIE aktywne rekiny i sprawdzający alerty dla całej floty
@app.get("/api/status")
def get_all_sharks_status(
    user_lon: Optional[float] = Query(None),
    user_lat: Optional[float] = Query(None)
):
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)

    # Pobieramy ostatnią znaną pozycję każdego unikalnego rekina (z ostatnich 10 minut symulacji)
    cur.execute("""
        SELECT DISTINCT ON (shark_name)
               id, shark_name, ST_X(geom) AS lon, ST_Y(geom) AS lat, updated_at, geom
        FROM shark_positions
        WHERE geom IS NOT NULL
        ORDER BY shark_name, id DESC;
    """)
    sharks = cur.fetchall()

    if not sharks:
        cur.close()
        conn.close()
        return {"sharks": [], "alert_active": False, "alerts": [], "user_filtered": user_lon is not None}

    # Sprawdzamy kolizje wszystkich aktywnych rekinów ze strefami geofencingu USA
    if user_lon is not None and user_lat is not None:
        cur.execute("""
            WITH latest_sharks AS (
                SELECT DISTINCT ON (shark_name) shark_name, geom
                FROM shark_positions
                WHERE geom IS NOT NULL
                ORDER BY shark_name, id DESC
            )
            SELECT s.shark_name, z.beach_name, z.region, z.zone_type, z.radius_m
            FROM latest_sharks s
            JOIN geofence_zones_usa z ON ST_Intersects(z.geom, s.geom)
            WHERE ST_DWithin(
                z.geom::geography,
                ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                15000
            )
            ORDER BY z.radius_m ASC;
        """, (user_lon, user_lat))
    else:
        cur.execute("""
            WITH latest_sharks AS (
                SELECT DISTINCT ON (shark_name) shark_name, geom
                FROM shark_positions
                WHERE geom IS NOT NULL
                ORDER BY shark_name, id DESC
            )
            SELECT s.shark_name, z.beach_name, z.region, z.zone_type, z.radius_m
            FROM latest_sharks s
            JOIN geofence_zones_usa z ON ST_Intersects(z.geom, s.geom)
            ORDER BY z.radius_m ASC;
        """)

    alerts = cur.fetchall()
    cur.close()
    conn.close()

    # Usuwamy binarną kolumnę geom przed wysłaniem JSON-a
    sharks_clean = [{"shark_name": s["shark_name"], "lon": s["lon"], "lat": s["lat"]} for s in sharks]

    return {
        "sharks": sharks_clean,
        "alert_active": len(alerts) > 0,
        "alerts": alerts,
        "user_filtered": user_lon is not None
    }

@app.post("/api/update_position")
def update_shark_position(data: SharkLocation):
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute("""
        INSERT INTO shark_positions (shark_name, geom)
        VALUES (%s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
        RETURNING id;
    """, (data.shark_name, data.lon, data.lat))
    new_id = cur.fetchone()["id"]
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "ok", "inserted_id": new_id}

@app.get("/api/sharks")
def get_all_sharks():
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("""
            SELECT DISTINCT ON (shark_name)
                shark_name,
                ST_Y(geom) AS lat,
                ST_X(geom) AS lon,
                updated_at
            FROM shark_positions
            WHERE geom IS NOT NULL
            ORDER BY shark_name, updated_at DESC, id DESC;
        """)
        rows = cur.fetchall()
        for r in rows:
            if r["updated_at"] is not None:
                r["updated_at"] = r["updated_at"].isoformat()
        return {"count": len(rows), "sharks": rows}
    finally:
        cur.close()
        conn.close()
