import asyncio
import io
import json
import os
import random
import time
from urllib.parse import quote
import aiohttp
from langdetect import detect
from gtts import gTTS
from bot_utilities.config_loader import load_current_language, config
from openai import AsyncOpenAI, BadRequestError
from ddgs import DDGS
from dotenv import load_dotenv

load_dotenv()

current_language = load_current_language()
internet_access = config.get('INTERNET_ACCESS', False)

client = AsyncOpenAI(
    base_url=config['API_BASE_URL'],
    api_key=os.environ.get("API_KEY"),
)

# Groq deprecó sus modelos de visión "de producción" (llama-4-scout,
# llama-4-maverick). Hoy el único modelo con visión disponible es
# qwen/qwen3.6-27b, servido como preview (no garantizado estable a largo
# plazo) y más caro que el modelo de chat normal. Se deja preparado acá
# para cuando integremos el análisis de imágenes.
VISION_MODEL_ID = config.get('VISION_MODEL_ID', 'qwen/qwen3.6-27b')

# Los modelos gpt-oss de Groq traen una herramienta de búsqueda integrada de
# fábrica (server-side) y "quieren" usarla siempre que puedan navegar internet,
# incluso si no se la ofrecemos explícitamente. Si en su lugar les damos una
# función custom (o ninguna), el modelo igual intenta llamar a su herramienta
# nativa y Groq rechaza la generación (400 tool_use_failed / output_parse_failed).
# Por eso, para estos modelos usamos su browser_search nativo en vez de nuestra
# búsqueda con DuckDuckGo.
GPT_OSS_MODELS_WITH_BROWSER_SEARCH = {
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
}

# --- Filtro de intención para la generación de imágenes ------------------
# Antes, la herramienta generate_image se ofrecía al modelo en TODOS los
# mensajes, sin importar de qué se estuviera hablando. Con modelos chicos
# (y más todavía con reasoning_effort bajo, que gasta menos tokens pero
# razona menos), esto hacía que el bot generara imágenes sin que se las
# pidieran ("¿qué opinás de eso?" -> imagen random). La solución más
# confiable no es pedirle al modelo que "se porte bien": es directamente
# NO ofrecerle la herramienta cuando el mensaje no tiene pinta de pedir una
# imagen. Así, en esos casos, es imposible que la use ese turno.
IMAGE_INTENT_KEYWORDS = (
    # español
    "imagen", "foto", "dibuj", "ilustra", "pint", "genera", "generá",
    "generame", "generáme", "hazme un", "hace un dibujo", "muestra",
    "muéstrame", "diseñ", "arte de", "wallpaper", "avatar", "logo",
    # inglés
    "image", "picture", "photo", "draw", "illustrat", "paint",
    "generate a", "create a picture", "show me a picture", "art of",
    "sketch", "render",
)


def _message_requests_image(history) -> bool:
    """
    Mira el último mensaje del usuario (no todo el historial, para no seguir
    ofreciendo la herramienta turnos después de que ya se haya hablado de
    otra cosa) y devuelve True si tiene pinta de estar pidiendo una imagen.
    """
    last_user_content = ""
    for entry in reversed(history):
        if isinstance(entry, dict) and entry.get("role") == "user":
            last_user_content = entry.get("content") or ""
            break
    content_lower = last_user_content.lower()
    return any(keyword in content_lower for keyword in IMAGE_INTENT_KEYWORDS)

# --- Optimización de consumo de tokens ----------------------------------
# Los modelos gpt-oss "razonan" internamente (chain-of-thought) antes de
# responder, y esos tokens de razonamiento CUENTAN contra tu límite diario
# de Groq (TPD) aunque nunca los veas en la respuesta. Por defecto Groq usa
# reasoning_effort="medium", que gasta bastante para una charla común. Para
# roleplay/chat casual "low" alcanza de sobra y consume mucho menos. Subilo
# a "medium"/"high" en config.yml si necesitás que razone más (matemática,
# lógica compleja, etc.) a costa de gastar más tokens por mensaje.
REASONING_EFFORT = config.get('REASONING_EFFORT', 'low')
# Límite de tokens de la respuesta del chat, para evitar respuestas
# innecesariamente largas que gastan de más. None = sin límite (default de Groq).
MAX_RESPONSE_TOKENS = config.get('MAX_RESPONSE_TOKENS', 500)

