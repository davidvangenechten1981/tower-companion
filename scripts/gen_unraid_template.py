"""Regenerate unraid/tower-companion.xml from .env.example so the fields never drift."""

import re
from xml.sax.saxutils import quoteattr

SECRET = {
    "WHISPARR_API_KEY",
    "STASH_API_KEY",
    "WEBHOOK_SECRET",
    "NOTIFY_TOKEN",
    "PUSHOVER_USER",
    "PUSHOVER_TOKEN",
    "NOTIFY2_TOKEN",
    "NOTIFY2_PUSHOVER_USER",
    "NOTIFY2_PUSHOVER_TOKEN",
    "SABNZBD_API_KEY",
    "PROWLARR_API_KEY",
    "METRICS_TOKEN",
    "UI_PASSWORD_HASH",
    "SESSION_SECRET",
}
fields = []
for line in open(".env.example", encoding="utf-8"):
    line = line.rstrip("\n")
    if not line or line.startswith("#"):
        continue
    k, _, v = line.partition("=")
    fields.append((k, re.sub(r"\s+#.*$", "", v).strip()))
out = [
    '<?xml version="1.0"?>',
    '<Container version="2">',
    "  <Name>tower-companion</Name>",
    "  <Repository>ghcr.io/JOUW-GITHUB-NAAM/tower-companion:latest</Repository>",
    "  <Registry>https://ghcr.io</Registry>",
    "  <Network>bridge</Network>",
    "  <Privileged>false</Privileged>",
    "  <Support></Support>",
    "  <Overview>Private companion-app: webhook-ontvanger, statuspagina, ketenwaakhond, bewaarregels en match-QA. Alleen voor eigen gebruik op het LAN.</Overview>",
    "  <Category>Tools:</Category>",
    "  <WebUI>http://[IP]:[PORT:8000]/</WebUI>",
    "  <Icon></Icon>",
    "  <ExtraParams></ExtraParams>",
    '  <Config Name="Poort" Target="8000" Default="8000" Mode="tcp" Description="Web-UI en webhook" Type="Port" Display="always" Required="true" Mask="false">8000</Config>',
    '  <Config Name="Config" Target="/config" Default="/mnt/user/appdata/tower-companion" Mode="rw" Description="Database, back-ups en rules.yaml" Type="Path" Display="always" Required="true" Mask="false">/mnt/user/appdata/tower-companion</Config>',
]
for k, v in fields:
    mask = "true" if k in SECRET else "false"
    display = "always" if k in SECRET or k.endswith(("_URL", "KEY")) else "advanced"
    val = v.replace("&", "&amp;").replace("<", "&lt;")
    out.append(
        f'  <Config Name={quoteattr(k)} Target={quoteattr(k)} Default={quoteattr(v)} Mode="" '
        f'Description={quoteattr(k)} Type="Variable" Display="{display}" Required="false" Mask="{mask}">{val}</Config>'
    )
out.append("</Container>")
open("unraid/tower-companion.xml", "w", encoding="utf-8").write("\n".join(out) + "\n")
