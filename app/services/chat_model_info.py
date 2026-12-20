"""Model display metadata and local hardware recommendations."""

import psutil

from core.gpu_detection import get_gpu_detector


def estimate_ram_needed(model_name):
    """
    Grobe RAM-Bedarfsschätzung basierend auf Modellgrößen.
    """
    name_lower = model_name.lower()

    # Spezifische Modelle
    if "gpt-oss:20b" in name_lower:
        return "14 GB"
    if "gemma2:9b" in name_lower:
        return "10 GB"
    if "phi3:mini" in name_lower:
        return "4 GB"
    if "phi3:medium" in name_lower:
        return "8 GB"

    # Generische Erkennung
    mapping = {
        "1b": "2-3 GB",
        "3b": "4-5 GB",
        "7b": "8 GB",
        "8b": "10 GB",
        "9b": "10 GB",
        "20b": "14 GB"
    }
    for key, val in mapping.items():
        if key in name_lower:
            return val
    return "Unbekannt"


def recommended_for_system(size_gb):
    """
    Erkennt automatisch, ob ein Modell für die VM geeignet ist.
    """
    total_ram_gb = psutil.virtual_memory().total / (1024**3)
    safe_limit = total_ram_gb * 0.70  # max 70% RAM nutzen

    try:
        model_size = float(size_gb.replace("GB", "").strip())
        return model_size < safe_limit
    except:
        return False


def get_use_case(model_name):
    """Bestimme Use-Case basierend auf Modell-Namen."""
    name_lower = model_name.lower()

    if "1b" in name_lower:
        return "Schnelle Intent-Erkennung"
    elif "phi3" in name_lower or "gpt-oss" in name_lower:
        return "Code-Generierung"
    elif "deepseek" in name_lower:
        return "Logisches Denken & Reasoning"
    elif "qwen" in name_lower:
        return "Multi-Language Support"
    elif "mistral" in name_lower:
        return "Hochwertige Texte"
    elif "gemma" in name_lower:
        return "Google Premium Qualität"
    elif "llama3.2:3b" in name_lower:
        return "Standard Konversation"
    elif "llama3.1" in name_lower:
        return "Beste Balance"
    else:
        return "Allgemeiner Chat"


def get_speed(model_name):
    """Bestimme Speed-Rating."""
    name_lower = model_name.lower()

    if "1b" in name_lower or "3b" in name_lower or "phi3:mini" in name_lower:
        return "⚡⚡⚡"
    elif "gpt-oss:20b" in name_lower:
        return "🐌"
    else:
        return "⚡"


def get_quality(model_name):
    """Quality-Rating basierend auf Modell-Typ."""
    name_lower = model_name.lower()

    # Premium Tier
    if "gpt-oss:20b" in name_lower or "deepseek-r1" in name_lower:
        return "⭐⭐⭐⭐⭐"
    # High Quality
    elif "gemma2:9b" in name_lower or "llama3.1:8b" in name_lower or "qwen2.5:7b" in name_lower:
        return "⭐⭐⭐⭐"
    # Good Quality
    elif "mistral:7b" in name_lower or "phi3:mini" in name_lower or "llama3.2:3b" in name_lower:
        return "⭐⭐⭐"
    # Fast but basic
    elif "1b" in name_lower:
        return "⭐⭐"
    else:
        return "⭐⭐⭐"


def get_tags(model_name):
    """Model Tags für Kategorisierung."""
    name_lower = model_name.lower()
    tags = []

    # Größen-Tags
    if "1b" in name_lower:
        tags.extend(["tiny", "fast"])
    elif "3b" in name_lower:
        tags.extend(["small", "efficient"])
    elif "7b" in name_lower or "8b" in name_lower or "9b" in name_lower:
        tags.extend(["medium", "balanced"])
    elif "20b" in name_lower:
        tags.extend(["large", "premium"])

    # Spezial-Tags
    if "deepseek-r1" in name_lower:
        tags.append("reasoning")
    if "phi3" in name_lower or "gpt-oss" in name_lower:
        tags.append("coding")
    if "qwen" in name_lower:
        tags.append("multilingual")
    if "gemma" in name_lower:
        tags.append("google")
    if "llama" in name_lower:
        tags.append("meta")
    if "mistral" in name_lower:
        tags.append("french-ai")

    return tags


def supports_gpu(model_name):
    """Check ob Modell GPU-fähig ist und GPU verfügbar"""
    gpu_detector = get_gpu_detector()

    if not gpu_detector.is_available():
        return False

    # Alle Ollama-Modelle können theoretisch GPU nutzen
    return True