# --- Cooldown de generación de imágenes ---------------------------------
# Pollinations es un servicio gratuito y compartido: si alguien lo spamea,
# se puede terminar limitando/baneando la IP del bot para todos los
# servers que lo usan. Cooldown simple, en memoria (por proceso), por
# usuario. Se aplica tanto en /imagine como cuando se pide una imagen
# charlando normal, y también cuando se usa el botón "Regenerar".
IMAGE_COOLDOWN_SECONDS = config.get('IMAGE_COOLDOWN_SECONDS', 20)
_last_image_request_at = {}  # user_id -> timestamp (time.monotonic())


def check_image_cooldown(user_id) -> float:
    """
    Devuelve 0 si el usuario ya puede generar una imagen ahora mismo, o los
    segundos que le faltan esperar si todavía está en cooldown. No registra
    nada (eso lo hace record_image_request), para no penalizar intentos que
    terminan siendo rechazados por otro motivo (por ejemplo, si Pollinations
    falla, no queremos que además le arranque el cooldown).
    """
    last = _last_image_request_at.get(user_id)
    if last is None:
        return 0.0
    elapsed = time.monotonic() - last
    remaining = IMAGE_COOLDOWN_SECONDS - elapsed
    return max(0.0, remaining)


def record_image_request(user_id) -> None:
    _last_image_request_at[user_id] = time.monotonic()


def _reasoning_kwargs():
    """
    Arma los kwargs de razonamiento/límite de tokens a agregar a una llamada
    de chat completion, solo si el modelo configurado es de la familia
    gpt-oss (los únicos que hoy soportan reasoning_effort en Groq para
    nuestro caso de uso). Si en algún momento cambiás a otro modelo que no
    lo soporte, esto no rompe nada: simplemente no se agrega el parámetro.
    """
    kwargs = {}
    if config.get('MODEL_ID', 'openai/gpt-oss-20b') in GPT_OSS_MODELS_WITH_BROWSER_SEARCH:
        kwargs["reasoning_effort"] = REASONING_EFFORT
    if MAX_RESPONSE_TOKENS:
        kwargs["max_completion_tokens"] = MAX_RESPONSE_TOKENS
    return kwargs


