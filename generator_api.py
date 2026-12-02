"""Публичный API генератора: ключи, очереди, ручное визирование."""
import base64
import io
import json
import os
import random
import re
import secrets
import threading
import time
import uuid
from pathlib import Path

import config
import image_search
import nanobanana_client
import thumb_utils
from generator import generator

API_DIR = config.OUTPUT_DIR / "api"
JOBS_FILE = config.BASE_DIR / "generator_api_jobs.json"
KEYS_FILE = config.BASE_DIR / "api_keys.txt"
_LOCK = threading.RLock()
_JOBS = {}
_KEYS = {}
_KEYS_MTIME = 0

MODES = {
    "text", "batch", "prompt", "mass_prompt",
    "upscale", "reference", "storage", "search", "image_search",
}
IMAGE_MODES = {"upscale", "reference", "storage", "search", "image_search"}
LOCAL_REFERENCE_MODELS = ("flux2-klein-4b", "krea2-turbo")
TEXT_MODES = {"text", "batch", "prompt", "mass_prompt"}
MAX_ITEMS = 5000
APPROVAL_THRESHOLD = 100
ASPECTS = {
    "1:1": (1024, 1024),
    "16:9": (1024, 576),
    "9:16": (576, 1024),
    "4:3": (1024, 768),
    "3:4": (768, 1024),
    "3:2": (1024, 682),
    "2:3": (682, 1024),
    "21:9": (1536, 640),
}


def _load_keys():
    global _KEYS, _KEYS_MTIME
    keys = {}
    env = os.getenv("GENERATOR_API_KEYS", "").strip()
    for chunk in env.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "|" in chunk:
            key, name = chunk.split("|", 1)
        else:
            key, name = chunk, "env"
        if key:
            keys[key] = name or "env"
    if KEYS_FILE.exists():
        try:
            for raw in KEYS_FILE.read_text(encoding="utf-8").splitlines():
                raw = raw.strip()
                if not raw or raw.startswith("#"):
                    continue
                if "|" in raw:
                    key, name = raw.split("|", 1)
                else:
                    key, name = raw, "default"
                if key:
                    keys[key] = name or "default"
            _KEYS_MTIME = KEYS_FILE.stat().st_mtime
        except Exception as e:
            print(f"[api] Ошибка чтения {KEYS_FILE}: {e}")
    if not keys:
        key = secrets.token_urlsafe(32)
        try:
            KEYS_FILE.write_text(f"{key}|default\n", encoding="utf-8")
            try:
                os.chmod(KEYS_FILE, 0o600)
            except OSError:
                pass
            keys[key] = "default"
            _KEYS_MTIME = KEYS_FILE.stat().st_mtime
            print(f"[api] Создан API-ключ: {KEYS_FILE}")
        except Exception as e:
            print(f"[api] Не удалось создать {KEYS_FILE}: {e}")
    _KEYS = keys
    return keys


def authenticate(request):
    """Вернуть имя ключа или None."""
    key = request.headers.get("x-api-key") or request.headers.get("X-API-Key")
    auth = request.headers.get("authorization") or ""
    if not key and auth.lower().startswith("bearer "):
        key = auth[7:].strip()
    if not key:
        key = request.query_params.get("api_key")
    if key and KEYS_FILE.exists():
        try:
            if KEYS_FILE.stat().st_mtime > _KEYS_MTIME:
                _load_keys()
        except OSError:
            pass
    return _KEYS.get(key or "")


def _save_jobs():
    with _LOCK:
        try:
            data = {"jobs": sorted(_JOBS.values(), key=lambda j: j.get("created_at", 0), reverse=True)[:300]}
            tmp = JOBS_FILE.with_suffix(".json.tmp")
            text = json.dumps(data, ensure_ascii=False, indent=2)
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(str(tmp), str(JOBS_FILE))
        except Exception as e:
            print(f"[api] Ошибка сохранения {JOBS_FILE}: {e}")


