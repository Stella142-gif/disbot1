import random

from bot_utilities.config_loader import config


def _normalize_entry(entry):
    """
    Convierte una entrada "cruda" de AUTO_RESPONSES en un dict estándar
    {"text": str|None, "media": str|None}, o None si la entrada no sirve.
    """
    if isinstance(entry, str):
        return {"text": entry, "media": None}
    if isinstance(entry, dict):
        text = entry.get("text")
        media = entry.get("media")
        if text or media:
            return {"text": text, "media": media}
    return None


def get_auto_response(content: str):
    """
    Busca si el mensaje contiene alguna de las frases configuradas en
    AUTO_RESPONSES (config.yml) y devuelve un dict {"text": ..., "media": ...}
    con la respuesta correspondiente, o None si no hay ninguna coincidencia.

    Cada entrada de AUTO_RESPONSES puede ser:

    1) Solo texto:
        "mayordomo saluda": "¡Hola! ¿En qué puedo ayudarte hoy?"

    2) Texto + imagen/gif/video (clave "media"):
        "mayordomo baila":
          text: "¡Mirá cómo bailo!"
          media: "https://media.tenor.com/xxxx/baile.gif"

       "media" puede ser:
         - Una URL (http/https): Discord la muestra embebida sola si el
           link termina en una extensión conocida (.gif, .png, .jpg, .jpeg,
           .webp, .mp4, .webm) o es de un host que Discord sabe previsualizar
           (Tenor, Giphy, etc.).
         - Una ruta de archivo local dentro del proyecto del bot, por
           ejemplo "assets/baile.gif" (se sube como adjunto).

       También podés mandar solo media, sin texto:
        "mayordomo foto":
          media: "assets/foto.png"

    3) Una lista de cualquiera de las dos anteriores: se elige una al azar
       cada vez que se dispara la frase.
        "mayordomo saluda":
          - "¡Hola!"
          - text: "¡Buenas!"
            media: "assets/saludo.gif"
    """
    auto_responses = config.get('AUTO_RESPONSES') or {}
    if not auto_responses:
        return None

    content_lower = content.lower()
    for phrase, entry in auto_responses.items():
        if phrase.lower() in content_lower:
            if isinstance(entry, list):
                if not entry:
                    continue
                entry = random.choice(entry)
            normalized = _normalize_entry(entry)
            if normalized is not None:
                return normalized
    return None