async def generate_response(instructions, history, user_id=None):
    """
    user_id: id de Discord del usuario que disparó la conversación. Se usa
    únicamente para aplicar el cooldown de generación de imágenes cuando el
    modelo decide llamar a la herramienta generate_image en chat normal
    (no hace falta pasarlo si INTERNET_ACCESS/imágenes no te importan).

    Devuelve una tupla (texto, imagen_bytes_o_None, prompt_mejorado_o_None).
    El tercer valor solo viene con contenido cuando se generó una imagen en
    este turno, y sirve para poder ofrecer un botón de "Regenerar" con el
    mismo prompt ya mejorado.
    """
    messages = [
            {"role": "system", "name": "instructions", "content": instructions},
            *history,
        ]

    request_kwargs = {"model": config.get('MODEL_ID', 'openai/gpt-oss-20b'), "messages": messages}
    request_kwargs.update(_reasoning_kwargs())
    use_native_browser_search = (
        config.get('INTERNET_ACCESS', False)
        and config.get('MODEL_ID', 'openai/gpt-oss-20b') in GPT_OSS_MODELS_WITH_BROWSER_SEARCH
    )

    tools = []
    if use_native_browser_search:
        # Búsqueda resuelta del lado de Groq. Se puede combinar con nuestras
        # propias funciones (como generate_image) en la misma petición.
        tools.append({"type": "browser_search"})
    elif config.get('INTERNET_ACCESS', False):
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": "searchtool",
                    "description": "Searches the internet.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "The query for search engine",
                            }
                        },
                        "required": ["query"],
                    },
                },
            }
        )

    # La herramienta de generación de imágenes solo se ofrece cuando el
    # último mensaje del usuario tiene pinta de estar pidiendo una imagen
    # (ver _message_requests_image). Antes se ofrecía siempre, y el modelo
    # terminaba generando imágenes sin que se las pidieran.
    if _message_requests_image(history):
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": "generate_image",
                    "description": (
                        "Generates and sends an image to the user. ONLY use "
                        "this when the user is EXPLICITLY and UNAMBIGUOUSLY "
                        "asking for a picture/drawing/image/photo to be "
                        "created right now (e.g. 'draw me a...', 'generate "
                        "an image of...', 'hazme un dibujo de...'). Do NOT "
                        "use it for figurative uses of the word 'image' "
                        "(e.g. 'what's your image of me?', discussing "
                        "someone's public image/reputation), nor when the "
                        "user is just discussing, describing, or asking "
                        "questions about something without asking for a "
                        "picture to be generated."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "prompt": {
                                "type": "string",
                                "description": "What the image should depict, in the user's own words",
                            }
                        },
                        "required": ["prompt"],
                    },
                },
            }
        )

    if tools:
        request_kwargs["tools"] = tools
        if not use_native_browser_search:
            request_kwargs["tool_choice"] = "auto"

    try:
        response = await client.chat.completions.create(**request_kwargs)
    except BadRequestError as e:
        # Algunos modelos pequeños a veces "alucinan" el formato de la llamada
        # a función y la escriben mal (texto plano en vez de una tool call
        # válida). Groq responde con 400 tool_use_failed / output_parse_failed.
        # En ese caso reintentamos la misma petición sin ofrecer herramientas,
        # para no perder la respuesta al usuario.
        print(f"\033[1;33m(AI) Fallo de tool calling ({e}). Reintentando sin herramientas...\033[0m")
        try:
            fallback_kwargs = {"model": config.get('MODEL_ID', 'openai/gpt-oss-20b'), "messages": messages}
            fallback_kwargs.update(_reasoning_kwargs())
            response = await client.chat.completions.create(**fallback_kwargs)
        except Exception as e2:
            print(f"\033[1;31m(AI) Error generando respuesta:\033[0m {e2}")
            return None, None, None
    except Exception as e:
        print(f"\033[1;31m(AI) Error generando respuesta:\033[0m {e}")
        return None, None, None

    response_message = response.choices[0].message
    tool_calls = response_message.tool_calls
    image_bytes = None
    image_enhanced_prompt = None

    if tool_calls:
        messages.append(response_message)

        for tool_call in tool_calls:
            function_name = tool_call.function.name
            try:
                function_args = json.loads(tool_call.function.arguments)
            except json.JSONDecodeError:
                function_args = {}

            if function_name == "searchtool":
                function_response = await duckduckgotool(
                    query=function_args.get("query", "")
                )
            elif function_name == "generate_image":
                remaining = check_image_cooldown(user_id) if user_id is not None else 0
                if remaining > 0:
                    function_response = (
                        f"The user is rate-limited: politely tell them (in their "
                        f"own language) they need to wait about {remaining:.0f} "
                        f"more seconds before generating another image. Do NOT "
                        f"say an image was generated."
                    )
                else:
                    image_prompt = function_args.get("prompt", "")
                    enhanced_prompt = await enhance_image_prompt(image_prompt)
                    image_bytes = await generate_image_pollinations(enhanced_prompt)
                    if image_bytes is not None:
                        if user_id is not None:
                            record_image_request(user_id)
                        image_enhanced_prompt = enhanced_prompt
                        function_response = "Image generated and already sent to the user."
                    else:
                        function_response = "Image generation failed (the image service didn't respond in time)."
            else:
                continue

            messages.append(
                {
                    "tool_call_id": tool_call.id,
                    "role": "tool",
                    "name": function_name,
                    "content": function_response,
                }
            )

        if image_bytes is not None:
            # La imagen ya se generó con éxito. NO le pedimos al modelo que
            # redacte el texto final acá: algunos modelos "olvidan" el
            # resultado de su propia herramienta y de todos modos responden
            # con su negación genérica de "no puedo crear imágenes",
            # contradiciendo la imagen que sí se adjuntó. Para evitar ese
            # mensaje contradictorio (y ahorrarnos otra llamada completa),
            # devolvemos una confirmación fija.
            return current_language.get("imagine_msg", "Image generated!"), image_bytes, image_enhanced_prompt

        try:
            second_kwargs = {"model": config.get('MODEL_ID', 'openai/gpt-oss-20b'), "messages": messages}
            second_kwargs.update(_reasoning_kwargs())
            second_response = await client.chat.completions.create(**second_kwargs)
            return second_response.choices[0].message.content, image_bytes, image_enhanced_prompt
        except Exception as e:
            print(f"\033[1;31m(AI) Error generando respuesta final tras la herramienta:\033[0m {e}")
            # Si falla la segunda llamada, al menos devolvemos algo del primer intento
            return response_message.content, image_bytes, image_enhanced_prompt

    return response_message.content, None, None


