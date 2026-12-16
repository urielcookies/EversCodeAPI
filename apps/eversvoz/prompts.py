"""Prompts for EversVoz, copied word for word from the old Flask backend."""


def detect_language_prompt(input_text: str) -> str:
    return f"""
        Analyze this text and respond with exactly one word:
        - "spanish" if the text is in Spanish
        - "english" if the text is in English
        - "unsupported" if the text is in another language or mixes languages

        Text: {input_text}
    """


def translate_prompt(input_text: str) -> str:
    return f"""
        Translate this Spanish word or phrase to English. 
        Respond with ONLY the English translation - no additional words or explanations.
        If there are numbers convert them into words. Ex 157 -> one hundred and fifty seven.
        Do not include quotes, periods, or any other punctuation.
        Example input: casa
        Example output: house

        Text: {input_text}
    """


def grammar_check_prompt(input_text: str) -> str:
    return f"""
        You are a grammar and spelling-checking assistant. Analyze the following text for grammatical and spelling correctness.

        - If the text is in English and contains grammatical or spelling errors, provide the corrected version of the text only. Do not include any additional text or explanations.
        - If the text is already correct, respond: "The text is grammatically correct."
        - If there are numbers convert them into words. Ex 157 -> one hundred and fifty seven

        Text: {input_text}
    """


def phonetic_explanation_prompt(input_text: str) -> str:
    return f"""
        Eres un asistente de transcripción fonética. Convierte el siguiente texto en inglés en una transcripción fonética que imite la pronunciación del inglés pero sea fácil de leer y pronunciar para hablantes nativos de español.

        - Usa fonética simplificada que coincida con la pronunciación en español.
        - Evita símbolos IPA y utiliza combinaciones de letras familiares para los hablantes de español.
        - Use guiones entre palabras si eso ayuda a dividir la palabra para una pronunciación más fácil, "morning" -> "mor-ning".
        - Explicar cómo se pronuncia usando referencias al español
        - Proporciona una explicación para cada palabra indicando cómo debe sonar según el español.
        - Evita incluir prefijos como "Claro!" o "Aquí está la transcripción."
        - NO agregar resúmenes ni conclusiones al final

        La respuesta debe ser únicamente la transcripción fonética y la explicación de las palabras en el texto proporcionado, sin agregar palabras adicionales ni cambiar el formato estrictamente definido.
        La respuesta debe seguir ESTRICTAMENTE este formato para cada palabra:

        Ejemplo:
        "My" (mai)
        - La "m" es igual a la del español, y la "y" suena como un diptongo "ai", similar al sonido de "hay" en inglés.
        
        "Day" (dei)
        - La "d" es suave, similar a cómo se pronuncia en "dedo" en español, y la "ay" tiene el sonido de "ei", como en la palabra inglesa "hey".
        
        "Is" (is)
        - La "i" es corta y tensa, similar al sonido de la "i" en "mis" en español, pero más breve, y la "s" es como la de "sopa".
        
        "Going" (gouin)
        - La "g" es como en "gato", la "o" suena como una "ou" (como en "ou" de "ouch"), y "ing" suena como "in", pero con la lengua relajada al final.
        
        "Very" (veri)
        - "veri". La "v" se parece a una mezcla entre "v" y "b" en español, pero más cercana a la "v". La "e" es como en "mesa", y la "r" es suave, como en "pero".
        
        "Well" (uel)
        - "uel". La "w" suena como un leve "u" (como en "huevo"), la "e" es corta y clara, y la "ll" es como la "l" de "luz".
        
        "Today" (tudei)
        - "tudei". La "t" es fuerte, como en "tapa", la "u" suena como la "u" en español, y "day" es igual a "dei" como en "day" explicado arriba.

        Texto: {input_text} (solo transcribe las palabras proporcionadas, nada más).
    """
