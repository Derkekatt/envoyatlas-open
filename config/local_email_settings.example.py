"""Copy to local_email_settings.py. Never add the private copy to Git.

Fyll inn bare postkassens passord i EMAIL_HOST_PASSWORD. Oppgi ikke passordet
i terminalen eller chatten. Start Django på nytt etter endring. Miljøvariabler
med DJANGO_-prefiks overstyrer disse verdiene.
"""

EMAIL_HOST = "mail.example.com"
EMAIL_PORT = 587
EMAIL_USE_TLS = True  # STARTTLS; sertifikatkontroll beholdes av Django.
EMAIL_USE_SSL = False
EMAIL_HOST_USER = "support@envoyatlas.site"
EMAIL_HOST_PASSWORD = ""  # Legg postkassens passord mellom anførselstegnene.
DEFAULT_FROM_EMAIL = "EnvoyAtlas <support@envoyatlas.site>"
EMAIL_TIMEOUT = 15

# SMTP og e-postbasert 2FA klargjøres når vert, brukernavn og passord finnes.
# Dette bekrefter ikke innbokslevering eller administratorens e-postadresse.
# Kontoens e-postbekreftelse og innloggingskode gjennomføres på vanlig måte.