def _load_jobs():
    if not JOBS_FILE.exists():
        return
    try:
        data = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
        for job in data.get("jobs", []) if isinstance(data, dict) else []:
            if not isinstance(job, dict) or not job.get("id"):
                continue
            if job.get("status") == "running":
                job["status"] = "error"
                job["error"] = job.get("error") or "Генерация прервана перезапуском сервера"
            for v in job.get("variants", []):
                if v.get("status") == "running":
                    v["status"] = "error"
                    v["error"] = v.get("error") or "Генерация прервана перезапуском сервера"
            _JOBS[job["id"]] = job
    except Exception as e:
        print(f"[api] Ошибка загрузки {JOBS_FILE}: {e}")


_load_keys()
_load_jobs()


def _clean(text, limit=80):
    text = re.sub(r'[\\/:*?"<>|]+', "", text or "")
    text = re.sub(r"\s+", "_", text.strip())
    return text[:limit].strip("._") or "image"


def _model_label(mid):
    if mid in config.MODELS:
        return config.MODELS[mid]["label"]
    return nanobanana_client.NANOBANANA_MODELS[mid]["label"]


def _is_local(mid):
    return mid in config.MODELS and not config.MODELS[mid].get("video")


def _is_nano(mid):
    return mid in nanobanana_client.NANOBANANA_MODELS


def _available_models():
    local = []
    for mid, info in config.MODELS.items():
        if info.get("video"):
            continue
        local.append({"id": mid, "label": info["label"], "kind": "local"})
    nano = []
    if nanobanana_client.API_KEY:
        for mid, info in nanobanana_client.NANOBANANA_MODELS.items():
            nano.append({"id": mid, "label": info["label"], "kind": "nano",
                         "credits": info.get("credits", {})})
    return {"local": local, "nano": nano}


def _normalise_models(raw):
    requested = raw if isinstance(raw, list) else []
    selected = []
    for mid in requested:
        mid = str(mid).strip()
        if not mid:
            continue
        if _is_local(mid) or (_is_nano(mid) and nanobanana_client.API_KEY):
            if mid not in selected:
                selected.append(mid)
    if not selected:
        selected = ["flux2-klein-4b"]
    return selected


def _size_from_body(body, mode, ref_type):
    try:
        w = int(body.get("width") or 0)
        h = int(body.get("height") or 0)
    except (TypeError, ValueError):
        w = h = 0
    if w >= 64 and h >= 64:
        return min(w, 2048), min(h, 2048)
    if mode in ("reference", "storage"):
        info = config.REF_TYPES.get(ref_type) or config.REF_TYPES["standart"]
        return info["width"], info["height"]
    if mode == "upscale":
        return 1024, 1024
    aspect = body.get("aspect_ratio") or "1:1"
    return ASPECTS.get(aspect, (1024, 1024))


def _ref_prompt(ref_type, title, site):
    info = config.REF_TYPES.get(ref_type) or config.REF_TYPES["standart"]
    return info["prompt"].format(title=title or "", site=site or "")


def _item_prompt(raw, body, mode, ref_type):
    prompt = (raw.get("prompt") or body.get("prompt") or "").strip()
    title = (raw.get("title") or body.get("title") or "").strip()
    site = (raw.get("site") or body.get("site") or "").strip()
    if prompt:
        return prompt
    if mode in ("reference", "storage", "search", "image_search"):
        return _ref_prompt(ref_type, title, site)
    if mode == "upscale":
        return "Сделай из этого изображения качественное фотореалистичное изображение, сохрани объект и композицию."
    return ""


def _public_url(job_id, rel):
    from urllib.parse import quote
    return f"{config.PUBLIC_BASE_URL}/public/gen/{job_id}/{quote(rel, safe='/')}"


def _save_input(job_id, index, raw, body):
    """Сохранить image_url/image_base64 в output/api/<job>/input."""
    url = raw.get("image_url") or body.get("image_url")
    b64 = raw.get("image_base64") or body.get("image_base64")
    if not url and not b64:
        return None
    in_dir = API_DIR / job_id / "input"
    in_dir.mkdir(parents=True, exist_ok=True)
    dest = in_dir / f"{index + 1:04d}.png"
    tmp = in_dir / f".{index + 1:04d}.tmp"
    try:
        if b64:
            if "," in b64 and b64.lstrip().lower().startswith("data:"):
                b64 = b64.split(",", 1)[1]
            data = base64.b64decode(b64)
            if len(data) < 100:
                raise ValueError("Пустое изображение")
            tmp.write_bytes(data)
        else:
            if not image_search.download_image(str(url), tmp):
                raise ValueError("Не удалось скачать изображение")
        with thumb_utils.Image.open(tmp) as im:
            im.convert("RGB").save(dest, "PNG")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        rel = f"input/{dest.name}"
        return {"input_rel": rel, "input_url": _public_url(job_id, rel)}
    except Exception as e:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise ValueError(f"Входное изображение: {e}")


