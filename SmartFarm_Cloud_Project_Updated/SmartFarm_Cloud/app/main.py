from __future__ import annotations

import logging
import os
import queue
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2
import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from supabase import Client, create_client
from storage3.exceptions import StorageApiError

BASE = Path(__file__).resolve().parents[1]
load_dotenv(BASE / ".env")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
STORAGE_BUCKET = os.getenv("SUPABASE_STORAGE_BUCKET", "smartfarm-images").strip()
TOKEN = os.getenv("CAMERA_TOKEN", "")
MAX_UPLOAD = int(os.getenv("MAX_UPLOAD_MB", "12")) * 1024 * 1024
BANGKOK = ZoneInfo("Asia/Bangkok")

app = FastAPI(title="SmartFarm Cloud", version="2.0.0")
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

work_q: queue.Queue[str] = queue.Queue(maxsize=4)
worker_started = False
worker_lock = threading.Lock()
logger = logging.getLogger(__name__)
supabase_client: Client | None = None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_supabase() -> Client:
    global supabase_client
    if supabase_client is None:
        missing = [
            name
            for name, value in (
                ("SUPABASE_URL", SUPABASE_URL),
                ("SUPABASE_SERVICE_ROLE_KEY", SUPABASE_SERVICE_ROLE_KEY),
                ("SUPABASE_STORAGE_BUCKET", STORAGE_BUCKET),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(f"Missing Supabase configuration: {', '.join(missing)}")
        supabase_client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
    return supabase_client


def select_rows(query) -> list[dict]:
    return query.execute().data or []


def first_row(query) -> dict | None:
    rows = select_rows(query.limit(1))
    return rows[0] if rows else None


def upload_object(object_key: str, content: bytes) -> None:
    get_supabase().storage.from_(STORAGE_BUCKET).upload(
        object_key,
        content,
        {"content-type": "image/jpeg", "upsert": "true"},
    )


def download_object(object_key: str) -> bytes:
    return get_supabase().storage.from_(STORAGE_BUCKET).download(object_key)


def image_response(object_key: str) -> Response:
    try:
        content = download_object(object_key)
    except StorageApiError as error:
        if str(error.status) == "404":
            raise HTTPException(404, "Image not found") from error
        raise
    return Response(content=content, media_type="image/jpeg")


def remove_objects(object_keys: list[str]) -> None:
    if object_keys:
        get_supabase().storage.from_(STORAGE_BUCKET).remove(object_keys)


def encode_jpeg(image: np.ndarray) -> bytes:
    success, encoded = cv2.imencode(
        ".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 92]
    )
    if not success:
        raise RuntimeError("Cannot encode JPEG image")
    return encoded.tobytes()


class RegionIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=60)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)
    enabled: bool = True


class RegionsIn(BaseModel):
    regions: list[RegionIn]


def publish_images(
    frame_id: str, original_key: str, original: bytes, result: bytes
) -> None:
    received = datetime.now(BANGKOK)
    slot = received.strftime("%Y-%m-%dT%H")
    day = received.strftime("%Y-%m-%d")
    hour = received.strftime("%H00")
    client = get_supabase()

    live_original = "live/original.jpg"
    live_result = "live/result.jpg"
    upload_object(live_original, original)
    upload_object(live_result, result)

    archive = first_row(
        client.table("frames").select("id").eq("archive_slot", slot)
    )
    if archive is None:
        original_path = f"archive/original/{day}/{hour}_original.jpg"
        result_path = f"archive/result/{day}/{hour}_result.jpg"
        upload_object(original_path, original)
        upload_object(result_path, result)
        client.table("frames").update(
            {
                "original_path": original_path,
                "result_path": result_path,
                "is_archived": True,
                "archive_slot": slot,
            }
        ).eq("id", frame_id).execute()
    else:
        client.table("frames").update(
            {
                "original_path": live_original,
                "result_path": live_result,
                "is_archived": False,
            }
        ).eq("id", frame_id).execute()

    client.table("system_state").upsert(
        {"key": "live_frame_id", "value": frame_id}
    ).execute()

    old_live = select_rows(
        client.table("frames")
        .select("id,status")
        .eq("is_archived", False)
        .neq("id", frame_id)
    )
    for old in old_live:
        if old["status"] in ("queued", "processing"):
            continue
        old_results = select_rows(
            client.table("plant_results")
            .select("crop_path")
            .eq("frame_id", old["id"])
        )
        remove_objects([row["crop_path"] for row in old_results])
        client.table("plant_results").delete().eq("frame_id", old["id"]).execute()
        client.table("frames").delete().eq("id", old["id"]).execute()

    if original_key.startswith("incoming/"):
        remove_objects([original_key])