async def duckduckgotool(query) -> str:
    # Nota: esta función solo se invoca cuando el modelo usó la herramienta
    # de búsqueda, y esta solo se ofrece cuando INTERNET_ACCESS está en true
    # (ver generate_response). Aun así, se deja esta comprobación como
    # segunda barrera de seguridad, con la lógica corregida (antes estaba invertida).
    if not config.get('INTERNET_ACCESS', False):
        return "internet access has been disabled by user"

    max_results = config.get('MAX_SEARCH_RESULTS', 4)
    blob = ''
    try:
        # DDGS (paquete `ddgs`, antes `duckduckgo_search`) es una librería
        # síncrona; se ejecuta en un hilo aparte para no bloquear el loop de asyncio.
        results = await asyncio.to_thread(
            lambda: DDGS().text(query, max_results=max_results)
        )
        if not results:
            return "No se encontraron resultados para esa búsqueda."
        for index, result in enumerate(results):
            blob += (
                f'[{index}] Title: {result.get("title")}\n'
                f'Snippet: {result.get("body")}\n\n'
            )
        blob += "Provide a cohesive response based on the provided search results."
    except Exception as e:
        blob = f"Search error: {e}\n"
    return blob


async def text_to_speech(text):
    """
    Convierte texto a audio. Si el idioma detectado no es válido o gTTS no lo
    soporta (por ejemplo, textos cortos o con emojis pueden hacer que
    langdetect adivine mal el idioma), se hace fallback a inglés y, si aún
    así falla, se devuelve None en vez de tumbar el mensaje completo.
    """
    from gtts.lang import tts_langs

    try:
        detected_language = detect(text)
    except Exception:
        detected_language = "en"

    supported_langs = tts_langs()
    if detected_language not in supported_langs:
        detected_language = "en"

    bytes_obj = io.BytesIO()
    try:
        tts = gTTS(text=text, lang=detected_language)
        tts.write_to_fp(bytes_obj)
    except Exception as e:
        print(f"\033[1;31m(TTS) No se pudo generar audio:\033[0m {e}")
        return None

    bytes_obj.seek(0)
    return bytes_obj


async def enhance_image_prompt(user_prompt: str) -> str:
    """
    Usa el mismo modelo de Groq del chat para convertir la idea corta del
    usuario en un prompt de imagen más detallado y en inglés (los modelos de
    generación de imágenes suelen dar mejores resultados en inglés y con
    prompts descriptivos: sujeto, estilo, iluminación, composición).
    Si falla por cualquier motivo, se usa el prompt original del usuario
    tal cual, para no bloquear la generación de la imagen.
    """
    system_instructions = (
        "You are a prompt engineer for text-to-image generation. Rewrite the "
        "user's idea as a single, vivid, detailed English image-generation "
        "prompt: mention subject, style, lighting, composition and mood. "
        "Keep it under 60 words. Output ONLY the final prompt text, no "
        "explanations, no quotation marks, no labels. Never add sexual, "
        "violent, or otherwise unsafe content, even if asked to."
    )
    try:
        kwargs = {
            "model": config.get('MODEL_ID', 'openai/gpt-oss-20b'),
            "messages": [
                {"role": "system", "content": system_instructions},
                {"role": "user", "content": user_prompt},
            ],
            "max_completion_tokens": 150,
            "temperature": 0.8,
        }
        if config.get('MODEL_ID', 'openai/gpt-oss-20b') in GPT_OSS_MODELS_WITH_BROWSER_SEARCH:
            kwargs["reasoning_effort"] = "low"  # acá tampoco hace falta razonar de más
        response = await client.chat.completions.create(**kwargs)
        enhanced = (response.choices[0].message.content or "").strip()
        return enhanced if enhanced else user_prompt
    except Exception as e:
        print(f"\033[1;33m(AI) No se pudo mejorar el prompt de imagen, se usa el original:\033[0m {e}")
        return user_prompt


async def generate_image_pollinations(prompt: str, timeout_seconds: int = 30):
    """
    Genera una imagen con Pollinations.ai (gratis, sin API key) a partir de
    un prompt ya en inglés/mejorado. Devuelve un io.BytesIO con el PNG, o
    None si falla (timeout, error de red, HTTP no-200, etc.). Nunca lanza
    una excepción hacia arriba, para no tumbar el comando de Discord.
    """
    seed = random.randint(1, 1_000_000)
    encoded_prompt = quote(prompt)
    image_url = (
        f"https://image.pollinations.ai/prompt/{encoded_prompt}"
        f"?seed={seed}&width=1024&height=1024"
    )
    try:
        timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(image_url) as response:
                if response.status != 200:
                    print(f"\033[1;31m(Pollinations) HTTP {response.status} generando la imagen\033[0m")
                    return None
                image_data = await response.read()
                return io.BytesIO(image_data)
    except asyncio.TimeoutError:
        print("\033[1;31m(Pollinations) Timeout generando la imagen\033[0m")
        return None
    except Exception as e:
        print(f"\033[1;31m(Pollinations) Error generando la imagen:\033[0m {e}")
        return None