def _search_input(job_id, index, query):
    in_dir = API_DIR / job_id / "input"
    in_dir.mkdir(parents=True, exist_ok=True)
    dest = in_dir / f"{index + 1:04d}.png"
    tmp = in_dir / f".{index + 1:04d}.search"
    try:
        found = image_search.find_reference_image(str(query), tmp, allow_ddg=True)
        if not found:
            raise RuntimeError("Изображение не найдено")
        with thumb_utils.Image.open(tmp) as im:
            im.convert("RGB").save(dest, "PNG")
        tmp.unlink(missing_ok=True)
        rel = f"input/{dest.name}"
        return {"input_rel": rel, "input_url": _public_url(job_id, rel), "search_url": found}
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _build_items(body, mode, job_id):
    raw_items = body.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        prompts = body.get("prompts")
        if isinstance(prompts, list) and prompts:
            raw_items = [{"prompt": str(p)} for p in prompts]
        else:
            raw_items = [{
                "prompt": body.get("prompt", ""),
                "title": body.get("title", ""),
                "image_url": body.get("image_url"),
                "image_base64": body.get("image_base64"),
            }]
    if len(raw_items) > MAX_ITEMS:
        raise ValueError(f"Не более {MAX_ITEMS} позиций за запрос")

    items = []
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raw = {"prompt": str(raw)}
        ref_type = (raw.get("ref_type") or body.get("ref_type") or
                    ("storage" if mode == "storage" else "standart")).strip()
        if ref_type not in config.REF_TYPES:
            ref_type = "standart"
        title = (raw.get("title") or body.get("title") or "").strip()
        item = {
            "index": index,
            "title": title,
            "prompt": _item_prompt(raw, body, mode, ref_type),
            "ref_type": ref_type,
            "input_rel": None,
            "input_url": None,
            "search_query": None,
        }
        if mode in IMAGE_MODES:
            try:
                saved = _save_input(job_id, index, raw, body)
            except ValueError:
                raise
            if saved:
                item.update(saved)
            else:
                query = (raw.get("search_query") or body.get("search_query") or
                         title or item["prompt"]).strip()
                if not query:
                    raise ValueError(f"Для позиции {index + 1} нужен image_url/image_base64 или title")
                item["search_query"] = query
        if not item["prompt"] and mode in TEXT_MODES:
            raise ValueError(f"Для позиции {index + 1} нужен prompt")
        items.append(item)
    return items


def create_job(body, key_name):
    body = body if isinstance(body, dict) else {}
    mode = (body.get("mode") or "text").strip().lower()
    mode = {"prompt": "text", "mass_prompt": "batch", "image_search": "search"}.get(mode, mode)
    if mode not in MODES and mode not in ("text", "batch"):
        raise ValueError("mode: text, batch, upscale, reference, storage, search")
    mode = {"prompt": "text", "mass_prompt": "batch", "image_search": "search"}.get(mode, mode)

    models = _normalise_models(body.get("models"))
    if mode in IMAGE_MODES:
        if any(_is_local(m) and m not in LOCAL_REFERENCE_MODELS for m in models):
            raise ValueError("Выбранная локальная модель не поддерживает работу с изображением")

    try:
        copies = int(body.get("copies", 1) or 1)
    except (TypeError, ValueError):
        copies = 1
    copies = max(1, min(24, copies))

    job_id = uuid.uuid4().hex[:12]
    items = _build_items(body, mode, job_id)
    if not items:
        raise ValueError("Нет позиций для генерации")

    paid = any(_is_nano(m) for m in models)
    nano_count = sum(1 for m in models if _is_nano(m))
    resolution = body.get("resolution") or "2k"
    credits = 0
    if nano_count:
        per_item = sum(nanobanana_client.credits_for(m, resolution) or 0 for m in models if _is_nano(m))
        credits = per_item * len(items) * copies
    frames = len(items) * copies * len(models)
    approval_required = bool(paid and frames > APPROVAL_THRESHOLD)

    job = {
        "id": job_id,
        "key_name": key_name,
        "mode": mode,
        "prompt": (body.get("prompt") or "").strip(),
        "items": items,
        "models": models,
        "copies": copies,
        "aspect_ratio": body.get("aspect_ratio") or "1:1",
        "resolution": resolution,
        "width": _size_from_body(body, mode, items[0]["ref_type"])[0],
        "height": _size_from_body(body, mode, items[0]["ref_type"])[1],
        "frames": frames,
        "paid": paid,
        "credits": credits,
        "approval_required": approval_required,
        "status": "pending_approval" if approval_required else "queued",
        "created_at": time.time(),
        "approved_at": None,
        "started_at": None,
        "finished_at": None,
        "error": None,
        "variants": [],
    }
    with _LOCK:
        _JOBS[job_id] = job
    _save_jobs()
    if not approval_required:
        _start_job(job)
    return public_job(job)


