from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str
    SECRET_KEY: str
    ADMIN_USERNAME: str
    ADMIN_PASSWORD: str
    ENV: str = "development"
    CORS_ORIGINS: str = "http://localhost:3000"

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",")]
    BLOG_DEMO_API_KEY: str

    # ever_apply
    CLERK_JWKS_URL: str              # From Clerk Dashboard → API Keys
    DEEPSEEK_API_KEY: str            # From DeepSeek Platform → API Keys
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
    APIFY_API_TOKEN: str
    R2_ACCOUNT_ID: str               # Cloudflare Account ID
    R2_ACCESS_KEY_ID: str            # R2 API Token → Access Key ID
    R2_SECRET_ACCESS_KEY: str        # R2 API Token → Secret Access Key
    R2_BUCKET_NAME: str              # e.g. "ever-apply-resumes"
    R2_PUBLIC_URL: str               # Public bucket URL (e.g. https://pub-xxx.r2.dev)
    EVER_APPLY_ADMIN_KEY: str        # Protect /admin/* routes
    CLERK_WEBHOOK_SECRET: str = ""   # Clerk Dashboard → Webhooks → signing secret
    EVER_APPLY_INDEED_MAX_JOBS: int = 50      # Indeed's per-user budget for its one daily run (6am)
    EVER_APPLY_SCHEDULER_ENABLED: bool = True  # Set to false to disable cron jobs
    EVER_APPLY_LINKEDIN_ENABLED: bool = True   # Also search LinkedIn (curious_coder actor) alongside Indeed
    EVER_APPLY_LINKEDIN_MAX_JOBS: int = 50    # LinkedIn's own per-user per-run budget, split like Indeed's
    EVER_APPLY_LINKEDIN_PPR: float = 2.0      # LinkedIn actor price per 1,000 results
    RESEND_API_KEY: str = ""                  # Resend → API Keys; empty disables email alerts
    EVER_APPLY_EMAIL_FROM: str = "EverApply <alerts@everscode.com>"  # Must be on a Resend-verified domain
    EVER_APPLY_APP_URL: str = "https://everapply.everscode.com"      # Frontend base URL for links in emails
    EVER_APPLY_REPORT_EMAIL: str = ""         # Where the usage report goes; empty disables it
    EVER_APPLY_REPORT_DAYS: str = "fri"       # Cron days for the report at 9pm MT, e.g. "fri", "mon,fri", "*" for daily
    EVER_APPLY_PRICE: int = 40                # Monthly subscription price in USD
    EVER_APPLY_APIFY_PPR: float = 5.0         # Apify price per 1,000 results (PPR)
    EVER_APPLY_DEEPSEEK_COST: float = 1.47    # Estimated DeepSeek cost per active user/month
                                               # Based on: 6000 jobs x 800 input tokens x $0.28/1M
                                               #         + 6000 jobs x 50 output tokens x $0.42/1M
                                               # Update if pricing changes: platform.deepseek.com/docs/pricing
    EVER_APPLY_TRIAL_DAYS: int = 7            # Free trial length in days
    ATS_DAILY_LIMIT_DEFAULT: int = 5          # Match-based ATS limit: trial users
    ATS_DAILY_LIMIT_PAID: int = 15            # Match-based ATS limit: paid users
    ATS_DAILY_LIMIT_WHITELISTED: int = 20     # Match-based ATS limit: whitelisted users
    ATS_TARGETED_LIMIT_DEFAULT: int = 3       # Targeted ATS limit: trial users
    ATS_TARGETED_LIMIT_PAID: int = 10         # Targeted ATS limit: paid users
    ATS_TARGETED_LIMIT_WHITELISTED: int = 20  # Targeted ATS limit: whitelisted users

    # portfolio
    PORTFOLIO_CONTACT_EMAIL: str = ""         # Where contact form messages go; empty disables the email
    PORTFOLIO_EMAIL_FROM: str = "portfolio@everscode.com"  # Must be on a Resend-verified domain

    # rg_construction
    RG_CONTACT_EMAIL: str = ""                # Where quote requests go; empty disables the email
    RG_EMAIL_FROM: str = "RG Construction <rg-construction@everscode.com>"  # Must be on a Resend-verified domain

    # eversvoz
    EVERSVOZ_CLERK_JWKS_URL: str = ""             # EversVoz's own Clerk app → API Keys; empty refuses every request
    EVERSVOZ_CLERK_SECRET_KEY: str = ""           # EversVoz's own Clerk app → API Keys; needed to delete accounts and import users
    EVERSVOZ_GOOGLE_CREDENTIALS_BASE64: str = ""  # Google text-to-speech service account JSON, base64; empty disables audio

    # everspass
    EVERSPASS_CLERK_JWKS_URL: str = ""            # EversPass's own Clerk app → API Keys; empty refuses every login
    EVERSPASS_R2_BUCKET_NAME: str = ""        # Photos and videos, kept apart from resumes; uses the R2 keys above
    EVERSPASS_R2_PUBLIC_URL: str = ""         # That bucket's public URL
    EVERSPASS_FREE_TIER_QUOTA_BYTES: int = 3_221_225_472  # Storage of each guest, 3 GB
    EVERSPASS_ACCOUNT_QUOTA_BYTES: int = 5_368_709_120  # Storage of each account, 5 GB
    EVERSPASS_REPORT_EMAIL: str = "everspass@everscode.com"  # Where problem reports go; empty disables the email
    EVERSPASS_EMAIL_FROM: str = "EversPass <reports@everscode.com>"  # Must be on a Resend-verified domain
    EVERSPASS_ALBUM_EMAIL_FROM: str = "EversPass <albums@everscode.com>"  # For emails to album owners, also on that domain
    EVERSPASS_CLERK_SECRET_KEY: str = ""      # EversPass's own Clerk app → API Keys; empty disables emails to album owners
    EVERSPASS_SITE_URL: str = "https://everspass.com"  # For the links in those emails

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"


# Singleton — import this everywhere instead of instantiating Settings() again
settings = Settings()
