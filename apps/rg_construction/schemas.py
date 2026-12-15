from pydantic import BaseModel, Field, field_validator, model_validator


class QuoteRequestIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    phone: str = Field("", max_length=40)
    email: str = Field("", max_length=254)
    city: str = Field("", max_length=120)
    service: str = Field("", max_length=120)
    message: str = Field(min_length=1, max_length=5000)
    # Honeypot checkbox: hidden from people, bots tick it
    botcheck: bool = False

    @field_validator("name", "phone", "email", "city", "service", "message", mode="before")
    @classmethod
    def clean(cls, value: object) -> object:
        # Postgres text can't hold NUL characters
        return value.replace("\x00", "").strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def needs_a_way_to_reply(self) -> "QuoteRequestIn":
        if not self.phone and not self.email:
            raise ValueError("A phone number or an email is required.")
        return self