def public_job(job):
    images = []
    for v in job.get("variants", []):
        if v.get("status") == "done" and v.get("filename"):
            images.append({
                "url": _public_url(job["id"], v["filename"]),
                "model_id": v.get("model_id"),
                "label": v.get("label"),
                "item_index": v.get("item_index"),
                "copy": v.get("copy"),
                "width": v.get("width"),
                "height": v.get("height"),
                "credits": v.get("credits"),
            })
    return {
        "id": job["id"],
        "status": job["status"],
        "mode": job["mode"],
        "models": job["models"],
        "items": [{"index": it["index"], "title": it["title"], "prompt": it["prompt"],
                   "ref_type": it["ref_type"]} for it in job["items"]],
        "copies": job["copies"],
        "aspect_ratio": job["aspect_ratio"],
        "resolution": job["resolution"],
        "width": job["width"],
        "height": job["height"],
        "frames": job["frames"],
        "paid": job["paid"],
        "credits": job["credits"],
        "approval_required": job["approval_required"],
        "created_at": job["created_at"],
        "approved_at": job["approved_at"],
        "started_at": job["started_at"],
        "finished_at": job["finished_at"],
        "error": job["error"],
        "images": images,
    }


def get_job(job_id, key_name=None):
    job = _JOBS.get(job_id)
    if job is None:
        return None
    if key_name is not None and job.get("key_name") != key_name:
        return None
    return job


def list_jobs(key_name=None, limit=100):
    jobs = sorted(_JOBS.values(), key=lambda j: j.get("created_at", 0), reverse=True)
    if key_name is not None:
        jobs = [j for j in jobs if j.get("key_name") == key_name]
    return [public_job(j) for j in jobs[:limit]]


def pending_jobs():
    jobs = [j for j in _JOBS.values() if j.get("status") == "pending_approval"]
    jobs.sort(key=lambda j: j.get("created_at", 0))
    return [public_job(j) for j in jobs]


def recent_jobs(limit=50):
    jobs = sorted(_JOBS.values(), key=lambda j: j.get("created_at", 0), reverse=True)
    return [public_job(j) for j in jobs[:limit]]


def approve_job(job_id):
    job = _JOBS.get(job_id)
    if job is None:
        return None
    if job.get("status") not in ("pending_approval", "error", "stopped"):
        return public_job(job)
    job["status"] = "queued"
    job["approved_at"] = time.time()
    job["error"] = None
    _save_jobs()
    _start_job(job)
    return public_job(job)


def reject_job(job_id):
    job = _JOBS.get(job_id)
    if job is None:
        return None
    if job.get("status") == "pending_approval":
        job["status"] = "rejected"
        job["finished_at"] = time.time()
        _save_jobs()
    return public_job(job)


def cancel_job(job_id, key_name=None):
    job = _JOBS.get(job_id)
    if job is None or (key_name is not None and job.get("key_name") != key_name):
        return None
    if job.get("status") in ("pending_approval", "queued", "running"):
        job["status"] = "rejected" if job.get("status") == "pending_approval" else "cancelled"
        job["finished_at"] = time.time()
        _save_jobs()
    return public_job(job)


def _start_job(job):
    if job.get("status") not in ("queued", "pending_approval"):
        return
    job["status"] = "queued"
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()


