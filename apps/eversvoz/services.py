"""DeepSeek text and Google audio for EversVoz."""
import base64
import json

from google.cloud import texttospeech
from google.oauth2 import service_account
from openai import AsyncOpenAI

from apps.eversvoz.prompts import (
    detect_language_prompt,
    grammar_check_prompt,
    phonetic_explanation_prompt,
    translate_prompt,
)
from core.config import settings

DEEPSEEK_MODEL = "deepseek-flash"

deepseek = AsyncOpenAI(api_key=settings.DEEPSEEK_API_KEY, base_url=settings.DEEPSEEK_BASE_URL)

_google_client: texttospeech.TextToSpeechAsyncClient | None = None


async def ask(prompt: str, max_tokens: int) -> str:
    response = await deepseek.chat.completions.create(
        model=DEEPSEEK_MODEL,
        messages=[{"role": "system", "content": prompt}],
        max_tokens=max_tokens,
        temperature=0.2,
        # Thinking is on by default and counts toward max_tokens, so it could leave no answer
        extra_body={"thinking": {"type": "disabled"}},
    )
    answer = (response.choices[0].message.content or "").strip()
    if not answer:
        raise ValueError("DeepSeek returned an empty answer")
    return answer


async def detect_language(text: str) -> str:
    language = (await ask(detect_language_prompt(text), max_tokens=50)).lower()
    if language not in ("spanish", "english", "unsupported"):
        raise ValueError("DeepSeek did not return a known language")
    return language


async def translate_to_english(text: str) -> str:
    return await ask(translate_prompt(text), max_tokens=300)


async def grammar_check(text: str) -> str:
    answer = await ask(grammar_check_prompt(text), max_tokens=300)
    return text if "grammatically correct" in answer.lower() else answer


async def phonetic_explanation(text: str) -> str:
    return await ask(phonetic_explanation_prompt(text), max_tokens=1000)


def get_google_client() -> texttospeech.TextToSpeechAsyncClient:
    global _google_client
    if _google_client is None:
        info = json.loads(base64.b64decode(settings.EVERSVOZ_GOOGLE_CREDENTIALS_BASE64))
        _google_client = texttospeech.TextToSpeechAsyncClient(
            credentials=service_account.Credentials.from_service_account_info(info)
        )
    return _google_client


async def synthesize(
    text: str,
    language_code: str,
    gender: str,
    speaking_rate: float,
    pitch: float,
    volume_gain_db: float,
) -> bytes:
    """MP3 audio of `text`."""
    genders = texttospeech.SsmlVoiceGender
    response = await get_google_client().synthesize_speech(
        input=texttospeech.SynthesisInput(text=text),
        voice=texttospeech.VoiceSelectionParams(
            language_code=language_code,
            ssml_gender=getattr(genders, gender.upper(), genders.NEUTRAL),
        ),
        audio_config=texttospeech.AudioConfig(
            audio_encoding=texttospeech.AudioEncoding.MP3,
            speaking_rate=speaking_rate,
            pitch=pitch,
            volume_gain_db=volume_gain_db,
        ),
    )
    return response.audio_content