def process_frame(frame_id: str) -> None:
    from .analysis import analyze_crop, crop_from_region

    client = get_supabase()
    row = first_row(client.table("frames").select("*").eq("id", frame_id))
    if row is None:
        return

    original_key = row["original_path"]
    client.table("frames").update(
        {"status": "processing", "error": None}
    ).eq("id", frame_id).execute()

    original_bytes = download_object(original_key)
    image = cv2.imdecode(
        np.frombuffer(original_bytes, dtype=np.uint8), cv2.IMREAD_COLOR
    )
    if image is None:
        raise RuntimeError("Cannot decode Original image")

    regions = select_rows(
        client.table("regions")
        .select("*")
        .eq("enabled", True)
        .order("position")
    )
    overlay = image.copy()
    height, width = image.shape[:2]
    result_rows = []

    for region in regions:
        crop = crop_from_region(image, region)
        result = analyze_crop(crop)
        region_id = re.sub(r"[^a-zA-Z0-9_-]", "_", region["id"])
        crop_key = f"crops/{frame_id}_{region_id}.jpg"
        upload_object(crop_key, encode_jpeg(crop))

        color = (0, 190, 70) if result["status"] == "PLANT_CANDIDATE" else (0, 165, 255)
        x1, y1 = int(region["x"] * width), int(region["y"] * height)
        x2 = int((region["x"] + region["w"]) * width)
        y2 = int((region["y"] + region["h"]) * height)
        cv2.rectangle(overlay, (x1, y1), (x2, y2), color, max(2, width // 700))

        label = f"{region['name']}: {result['label']}"
        font_scale = max(0.45, min(1.0, width / 1600))
        (text_width, text_height), _ = cv2.getTextSize(
            label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 2
        )
        text_y = max(text_height + 8, y1)
        cv2.rectangle(
            overlay,
            (x1, text_y - text_height - 8),
            (min(width, x1 + text_width + 10), text_y + 4),
            color,
            -1,
        )
        cv2.putText(
            overlay,
            label,
            (x1 + 5, text_y - 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            font_scale,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        result_rows.append(
            {
                "frame_id": frame_id,
                "region_id": region["id"],
                "plant_name": region["name"],
                "status": result["status"],
                "label": result["label"],
                "details": result,
                "crop_path": crop_key,
                "created_at": now_iso(),
            }
        )

    result_bytes = encode_jpeg(overlay)
    old_results = select_rows(
        client.table("plant_results")
        .select("crop_path")
        .eq("frame_id", frame_id)
    )
    remove_objects([item["crop_path"] for item in old_results])
    client.table("plant_results").delete().eq("frame_id", frame_id).execute()
    if result_rows:
        client.table("plant_results").insert(result_rows).execute()

    client.table("frames").update({"status": "done"}).eq("id", frame_id).execute()
    publish_images(frame_id, original_key, original_bytes, result_bytes)


def worker_loop() -> None:
    while True:
        frame_id = work_q.get()
        try:
            process_frame(frame_id)
        except Exception as error:
            logger.exception("Failed to process frame %s", frame_id)
            try:
                get_supabase().table("frames").update(
                    {"status": "error", "error": str(error)[:500]}
                ).eq("id", frame_id).execute()
            except Exception:
                logger.exception("Could not persist frame error for %s", frame_id)
        finally:
            work_q.task_done()


def ensure_worker() -> None:
    global worker_started
    with worker_lock:
        if not worker_started:
            threading.Thread(
                target=worker_loop, daemon=True, name="smartfarm-analysis"
            ).start()
            worker_started = True


@app.on_event("startup")
def startup() -> None:
    client = get_supabase()
    client.table("frames").update({"status": "queued"}).eq(
        "status", "processing"
    ).execute()
    pending = select_rows(
        client.table("frames")
        .select("id")
        .eq("status", "queued")
        .order("received_at")
        .limit(4)
    )
    ensure_worker()
    for row in pending:
        try:
            work_q.put_nowait(row["id"])
        except queue.Full:
            break


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return (BASE / "static" / "index.html").read_text(encoding="utf-8")


@app.get("/health")
def health() -> dict:
    return {"ok": True, "service": "SmartFarm Cloud", "time": now_iso()}


@app.post("/api/upload")
async def upload_image(
    request: Request,
    x_camera_token: str | None = Header(default=None),
    x_capture_time: str | None = Header(default=None),
) -> dict:
    if not TOKEN:
        raise HTTPException(503, "Server CAMERA_TOKEN is not configured")
    if x_camera_token != TOKEN:
        raise HTTPException(401, "Invalid camera token")
    if request.headers.get("content-type", "").split(";")[0].strip() not in (
        "image/jpeg",
        "image/jpg",
        "image/png",
        "application/octet-stream",
    ):
        raise HTTPException(
            415, "Send raw JPEG/PNG bytes with Content-Type: image/jpeg"
        )

    raw = await request.body()
    if not raw:
        raise HTTPException(400, "Empty image body")
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(
            413, f"Image exceeds {MAX_UPLOAD // (1024 * 1024)} MB"
        )
    if work_q.full():
        raise HTTPException(503, "Analysis busy; camera should retry this frame")

    image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(400, "Invalid image bytes")

    frame_id = uuid.uuid4().hex
    filename = (
        f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')}_"
        f"{frame_id[:8]}.jpg"
    )
    original_key = f"incoming/{frame_id}_original.jpg"
    captured_at = x_capture_time or now_iso()
    received_at = now_iso()

    await run_in_threadpool(upload_object, original_key, raw)
    client = get_supabase()
    try:
        await run_in_threadpool(
            client.table("frames")
            .insert(
                {
                    "id": frame_id,
                    "filename": filename,
                    "original_path": original_key,
                    "captured_at": captured_at,
                    "received_at": received_at,
                    "status": "queued",
                }
            )
            .execute
        )
    except Exception:
        await run_in_threadpool(remove_objects, [original_key])
        raise

    try:
        work_q.put_nowait(frame_id)
    except queue.Full:
        await run_in_threadpool(remove_objects, [original_key])
        await run_in_threadpool(
            client.table("frames").delete().eq("id", frame_id).execute
        )
        raise HTTPException(503, "Analysis queue is full; retry later")

    return {
        "ok": True,
        "frame_id": frame_id,
        "filename": filename,
        "status": "queued",
        "width": int(image.shape[1]),
        "height": int(image.shape[0]),
    }


@app.get("/api/live")
def live() -> dict:
    client = get_supabase()
    live_id = first_row(
        client.table("system_state")
        .select("value")
        .eq("key", "live_frame_id")
    )
    if live_id is None:
        return {"available": False}

    frame = first_row(
        client.table("frames")
        .select("id,filename,captured_at,received_at,status,error")
        .eq("id", live_id["value"])
    )
    if frame is None:
        return {"available": False}
    return {
        "available": True,
        "frame": frame,
        "original_url": "/api/live/original",
        "result_url": "/api/live/result",
    }


@app.get("/api/live/{kind}")
def live_image(kind: str) -> Response:
    if kind not in ("original", "result"):
        raise HTTPException(400, "kind must be original or result")
    return image_response(f"live/{kind}.jpg")


@app.get("/api/regions")
def get_regions() -> dict:
    regions = select_rows(
        get_supabase()
        .table("regions")
        .select("*")
        .order("position")
    )
    return {"regions": regions}


@app.put("/api/regions")
def put_regions(payload: RegionsIn) -> dict:
    for region in payload.regions:
        if region.x + region.w > 1.000001 or region.y + region.h > 1.000001:
            raise HTTPException(422, "Crop box must stay inside image")

    client = get_supabase()
    rows = [
        {
            "id": region.id or uuid.uuid4().hex[:12],
            "name": region.name,
            "x": region.x,
            "y": region.y,
            "w": region.w,
            "h": region.h,
            "enabled": region.enabled,
            "position": position,
        }
        for position, region in enumerate(payload.regions)
    ]
    client.rpc("replace_regions", {"p_regions": rows}).execute()
    return {"ok": True, "count": len(rows)}


@app.get("/api/frames")
def frames(limit: int = 30) -> dict:
    limit = max(1, min(limit, 100))
    client = get_supabase()
    archived = select_rows(
        client.table("frames")
        .select(
            "id,filename,captured_at,received_at,status,error,is_archived,archive_slot"
        )
        .eq("is_archived", True)
        .order("archive_slot", desc=True)
        .limit(limit)
    )
    live_id = first_row(
        client.table("system_state")
        .select("value")
        .eq("key", "live_frame_id")
    )
    live_frame = (
        first_row(
            client.table("frames")
            .select(
                "id,filename,captured_at,received_at,status,error,is_archived,archive_slot"
            )
            .eq("id", live_id["value"])
        )
        if live_id
        else None
    )

    if live_frame:
        existing = next((item for item in archived if item["id"] == live_frame["id"]), None)
        if existing:
            existing["is_live"] = True
        else:
            archived.insert(0, {**live_frame, "is_live": True})
    return {"frames": archived}


@app.get("/api/frames/{frame_id}")
def frame_detail(frame_id: str) -> dict:
    client = get_supabase()
    frame = first_row(client.table("frames").select("*").eq("id", frame_id))
    if frame is None:
        raise HTTPException(404, "Frame not found")
    results = select_rows(
        client.table("plant_results")
        .select("*")
        .eq("frame_id", frame_id)
        .order("id")
    )
    frame["results"] = results
    return frame


@app.get("/api/images/{frame_id}/{kind}")
def get_image(frame_id: str, kind: str) -> Response:
    if kind not in ("original", "result"):
        raise HTTPException(400, "kind must be original or result")
    row = first_row(
        get_supabase()
        .table("frames")
        .select("original_path,result_path")
        .eq("id", frame_id)
    )
    if row is None:
        raise HTTPException(404, "Frame not found")
    object_key = row["original_path"] if kind == "original" else row["result_path"]
    if not object_key:
        raise HTTPException(404, "Image not ready")
    return image_response(object_key)


@app.get("/api/crop/{filename}")
def get_crop(filename: str) -> Response:
    if Path(filename).name != filename or filename in ("", ".", ".."):
        raise HTTPException(400, "Invalid crop key")
    return image_response(f"crops/{filename}")


@app.post("/api/analyze/{frame_id}")
def reanalyze(frame_id: str) -> dict:
    client = get_supabase()
    row = first_row(
        client.table("frames")
        .select("id,original_path,is_archived")
        .eq("id", frame_id)
    )
    if row is None:
        raise HTTPException(404, "Frame not found")
    if row["is_archived"]:
        raise HTTPException(409, "Archived snapshots are read-only")
    if not row["original_path"]:
        raise HTTPException(
            404, "Original file is no longer available for this live frame"
        )
    if work_q.full():
        raise HTTPException(503, "Analysis queue is full")

    client.table("frames").update(
        {"status": "queued", "error": None}
    ).eq("id", frame_id).execute()
    try:
        work_q.put_nowait(frame_id)
    except queue.Full:
        raise HTTPException(503, "Analysis queue is full")
    return {"ok": True, "status": "queued"}


@app.get("/api/stats")
def stats() -> dict:
    client = get_supabase()
    total_response = (
        client.table("frames")
        .select("id", count="exact", head=True)
        .eq("is_archived", True)
        .execute()
    )
    queued_response = (
        client.table("frames")
        .select("id", count="exact", head=True)
        .eq("status", "queued")
        .execute()
    )
    processing_response = (
        client.table("frames")
        .select("id", count="exact", head=True)
        .eq("status", "processing")
        .execute()
    )
    done_response = (
        client.table("frames")
        .select("id", count="exact", head=True)
        .eq("status", "done")
        .execute()
    )
    latest = first_row(
        client.table("system_state")
        .select("value")
        .eq("key", "live_frame_id")
    )
    return {
        "total": total_response.count or 0,
        "pending": (queued_response.count or 0) + (processing_response.count or 0),
        "done": done_response.count or 0,
        "latest": latest["value"] if latest else None,
        "queue_size": work_q.qsize(),
        "archive_per_day": 24,
        "capture_interval_seconds": 10,
    }
