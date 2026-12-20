"""
Ollama Management API Router
Model download, deletion, and management operations
"""

from fastapi import APIRouter, HTTPException, BackgroundTasks, Depends, Response
from pydantic import BaseModel
import subprocess
import time
import requests
from services import model_download

from core.dependencies import require_admin
from api.models.base_models import User

router = APIRouter(prefix="/ollama", tags=["Ollama Management"])

class ModelPullRequest(BaseModel):
    """Request to pull a new model"""
    model_name: str
    

class ModelDeleteRequest(BaseModel):
    """Request to delete a model"""
    model_name: str


@router.get("/available")
async def get_available_models():
    """
    Get list of popular models available for download from Ollama library
    
    Returns curated list of recommended models with descriptions
    """
    # Curated list of popular Ollama models
    available_models = [
        {
            "name": "smollm2:135m",
            "size": "271 MB",
            "description": "Compact language model for simple tasks",
            "category": "general",
            "recommended": False
        },
        {
            "name": "llama3.2:1b",
            "size": "1.3 GB",
            "description": "Fastest Llama model, great for quick responses",
            "category": "general",
            "recommended": True
        },
        {
            "name": "llama3.2:3b",
            "size": "2.0 GB",
            "description": "Balanced Llama model for most tasks",
            "category": "general",
            "recommended": True
        },
        {
            "name": "phi3.5:3.8b",
            "size": "2.2 GB",
            "description": "Microsoft's compact coding model",
            "category": "coding",
            "recommended": True
        },
        {
            "name": "qwen2.5:7b",
            "size": "4.7 GB",
            "description": "Alibaba's multilingual powerhouse",
            "category": "multilingual",
            "recommended": True
        },
        {
            "name": "deepseek-r1:7b",
            "size": "4.7 GB",
            "description": "Advanced reasoning and logic",
            "category": "reasoning",
            "recommended": True
        },
        {
            "name": "mistral:7b",
            "size": "4.1 GB",
            "description": "Fast and efficient general model",
            "category": "general",
            "recommended": False
        },
        {
            "name": "gemma2:9b",
            "size": "5.4 GB",
            "description": "Google's powerful chat model",
            "category": "chat",
            "recommended": False
        },
        {
            "name": "llama3.1:8b",
            "size": "4.7 GB",
            "description": "Previous Llama generation",
            "category": "general",
            "recommended": False
        },
        {
            "name": "mixtral:8x7b",
            "size": "26.4 GB",
            "description": "Mixture of Experts, very capable",
            "category": "advanced",
            "recommended": False
        }
    ]
    
    return {
        "total": len(available_models),
        "models": available_models,
        "source": "ollama-library"
    }


@router.post("/pull")
def pull_model(request: ModelPullRequest, background_tasks: BackgroundTasks,
               current_user: User = Depends(require_admin)):
    name = request.model_name.strip()
    if not name or len(name) > 255:
        raise HTTPException(422, "Ungültiger Modellname.")
    try:
        data = model_download.start(name)
    except Exception as exc:
        raise HTTPException(503, "Downloadstatus nicht verfügbar.") from exc
    if not data:
        raise HTTPException(409, "Model is already being downloaded")
    background_tasks.add_task(model_download.execute_pull, name, data)
    return {"message": f"Started pulling {name}", "status": "in_progress",
            "job_id": data["job_id"], "check_status_at": f"/ollama/pull/status/{name}"}


@router.get("/pull/status/{model_name:path}")
def get_pull_status(model_name: str, response: Response, current_user: User = Depends(require_admin)):
    response.headers["Cache-Control"] = "no-store"
    try:
        data = model_download.get_status(model_name)
    except Exception as exc:
        raise HTTPException(503, "Downloadstatus nicht verfügbar.") from exc
    if not data:
        raise HTTPException(404, "Kein Downloadstatus für dieses Modell vorhanden.")
    return data