def _ensure_input(job, item):
    if item.get("input_rel"):
        path = API_DIR / job["id"] / item["input_rel"]
        if path.exists():
            return path
    query = item.get("search_query") or item.get("title") or item.get("prompt")
    if not query:
        raise RuntimeError("Нет входного изображения")
    saved = _search_input(job["id"], item["index"], query)
    item.update(saved)
    _save_jobs()
    return API_DIR / job["id"] / item["input_rel"]


def _generate_local(job, item, model_id, out_path):
    info = config.MODELS[model_id]
    width, height = _size_from_body(job, job["mode"], item["ref_type"])
    ref_path = None
    ref_mode = "none"
    if job["mode"] in IMAGE_MODES:
        ref_path = _ensure_input(job, item)
        ref_mode = "multimodal" if model_id == "flux2-klein-4b" else "img2img"
    generator.generate(
        item["prompt"], model_id, width, height,
        info["default_steps"], info.get("guidance_scale", 1.0),
        random.randint(0, 2**32 - 1), out_path,
        reference_image=ref_path, reference_mode=ref_mode, strength=0.5,
    )
    return width, height


def _run_job(job):
    job["status"] = "running"
    job["started_at"] = time.time()
    _save_jobs()
    out_dir = API_DIR / job["id"] / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        for item in job["items"]:
            for model_id in job["models"]:
                for copy_index in range(job["copies"]):
                    variant = {
                        "id": uuid.uuid4().hex[:12],
                        "item_index": item["index"],
                        "model_id": model_id,
                        "label": _model_label(model_id),
                        "copy": copy_index + 1,
                        "status": "running",
                        "filename": None,
                        "error": None,
                        "elapsed": None,
                        "credits": None,
                        "width": None,
                        "height": None,
                    }
                    job["variants"].append(variant)
                    _save_jobs()
                    start = time.time()
                    try:
                        stem = f"{item['index'] + 1:03d}_{_clean(item['title'] or item['prompt'] or 'image')}_{_clean(model_id)}_{copy_index + 1}"
                        if _is_local(model_id):
                            out_path = out_dir / (stem + ".png")
                            w, h = _generate_local(job, item, model_id, out_path)
                            variant["width"], variant["height"] = w, h
                            variant["filename"] = f"output/{out_path.name}"
                            variant["status"] = "done"
                        else:
                            images = None
                            if job["mode"] in IMAGE_MODES and job.get("items"):
                                source = _ensure_input(job, item)
                                rel = source.relative_to(API_DIR / job["id"]).as_posix()
                                images = [_public_url(job["id"], rel)]
                            urls, credits = nanobanana_client.generate(
                                model_id, item["prompt"], images=images,
                                aspect_ratio=job.get("aspect_ratio") or "1:1",
                                resolution=job.get("resolution") or "2k",
                            )
                            if not urls:
                                raise RuntimeError("Nano Banana: пустой результат")
                            from urllib.parse import urlparse
                            ext = Path(urlparse(urls[0]).path).suffix.lower()
                            if ext not in (".png", ".jpg", ".jpeg", ".webp"):
                                ext = ".png"
                            out_path = out_dir / (stem + ext)
                            if not nanobanana_client.download_image(urls[0], out_path):
                                raise RuntimeError("Не удалось скачать результат")
                            variant["filename"] = f"output/{out_path.name}"
                            variant["credits"] = credits
                            variant["status"] = "done"
                        thumb_utils.ensure_thumb(API_DIR / job["id"] / variant["filename"], 400)
                    except Exception as e:
                        variant["status"] = "error"
                        variant["error"] = str(e)
                    variant["elapsed"] = round(time.time() - start, 1)
                    _save_jobs()
        job["status"] = "done"
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)
    job["finished_at"] = time.time()
    _save_jobs()


def start_queued():
    for job in list(_JOBS.values()):
        if job.get("status") == "queued":
            _start_job(job)


def api_info():
    models = _available_models()
    return {
        "version": "v1",
        "endpoint": "/api/v1/generate",
        "modes": sorted(MODES),
        "local_models": models["local"],
        "nano_models": models["nano"],
        "approval_threshold": APPROVAL_THRESHOLD,
    }
