"""EversVoz translation and audio, ported from the old Flask backend."""
import logging

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ValidationError

from apps.eversvoz import services
from apps.eversvoz.accounts import router as accounts_router
from apps.eversvoz.auth import ApiError, EversVozRoute, get_current_user

logger = logging.getLogger("eversvoz")

router = APIRouter(route_class=EversVozRoute, dependencies=[Depends(get_current_user)])
router.include_router(accounts_router)

MAX_LENGTH = 250
UNAVAILABLE = "Servicio no disponible. Intenta más tarde."


class SynthesizeIn(BaseModel):
    text: str = "Hello, world!"
    language_code: str = "en-US"
    gender: str = "NEUTRAL"
    speaking_rate: float = 1.0
    pitch: float = 0.0
    volume_gain_db: float = 0.0


async def read_json(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@router.post("/transcribe")
async def transcribe(request: Request):
    data = await read_json(request)
    if "text" not in data:
        raise ApiError(400, "Por favor, proporcione 'texto' en el cuerpo de la solicitud")

    text = data["text"]
    if not isinstance(text, str) or not text or len(text) > MAX_LENGTH:
        raise ApiError(400, f"El texto excede {MAX_LENGTH} caracteres o está vacío")

    try:
        language = await services.detect_language(text)
        if language == "unsupported":
            raise ApiError(400, "El idioma debe estar en inglés o español")

        if language == "spanish":
            english_phrase = await services.translate_to_english(text)
        else:
            english_phrase = await services.grammar_check(text)

        explanation = await services.phonetic_explanation(english_phrase)
    except ApiError:
        raise
    except Exception:
        logger.exception("Transcribe failed")
        raise ApiError(500, UNAVAILABLE)

    return {
        "detected_lang": language,
        "user_input": text if language == "spanish" else None,
        "english_phrase": english_phrase,
        "phonetic_explanation": explanation,
    }


@router.post("/synthesize")
async def synthesize(request: Request):
    try:
        options = SynthesizeIn.model_validate(await read_json(request))
    except ValidationError:
        raise ApiError(400, "Solicitud no válida")

    try:
        audio = await services.synthesize(**options.model_dump())
    except Exception:
        logger.exception("Synthesize failed")
        raise ApiError(500, UNAVAILABLE)

    return Response(audio, media_type="audio/mpeg")