@router.delete("/pull/{model_name:path}", status_code=202)
def cancel_pull(model_name: str, job_id: str, response: Response,
                current_user: User = Depends(require_admin)):
    try:
        accepted = model_download.request_cancel(model_name, job_id)
    except Exception as exc:
        raise HTTPException(503, "Downloadstatus nicht verfügbar.") from exc
    if not accepted:
        raise HTTPException(409, "Dieser Download kann nicht mehr abgebrochen werden.")
    # Return the worker acknowledgement in this round trip when available.
    # A slow worker still gets the original 202 + polling behaviour.
    for delay in (0.005, 0.01, 0.02, 0.04):
        time.sleep(delay)
        try:
            job = model_download.get_status(model_name)
        except Exception:
            break
        if not job or job["job_id"] != job_id:
            break
        if job["status"] == "cancelled":
            response.status_code = 200
            return {**job, "cancel_requested": True}
    return {"cancel_requested": True}


@router.delete("/model/{model_name:path}")
def delete_model(model_name: str, current_user: User = Depends(require_admin)):
    try:
        job = model_download.claim_delete(model_name)
    except Exception as exc:
        raise HTTPException(503, "Modellstatus nicht verfügbar.") from exc
    if not job:
        raise HTTPException(409, "Für dieses Modell läuft bereits ein Vorgang.")
    success = False
    base = "http://127.0.0.1:11434/api/"
    try:
        running = requests.get(base + "ps", timeout=5)
        running.raise_for_status()
        if any(model_download.same_model(item["name"], model_name)
               for item in running.json()["models"]):
            raise HTTPException(409, "Das Modell ist im Speicher geladen. Bitte später erneut versuchen.")
        response = requests.delete(base + "delete", json={"model": model_name}, timeout=30)
        if response.status_code == 404:
            raise HTTPException(404, "Modell ist nicht installiert.")
        response.raise_for_status()
        success = True
        return {"success": True, "message": "Modell gelöscht.", "model": model_name}
    except requests.Timeout as exc:
        raise HTTPException(504, "Zeitüberschreitung. Bitte Bestand prüfen.") from exc
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise HTTPException(502, "Ollama konnte das Modell nicht löschen.") from exc
    finally:
        model_download.finish_delete(model_name, job, success)


@router.get("/library/search")
async def search_library(query: str):
    """
    Search Ollama library for models
    
    Returns models matching the search query
    """
    # Get all available models and filter
    available = await get_available_models()
    
    query_lower = query.lower()
    filtered = [
        m for m in available["models"]
        if query_lower in m["name"].lower() or query_lower in m["description"].lower()
    ]
    
    return {
        "query": query,
        "results": len(filtered),
        "models": filtered
    }


@router.get("/storage")
async def get_storage_info(current_user: User = Depends(require_admin)):
    """
    Get storage information for Ollama models

    Returns disk usage and model sizes

    Admin-only (issue #16): reveals installed-model inventory and disk usage.
    """
    try:
        # Get list of installed models with sizes
        result = subprocess.run(
            ['ollama', 'list'],
            capture_output=True,
            text=True,
            timeout=10
        )
        
        if result.returncode != 0:
            return {"error": "Failed to get model list"}
        
        lines = result.stdout.strip().split('\n')[1:]  # Skip header
        total_size_gb = 0.0
        models = []
        
        for line in lines:
            if line.strip():
                parts = line.split()
                if len(parts) >= 4:  # NAME ID SIZE MODIFIED
                    name = parts[0]
                    size_str = parts[2]  # SIZE is 3rd column
                    unit = parts[3] if len(parts) > 3 else 'GB'  # Unit might be separate
                    
                    # Combine size and unit if separated
                    if unit in ['GB', 'MB', 'KB']:
                        full_size = f"{size_str} {unit}"
                    else:
                        full_size = size_str
                        unit = 'GB' if 'GB' in size_str else 'MB'
                    
                    # Parse size to GB
                    try:
                        size_value = float(size_str)
                        if unit == 'MB':
                            size_gb = size_value / 1024
                        elif unit == 'KB':
                            size_gb = size_value / (1024 * 1024)
                        else:  # GB
                            size_gb = size_value
                        
                        total_size_gb += size_gb
                        models.append({
                            "name": name,
                            "size": full_size,
                            "size_gb": round(size_gb, 2)
                        })
                    except ValueError:
                        pass
        
        return {
            "total_models": len(models),
            "total_size_gb": round(total_size_gb, 2),
            "models": sorted(models, key=lambda x: x['size_gb'], reverse=True)
        }
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
